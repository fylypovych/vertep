#!/usr/bin/env python3
"""#615: smoke a production ComfyUI image from a verified release image lock.

Run on a disposable GPU host, not a production Docker context. The caller must
verify the signed release bundle before passing its images.json and source SHA.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid


IMAGES = {"nvidia": "comfyui", "amd": "comfyui-amd"}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
CID = re.compile(r"[0-9a-f]{64}")
PORT = re.compile(r"127\.0\.0\.1:([1-9][0-9]{0,4})")
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")


class SmokeError(RuntimeError):
    pass


def pinned_ref(lock, variant):
    name = IMAGES[variant]
    record = lock.get(name)
    if not isinstance(record, dict):
        raise SmokeError(f"Image lock missing {name}")
    ref, digest = record.get("reference"), record.get("digest")
    repo = rf"ghcr\.io/[a-z0-9][a-z0-9-]*/vertep-{name}"
    if not isinstance(ref, str) or not re.fullmatch(repo + r"(?::[\w][\w.-]{0,127})?", ref):
        raise SmokeError(f"Invalid production reference for {name}")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise SmokeError(f"Invalid OCI digest for {name}")
    platforms = record.get("platforms")
    if not isinstance(platforms, list) or "linux/amd64" not in platforms:
        raise SmokeError(f"Image lock has no linux/amd64 for {name}")
    return ref.split(":")[0] + "@" + digest, digest


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_object_info(endpoint):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(endpoint, timeout=5) as response:
        payload = response.read(32 * 1024 * 1024 + 1)
    if len(payload) > 32 * 1024 * 1024:
        raise SmokeError("Unexpected oversized /object_info")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise SmokeError("/object_info did not return an object")
    return data


def startup_failure(logs):
    return next((line for line in logs.splitlines() if re.search(
        r"libxcb\.so\.1|libGL\.so\.1|ImportError|IMPORT FAILED.*VideoHelperSuite",
        line, re.I)), None)


def run_variant(variant, lock, report, *, timeout=180, gpu_index="0",
                execute=subprocess.run, probe=read_object_info):
    commands = []
    result = {"variant": variant, "status": "FAIL", "oci_digest": None,
              "local_image_id": None, "commands": commands, "stage": "resolve",
              "startup_logs": None, "object_info": None}
    cid = None

    def docker(*args, deadline=30, check=True):
        cmd = [*DOCKER, *args]
        event = {"argv": cmd}
        commands.append(event)
        try:
            completed = execute(cmd, capture_output=True, text=True, timeout=deadline)
        except (OSError, subprocess.TimeoutExpired) as exc:
            event["error"] = str(exc)
            raise SmokeError(str(exc)) from exc
        event.update(returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)
        if check and completed.returncode:
            raise SmokeError(completed.stderr.strip() or f"docker {args[0]} failed")
        return completed

    try:
        ref, result["oci_digest"] = pinned_ref(lock, variant)
        result["image_ref"] = ref
        result["stage"] = "pull"
        docker("pull", "--platform", "linux/amd64", ref, deadline=900)
        result["stage"] = "verify-image"
        image = json.loads(docker("image", "inspect", ref).stdout)[0]
        if ref not in (image.get("RepoDigests") or []):
            raise SmokeError("Pulled image did not record the exact requested RepoDigest")
        image_id = image.get("Id")
        if not isinstance(image_id, str) or not DIGEST.fullmatch(image_id):
            raise SmokeError("Docker returned no valid local image ID")
        result["local_image_id"] = image_id

        result["stage"] = "start"
        name = f"vertep-vhs-smoke-{variant}-{uuid.uuid4().hex}"
        # Create does not execute. Capture the ID before start so that GPU errors
        # can preserve logs and remove only the container this invocation created.
        gpu = ["--gpus", f"device={gpu_index}"] if variant == "nvidia" else [
            "--device", "/dev/kfd", "--device", f"/dev/dri/renderD{128 + int(gpu_index)}"]
        output = docker("create", "--name", name, "--platform", "linux/amd64",
                        "--pull", "never", "--publish", "127.0.0.1::8188/tcp", *gpu, image_id).stdout.strip()
        if not CID.fullmatch(output):
            raise SmokeError("Unrecognized ID from docker create; not removing by name")
        cid = output
        result["container_name"] = name
        docker("start", cid)
        address = docker("port", cid, "8188/tcp").stdout.strip()
        match = PORT.fullmatch(address)
        if not match or int(match[1]) > 65535:
            raise SmokeError("No unique loopback port bound to this container")
        endpoint = f"http://{address}/object_info"
        result["endpoint"] = endpoint

        result["stage"] = "object-info"
        end = time.monotonic() + timeout
        last_error = "not attempted"
        while time.monotonic() < end:
            running = docker("container", "inspect", "--format", "{{.State.Running}}", cid).stdout.strip()
            if running != "true":
                raise SmokeError("ComfyUI container stopped before readiness")
            try:
                payload = probe(endpoint)
            except (OSError, ValueError, SmokeError) as exc:
                last_error = str(exc)
                time.sleep(min(2, max(0, end - time.monotonic())))
                continue
            result["object_info"] = f"{variant}.object-info.json"
            (report / result["object_info"]).write_text(json.dumps(payload, indent=2) + "\n")
            if not isinstance(payload.get("VHS_VideoCombine"), dict) or not payload["VHS_VideoCombine"]:
                raise SmokeError("Live /object_info did not register VHS_VideoCombine")
            break
        else:
            raise SmokeError(f"ComfyUI readiness timeout: {last_error}")

        result["stage"] = "logs"
        logs = docker("logs", cid)
        if error := startup_failure(logs.stdout + "\n" + logs.stderr):
            raise SmokeError(f"Startup import failure: {error}")
        if docker("container", "inspect", "--format", "{{.State.Running}}", cid).stdout.strip() != "true":
            raise SmokeError("ComfyUI stopped during the smoke test")
        result.update(status="PASS", stage="complete")
    except (SmokeError, ValueError, TypeError, IndexError, KeyError) as exc:
        result["error"] = str(exc)
    finally:
        if cid is not None:
            try:
                diagnostic = docker("logs", cid, check=False)
                result["startup_logs"] = f"{variant}.docker.log"
                (report / result["startup_logs"]).write_text(diagnostic.stdout + "\n" + diagnostic.stderr)
            except (SmokeError, OSError) as exc:
                result.update(status="FAIL", diagnostic_error=str(exc))
            try:
                docker("rm", "--force", cid)
            except SmokeError as exc:
                result.update(status="FAIL", cleanup_error=str(exc))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images-json", required=True, type=Path)
    parser.add_argument("--release-sha", required=True)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument("--disposable", action="store_true", required=True,
                        help="confirm isolated host with dedicated GPU access")
    parser.add_argument("--variant", choices=IMAGES, action="append")
    parser.add_argument("--gpu-index", default="0", choices=[str(i) for i in range(16)],
                        help="NVIDIA index or AMD render node offset (128 + index)")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.release_sha):
        parser.error("--release-sha must be a full Git SHA")
    raw = args.images_json.read_bytes()
    lock = json.loads(raw)
    if not isinstance(lock, dict):
        parser.error("Expected an object in images.json")
    args.report_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    requested = set(args.variant or IMAGES)
    results = [run_variant(variant, lock, args.report_dir, gpu_index=args.gpu_index)
               if variant in requested else {"variant": variant, "status": "NOT RUN"}
               for variant in IMAGES]
    summary = {"claimed_release_source_sha": args.release_sha,
               "images_json_sha256": hashlib.sha256(raw).hexdigest(),
               "images_json_signature_verified_by_smoke": False, "variants": results}
    path = args.report_dir / "result.json"
    path.write_text(json.dumps(summary, indent=2) + "\n")
    for item in results:
        print(f"{item['variant']}: {item['status']} {item.get('error', '')}")
    print(path)
    return int(any(item["status"] != "PASS" for item in results if item["variant"] in requested))


if __name__ == "__main__":
    raise SystemExit(main())

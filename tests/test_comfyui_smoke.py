#!/usr/bin/env python3
"""
Smoke test for ComfyUI production images (NVIDIA/AMD) with VideoHelperSuite.

This test:
1. Builds/pulls both docker/comfyui-nvidia and docker/comfyui-amd images
2. Starts containers with GPU access
3. Verifies no libxcb.so.1/libGL.so.1 import errors
4. Queries /object_info and confirms VHS_VideoCombine registration
5. Records variant, digest, and test output

Run from /home/vertep/projects/vertep
"""

import json
import subprocess
import sys
import time
import hashlib
from pathlib import Path
from typing import Dict, Any, Optional, Tuple
import urllib.request
import urllib.error


class ComfyUISmokeTest:
    """Smoke test for ComfyUI Docker images."""

    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.results = []

    def log(self, message: str):
        """Log a message with timestamp."""
        print(f"[{time.strftime('%H:%M:%S')}] {message}")

    def run_command(self, cmd: list, cwd: Optional[Path] = None, timeout: int = 300) -> Tuple[int, str, str]:
        """Run a command and return (returncode, stdout, stderr)."""
        self.log(f"Running: {' '.join(cmd)}")
        try:
            result = subprocess.run(
                cmd,
                cwd=cwd or self.project_root,
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired:
            return -1, "", f"Command timed out after {timeout}s"
        except Exception as e:
            return -1, "", str(e)

    def get_image_digest(self, image_name: str) -> str:
        """Get the digest of a Docker image."""
        code, stdout, stderr = self.run_command(["docker", "inspect", "--format={{.Id}}", image_name])
        if code == 0:
            return stdout.strip()
        return "unknown"

    def build_image(self, variant: str) -> Tuple[bool, str, str]:
        """Build a ComfyUI Docker image."""
        dockerfile_path = self.project_root / "docker" / f"comfyui-{variant}" / "Dockerfile"
        image_name = f"vertep/comfyui-{variant}:smoke-test"

        self.log(f"Building {variant} image...")
        code, stdout, stderr = self.run_command(
            ["docker", "build", "-f", str(dockerfile_path), "-t", image_name, str(self.project_root)],
            timeout=600
        )

        if code == 0:
            digest = self.get_image_digest(image_name)
            return True, image_name, digest
        return False, "", stderr

    def start_container(self, image_name: str, variant: str, gpu_type: str) -> Tuple[bool, str, str]:
        """Start a ComfyUI container."""
        container_name = f"comfyui-{variant}-smoke"

        # Stop and remove any existing container
        self.run_command(["docker", "rm", "-f", container_name])

        # Build docker run command
        cmd = [
            "docker", "run", "-d",
            "--name", container_name,
            "-p", "8188:8188",
            "--rm"
        ]

        # Add GPU access based on variant
        if variant == "nvidia":
            cmd.extend(["--gpus", "all"])
        elif variant == "amd":
            cmd.extend(["--device", "/dev/kfd", "--device", "/dev/dri"])

        cmd.append(image_name)

        code, stdout, stderr = self.run_command(cmd)
        if code == 0:
            container_id = stdout.strip()
            return True, container_id, ""
        return False, "", stderr

    def wait_for_comfyui(self, timeout: int = 120) -> bool:
        """Wait for ComfyUI to be ready."""
        self.log("Waiting for ComfyUI to start...")
        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                response = urllib.request.urlopen("http://localhost:8188/object_info", timeout=5)
                if response.status == 200:
                    self.log("ComfyUI is ready!")
                    return True
            except Exception:
                pass
            time.sleep(2)
        return False

    def check_container_logs(self, container_name: str) -> Tuple[bool, str]:
        """Check container logs for import errors."""
        code, stdout, stderr = self.run_command(["docker", "logs", container_name])
        if code != 0:
            return False, f"Failed to get logs: {stderr}"

        # Check for libxcb.so.1 and libGL.so.1 errors
        errors = []
        if "libxcb.so.1" in stdout or "libxcb.so.1" in stderr:
            errors.append("libxcb.so.1 import error found")
        if "libGL.so.1" in stdout or "libGL.so.1" in stderr:
            errors.append("libGL.so.1 import error found")
        if "ImportError" in stdout or "ImportError" in stderr:
            errors.append("General ImportError found")

        if errors:
            return False, "; ".join(errors) + f"\n--- stdout ---\n{stdout[-2000:]}\n--- stderr ---\n{stderr[-2000:]}"

        return True, "No import errors found"

    def query_object_info(self) -> Tuple[bool, Dict[str, Any]]:
        """Query /object_info endpoint."""
        try:
            response = urllib.request.urlopen("http://localhost:8188/object_info", timeout=10)
            if response.status == 200:
                return True, json.loads(response.read().decode())
        except urllib.error.HTTPError as e:
            return False, {"error": f"HTTP {e.code}: {e.reason}"}
        except Exception as e:
            return False, {"error": str(e)}
        return False, {"error": "Unknown error"}

    def check_vhs_video_combine(self, object_info: Dict[str, Any]) -> Tuple[bool, str]:
        """Check if VHS_VideoCombine is registered in object_info."""
        if "VHS_VideoCombine" in object_info:
            node_info = object_info["VHS_VideoCombine"]
            return True, f"VHS_VideoCombine found: {json.dumps(node_info, indent=2)[:500]}"
        return False, "VHS_VideoCombine NOT found in /object_info"

    def stop_container(self, container_name: str):
        """Stop and remove a container."""
        self.run_command(["docker", "rm", "-f", container_name])

    def run_test_for_variant(self, variant: str, gpu_type: str) -> Dict[str, Any]:
        """Run smoke test for a specific variant."""
        self.log(f"\n{'='*60}")
        self.log(f"Testing {variant.upper()} variant")
        self.log(f"{'='*60}")

        result = {
            "variant": variant,
            "gpu_type": gpu_type,
            "image_name": "",
            "image_digest": "",
            "build_success": False,
            "container_started": False,
            "comfyui_ready": False,
            "import_errors_check": False,
            "import_errors_detail": "",
            "object_info_query": False,
            "vhs_video_combine": False,
            "vhs_detail": "",
            "overall_success": False,
            "error": ""
        }

        try:
            # Build image
            build_ok, image_name, digest = self.build_image(variant)
            result["build_success"] = build_ok
            result["image_name"] = image_name
            result["image_digest"] = digest

            if not build_ok:
                result["error"] = f"Build failed: {digest}"
                return result

            # Start container
            container_name = f"comfyui-{variant}-smoke"
            start_ok, container_id, err = self.start_container(image_name, variant, gpu_type)
            result["container_started"] = start_ok

            if not start_ok:
                result["error"] = f"Container start failed: {err}"
                return result

            # Wait for ComfyUI
            ready = self.wait_for_comfyui()
            result["comfyui_ready"] = ready

            if not ready:
                result["error"] = "ComfyUI did not become ready in time"
                self.stop_container(container_name)
                return result

            # Check logs for import errors
            import_ok, import_detail = self.check_container_logs(container_name)
            result["import_errors_check"] = import_ok
            result["import_errors_detail"] = import_detail

            if not import_ok:
                result["error"] = f"Import errors detected: {import_detail}"
                self.stop_container(container_name)
                return result

            # Query object_info
            obj_ok, object_info = self.query_object_info()
            result["object_info_query"] = obj_ok

            if not obj_ok:
                result["error"] = f"Failed to query /object_info: {object_info.get('error', 'unknown')}"
                self.stop_container(container_name)
                return result

            # Check for VHS_VideoCombine
            vhs_ok, vhs_detail = self.check_vhs_video_combine(object_info)
            result["vhs_video_combine"] = vhs_ok
            result["vhs_detail"] = vhs_detail

            if not vhs_ok:
                result["error"] = vhs_detail
                self.stop_container(container_name)
                return result

            # All checks passed
            result["overall_success"] = True
            result["error"] = ""

            # Cleanup
            self.stop_container(container_name)

        except Exception as e:
            result["error"] = f"Test exception: {str(e)}"
            self.stop_container(f"comfyui-{variant}-smoke")

        return result

    def run_all_tests(self) -> Dict[str, Any]:
        """Run smoke tests for all variants."""
        # Test NVIDIA variant
        nvidia_result = self.run_test_for_variant("nvidia", "nvidia")

        # Small delay between tests
        time.sleep(5)

        # Test AMD variant
        amd_result = self.run_test_for_variant("amd", "amd")

        summary = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "project_root": str(self.project_root),
            "tests": [nvidia_result, amd_result],
            "overall": all(t["overall_success"] for t in [nvidia_result, amd_result])
        }

        return summary

    def print_summary(self, summary: Dict[str, Any]):
        """Print test summary."""
        print(f"\n{'='*60}")
        print("SMOKE TEST SUMMARY")
        print(f"{'='*60}")
        print(f"Timestamp: {summary['timestamp']}")
        print(f"Project: {summary['project_root']}")
        print(f"Overall: {'PASSED' if summary['overall'] else 'FAILED'}")
        print()

        for test in summary["tests"]:
            print(f"Variant: {test['variant'].upper()} ({test['gpu_type']})")
            print(f"  Image: {test['image_name']}")
            print(f"  Digest: {test['image_digest']}")
            print(f"  Build: {'PASS' if test['build_success'] else 'FAIL'}")
            print(f"  Container Start: {'PASS' if test['container_started'] else 'FAIL'}")
            print(f"  ComfyUI Ready: {'PASS' if test['comfyui_ready'] else 'FAIL'}")
            print(f"  Import Errors Check: {'PASS' if test['import_errors_check'] else 'FAIL'}")
            print(f"  Object Info Query: {'PASS' if test['object_info_query'] else 'FAIL'}")
            print(f"  VHS_VideoCombine: {'PASS' if test['vhs_video_combine'] else 'FAIL'}")
            print(f"  Overall: {'PASS' if test['overall_success'] else 'FAIL'}")
            if test['error']:
                print(f"  Error: {test['error']}")
            print()

    def save_report(self, summary: Dict[str, Any], output_path: Path):
        """Save test report to JSON file."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w") as f:
            json.dump(summary, f, indent=2)
        self.log(f"Report saved to {output_path}")


def main():
    project_root = Path(__file__).resolve().parents[1]
    test = ComfyUISmokeTest(project_root)

    print("Starting ComfyUI Smoke Test")
    print(f"Project root: {project_root}")

    summary = test.run_all_tests()
    test.print_summary(summary)

    # Save report
    report_path = project_root / "reports" / f"comfyui-smoke-test-{time.strftime('%Y%m%d-%H%M%S')}.json"
    test.save_report(summary, report_path)

    # Exit with appropriate code
    sys.exit(0 if summary["overall"] else 1)


if __name__ == "__main__":
    main()
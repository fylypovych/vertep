"""Schema-2 host entrypoint contracts without installing or starting containers."""

import base64
import hashlib
import importlib.util
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.deployment_plan import create_modular_plan
from core.deployment_state import legacy_status_view, operation_state, previous_selection_fields

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
CLI = (ROOT / "scripts/vertep").read_text(encoding="utf-8")
OLD_ENV = "NODE_ROLE=gpu\nNODE_ADDITIONAL_ROLES=publisher,monitoring\n"


def _block(script, start, end):
    return script[script.index(start):script.index(end, script.index(start))]


def _run(script, *args):
    result = subprocess.run(["bash", "-euc", script, "test-599", *map(str, args)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result


def _manifest(tmp_path, inventory, version):
    """Use a throwaway release key and the same canonical JSON/signature format."""
    key, public = tmp_path / "key.pem", tmp_path / "public.pem"
    canonical, signature, manifest = (tmp_path / name for name in ("canonical", "signature", "manifest.json"))
    services = set(inventory["core"]) | set(inventory["worker"]) | {"comfyui-amd"} | {
        service for module_services in inventory["modules"].values() for service in module_services
    }
    deployment = json.dumps(inventory, sort_keys=True).encode()
    fields = {
        "version": version,
        "deployment": inventory,
        "images": {service: {"reference": "fixture.invalid/vertep/" + service, "digest": "sha256:" + "a" * 64}
                   for service in services},
        "files": {"config/deployment-services.json": {"sha256": hashlib.sha256(deployment).hexdigest()}},
    }
    canonical.write_text(json.dumps(fields, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(key)], check=True, capture_output=True, timeout=20)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public)],
                   check=True, capture_output=True, timeout=20)
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key), "-out", str(signature), str(canonical)],
                   check=True, capture_output=True, timeout=20)
    subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(public), "-signature", str(signature), str(canonical)],
                   check=True, capture_output=True, timeout=20)
    fields["signature"] = base64.b64encode(signature.read_bytes()).decode()
    manifest.write_text(json.dumps(fields), encoding="utf-8")
    return manifest, deployment


@pytest.mark.skipif(any(shutil.which(command) is None for command in ("jq", "bash", "openssl")),
                    reason="jq, bash and openssl are required")
@pytest.mark.parametrize("vendor", ["none", "nvidia", "amd"])
def test_clean_and_legacy_env_select_same_services_in_bootstrap_and_apply_update(tmp_path, vendor):
    version = "0.0.5.70"
    selected_modules = ["audio", "image", "text"]
    inventory = json.loads((ROOT / "config/deployment-services.json").read_text())
    manifest, inventory_bytes = _manifest(tmp_path, inventory, version)
    (tmp_path / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/update-runtime-env.py", tmp_path / "scripts/update-runtime-env.py")
    bootstrap_selection = _block(BOOTSTRAP, 'applied_plan="$INSTALL_ROOT', 'platform="linux/$arch"')
    bootstrap_cleanup = _block(BOOTSTRAP, 'python3 - "$existing_env_tmp" "$env_tmp" "$signed_deployment"',
                               '[[ -s "$INSTALL_ROOT/config/secret-store.passphrase" ]]')
    cli_selection = _block(CLI, "selected_runtime_services(){", "release_compose(){")
    env_update = _block(CLI, '    python3 "$release_root/scripts/update-runtime-env.py" \\',
                        '    update_progress 70 UPDATING "Signed release activated"')
    expected_services = set(create_modular_plan(inventory, "core", version, selected_modules)["services"])
    if vendor == "none":
        expected_services.discard("comfyui")
    effective = [module for module in selected_modules if vendor != "none" or module != "image"]
    expected_capabilities = {capability for module in effective
                             for capability in inventory["execution"][module]["capabilities"]}
    outputs = {}
    for entrypoint in ("bootstrap", "apply-update"):
        for env_label, extra_env in (("clean", ""), ("legacy", OLD_ENV)):
            install = tmp_path / f"{entrypoint}-{env_label}"
            (install / "config").mkdir(parents=True)
            plan = create_modular_plan(inventory, "core", version, selected_modules)
            raw = json.dumps(plan)
            (install / "config/deployment-plan.json").write_text(raw, encoding="utf-8")
            (install / "config/deployment-services.json").write_bytes(inventory_bytes)
            env = install / ".env"
            env.write_text(f"VERTEP_VERSION={version}\nGPU_VENDOR={vendor}\nCUSTOM_KEEP=yes\n" + extra_env,
                           encoding="utf-8")

            if entrypoint == "bootstrap":
                (install / "managed.env").write_text(f"VERTEP_VERSION={version}\nGPU_VENDOR={vendor}\n", encoding="utf-8")
                result = _run("""
INSTALL_ROOT=$1; manifest_tmp=$2; gpu_vendor=$3
env_tmp=$INSTALL_ROOT/managed.env; existing_env_tmp=$INSTALL_ROOT/existing.env
cp "$INSTALL_ROOT/.env" "$existing_env_tmp"
fail(){ echo "$*" >&2; exit 1; }
""" + bootstrap_selection + bootstrap_cleanup + """
printf '%s\n' "$node_capabilities"
printf '%s\n' "${role_services[@]}"
""", install, manifest, vendor)
                caps, *services = result.stdout.splitlines()
                assert set(caps.split(",")) == expected_capabilities
                assert set(services) == expected_services
                assert ("ComfyUI is not started" in result.stderr) == (vendor == "none")
            else:
                result = _run("""
ROOT=$1; release_root=$2; target_version=$3
""" + cli_selection + env_update + "\nselected_runtime_services\n", install, tmp_path, version)
                assert set(result.stdout.splitlines()) == expected_services - {"migrate"}
            assert "CUSTOM_KEEP=yes" in env.read_text(encoding="utf-8").splitlines()
            assert not any(line.startswith(("NODE_ROLE=", "NODE_ADDITIONAL_ROLES="))
                           for line in env.read_text(encoding="utf-8").splitlines())
            assert (install / "config/deployment-plan.json").read_text(encoding="utf-8") == raw
            assert "selected role" not in result.stderr
            outputs[entrypoint, env_label] = (result.stdout, result.stderr, env.read_text(encoding="utf-8"))
        assert outputs[entrypoint, "clean"] == outputs[entrypoint, "legacy"]


def test_status_files_are_modular_and_legacy_roles_exist_only_in_compatibility_view(tmp_path):
    request = {"schema": 2, "system_components": ["core", "worker"], "selected_modules": ["image", "audio"],
               "request_id": "job", "requested_at": datetime.now(timezone.utc).isoformat()}
    queued = operation_state(request, {}, tmp_path / "request.json")
    assert queued["selected_modules"] == ["image", "audio"]
    assert {"role", "additional_roles", "previous_roles"}.isdisjoint(queued)
    previous = {"schema": 1, "role": "core", "additional_roles": ["voice"]}
    current = {**queued, "state": "APPLYING", **previous_selection_fields(previous, modular=True)}
    assert current["previous_selected_modules"] == ["audio"]
    public = legacy_status_view(current)
    assert public["additional_roles"] == ["audio", "image"] and public["previous_roles"] == ["audio"]
    assert "additional_roles" not in current


def test_cpu_recovery_and_rollback_skip_gpu_runtime_without_relabeling_modules(tmp_path):
    spec = importlib.util.spec_from_file_location("startup_recovery_599", ROOT / "scripts/startup-recovery.py")
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    (tmp_path / "config").mkdir()
    (tmp_path / ".env").write_text("GPU_VENDOR=none\n" + OLD_ENV, encoding="utf-8")
    (tmp_path / "config/deployment-plan.json").write_text(
        json.dumps({"schema": 2, "selected_modules": ["image", "text"], "system_components": ["core", "worker"],
                    "services": ["core", "worker", "migrate", "comfyui", "ollama"]}), encoding="utf-8")
    assert recovery.selected_services(tmp_path) == ["core", "ollama", "worker"]
    rollback = _block(CLI, "rollback_runtime_services(){", "# i.0.0.4.16:")
    assert _run('ROOT=$1; GPU_VENDOR=none\n' + rollback + "\nrollback_runtime_services core\n",
                tmp_path).stdout.splitlines() == ["core", "worker", "ollama"]

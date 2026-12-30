"""Validate the schema-2 bootstrap GPU contract and hardware detection."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")

# ── Hyper-V GPU-P: Microsoft PCI device 0x1414, /dev/dxg, driver from the host in /usr/lib/wsl/lib ──

def _detect(tmp_path, *, dxg, smi_output):
    """Run the detection block with /dev/dxg, sysfs and /usr/lib/wsl/lib redirected to tmp_path."""
    start = BOOTSTRAP.index('gpu_vendor=none; gpu_name="GPU not found"')
    block = BOOTSTRAP[start:BOOTSTRAP.index('progress "Installing container runtime"')]
    pci = tmp_path / "pci" / "0000:00:00.0"
    pci.mkdir(parents=True)
    (pci / "vendor").write_text("0x1414\n")
    wsl = tmp_path / "wsl"
    wsl.mkdir()
    if smi_output is not None:
        smi = wsl / "nvidia-smi"
        smi.write_text("#!/bin/sh\n" + smi_output)
        smi.chmod(0o755)
    block = (block.replace("/dev/dxg", "/dev/null" if dxg else str(tmp_path / "no-dxg"))
             .replace("/sys/bus/pci/devices", str(tmp_path / "pci"))
             .replace("/usr/lib/wsl/lib", str(wsl)))
    script = ("PATH=/usr/bin:/bin\nlspci(){ echo '00:00.0 3D controller: Microsoft Corporation Basic Render Driver'; }\n"
              + block + 'printf "%s|%s|%s|%s|%s" "$gpu_vendor" "$gpu_name" "$gpu_vram_mb" "$driver" "$cuda"\n')
    result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout


SMI = ('case "$1" in -L) echo "GPU 0: NVIDIA GeForce RTX 3060 Laptop GPU (UUID: GPU-1)";;\n'
       '--query-gpu=*) echo "NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 621.14";;\n'
       '*) echo "| NVIDIA-SMI 620.70.03   KMD Version: 621.14   CUDA UMD Version: 13.5 |";; esac\n')


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
def test_gpu_p_nvidia_is_detected(tmp_path):
    """The VERTEP-TEST-2 stand: RTX 3060 shared from the Hyper-V host."""
    assert _detect(tmp_path, dxg=True, smi_output=SMI) == \
        "nvidia|NVIDIA GeForce RTX 3060 Laptop GPU| 6144| 621.14|13.5"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
@pytest.mark.parametrize("dxg,smi_output", [
    (False, SMI),    # driver files without the dxgkrnl device
    (True, None),    # dxgkrnl without the host driver files
    (True, "exit 9\n"),  # nvidia-smi present but not working
])
def test_a_plain_hyper_v_vm_stays_without_gpu(tmp_path, dxg, smi_output):
    assert _detect(tmp_path, dxg=dxg, smi_output=smi_output).startswith("none|GPU not found|0|")


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
@pytest.mark.parametrize("lspci,vendor", [
    ("00:00.0 3D controller: Microsoft Corporation Basic Render Driver", "none"),  # "ATI" in "Corporation"
    ("00:02.0 VGA compatible controller: Intel Corporation UHD Graphics", "none"),
    ("00:00.0 Host bridge: Advanced Micro Devices, Inc. [AMD] Root Complex", "none"),  # AMD CPU, not a GPU
    ("03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 31", "amd"),
])
def test_amd_is_detected_only_from_a_display_device(lspci, vendor):
    start = BOOTSTRAP.index('gpu_vendor=none; gpu_name="GPU not found"')
    block = BOOTSTRAP[start:BOOTSTRAP.index('progress "Installing container runtime"')]
    block = block.replace("/dev/dxg", "/nonexistent/dxg").replace("/sys/bus/pci/devices", "/nonexistent")
    script = f"PATH=/usr/bin:/bin\nlspci(){{ echo '{lspci}'; }}\n" + block + 'printf "%s" "$gpu_vendor"\n'
    result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=30)
    assert result.stdout == vendor, result.stderr


def test_gpu_p_never_installs_a_native_driver():
    block = BOOTSTRAP[BOOTSTRAP.index("if [[ $gpu_vendor == nvidia && $driver == unavailable ]]; then"):]
    assert block.index("[[ ! -c /dev/dxg ]] || fail") < block.index("ubuntu-drivers install")


REMOVE_DROPPED = re.compile(r'mapfile -t kept_services < <\(.*?\ndone < <\("\$\{compose\[@\]\}" ps -a --services 2>/dev/null \|\| true\)\n', re.S)


def _remove_dropped(tmp_path, existing, selected_services, plan_services=None, vendor="nvidia"):
    import json
    plan = tmp_path / "deployment-plan.json"
    if plan_services is not None:
        plan.write_text(json.dumps({"services": plan_services}), encoding="utf-8")
    match = REMOVE_DROPPED.search(BOOTSTRAP)
    assert match, "removing the services of dropped roles is missing"
    script = (
        "removed=()\n"
        f'fake(){{ case "$*" in "ps -a --services") printf "%s\\n" {" ".join(existing)};; '
        'rm\\ -sf\\ *) removed+=("${@: -1}");; esac; }\n'
        f"gpu_vendor={vendor}; compose=(fake); applied_plan={plan}; selected_services=({' '.join(selected_services)})\n"
        + match.group(0) + 'printf "%s " "${removed[@]}"\n')
    result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return set(result.stdout.split()), result.stderr


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("jq") is None, reason="bash and jq are required")
def test_the_containers_of_dropped_roles_are_removed(tmp_path):
    """The test stand after 0.0.3.83: comfyui kept restarting; tts/publisher-worker left the plan."""
    removed, err = _remove_dropped(
        tmp_path, ["core", "worker", "ollama", "comfyui", "tts", "publisher-worker"],
        ["core", "worker", "ollama"], ["core", "worker", "ollama"])
    assert removed == {"comfyui", "tts", "publisher-worker"}
    assert "removing service comfyui" in err


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("jq") is None, reason="bash and jq are required")
def test_engine_runtime_services_of_the_plan_are_kept(tmp_path):
    removed, _ = _remove_dropped(tmp_path, ["core", "worker", "moneyprinter"], ["core", "worker"],
                                 ["core", "worker", "moneyprinter"])
    assert removed == set()


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("jq") is None, reason="bash and jq are required")
def test_without_a_plan_only_the_selected_services_count(tmp_path):
    removed, _ = _remove_dropped(tmp_path, ["proxy", "core", "comfyui"], ["proxy", "core"])
    assert removed == {"comfyui"}


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("jq") is None,
                    reason="bash and jq are required")
def test_hardware_recheck_removes_stale_comfyui_even_if_plan_selected_it(tmp_path):
    services = ["core", "worker", "comfyui", "moneyprinter"]
    removed, _ = _remove_dropped(tmp_path, services, ["core", "worker", "moneyprinter"],
                                 services, vendor="none")
    assert removed == {"comfyui"}


def test_dropped_services_are_removed_after_the_selected_services_start():
    position = REMOVE_DROPPED.search(BOOTSTRAP).start()
    assert BOOTSTRAP.index('"${compose[@]}" up -d --remove-orphans "${selected_services[@]}"') < position
    assert position < BOOTSTRAP.index("deadline=$((SECONDS+600))")


@pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None,
                    reason="jq and bash are required")
@pytest.mark.parametrize(("vendor", "selected", "include_image"), [
    ("none", ["text", "audio", "image"], False),
    ("nvidia", ["text", "audio", "image"], True),
    ("amd", ["text", "audio", "image"], True),
    ("none", ["text", "audio"], False),
])
def test_signed_execution_bootstrap_resolves_modules_without_role_catalog(tmp_path, vendor, selected,
                                                                         include_image):
    import json

    inventory = json.loads((ROOT / "config/deployment-services.json").read_text())
    config = tmp_path / "config"
    config.mkdir()
    (config / "deployment-services.json").write_text(json.dumps(inventory))
    services = set(inventory["core"]) | set(inventory["worker"]) | {
        service for module_services in inventory["modules"].values() for service in module_services
    }
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "deployment": inventory, "images": dict.fromkeys(services, {}),
        "files": {"config/deployment-services.json": {"sha256": "a" * 64}},
    }))
    plan = config / "deployment-plan.json"
    from core.deployment_plan import create_modular_plan
    applied = json.dumps(create_modular_plan(inventory, "core", "0.0.6.9", selected))
    plan.write_text(applied, encoding="utf-8")
    (tmp_path / ".env").write_text("NODE_ROLE=backup\nADDITIONAL_ROLES=publisher\n", encoding="utf-8")
    start = BOOTSTRAP.index('applied_plan="$INSTALL_ROOT/config/deployment-plan.json"\nNODE_KIND=')
    finish = BOOTSTRAP.index('platform="linux/$arch"', start)
    result = subprocess.run(["bash", "-euc", '''
INSTALL_ROOT=$1
manifest_tmp=$2
gpu_vendor=$3
fail(){ echo "$*" >&2; exit 1; }
''' + BOOTSTRAP[start:finish] + '''
printf '%s\n' "$node_capabilities"
printf '%s\n' "${selected_services[@]}"
''', "bootstrap-test", str(tmp_path), str(manifest), vendor], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    capabilities, *configured_services = result.stdout.splitlines()
    modules = [module for module in selected if module != "image" or include_image]
    assert set(configured_services) == set(inventory["core"] + inventory["worker"]) | {
        service for module in modules for service in inventory["modules"][module]
    }
    assert set(capabilities.split(",")) == {
        capability for module in modules for capability in inventory["execution"][module]["capabilities"]
    }
    assert ("no NVIDIA or AMD GPU detected" in result.stderr) == ("image" in selected and not include_image)
    assert plan.read_text(encoding="utf-8") == applied  # runtime gating does not rewrite user selection


@pytest.mark.parametrize("corrupted", [False, True])
@pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None,
                    reason="jq and bash are required")
def test_modular_mirror_installs_only_verified_artifacts(tmp_path, corrupted):
    import hashlib
    import json

    source = tmp_path / "mirror"
    installed = tmp_path / "installed"
    installed.mkdir()
    content = b'{"execution":{}}'
    relative = "config/deployment-services.json"
    destination = source / relative
    destination.parent.mkdir(parents=True)
    destination.write_bytes(content if not corrupted else b"x" * len(content))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "deployment": {"execution": {}},
        "files": {relative: {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}},
    }))
    start = BOOTSTRAP.index("  if jq -e '.deployment.execution",
                             BOOTSTRAP.index("/v1/runtime/stable/manifest.json"))
    finish = BOOTSTRAP.index('\n  else\n    compose_sha=', start)
    overlay = BOOTSTRAP[BOOTSTRAP.index("atomic_bootstrap_overlay(){"):BOOTSTRAP.index("activate_installed_release(){")]
    script = '''
manifest_tmp=$1
mirror_source=$2
INSTALL_ROOT=$3
public_key_tmp= canonical_tmp= signature_tmp=
DOWNLOAD_ORIGIN=https://mirror.example
version=0.0.4.99
curl(){ cp "$mirror_source/${2#*/v1/runtime/$version/}" "$4"; }
snapshot_installed_system(){ :; }
preserve_installed_deployment_catalog(){ :; }
activate_installed_release(){ :; }
bootstrap_exit(){ :; }
fail(){ echo "$*" >&2; exit 1; }
''' + overlay + BOOTSTRAP[start:finish] + "\n  fi\n"
    result = subprocess.run(["bash", "-euc", script, "mirror-test",
                             str(manifest), str(source), str(installed)],
                            capture_output=True, text=True, timeout=30)
    if corrupted:
        assert result.returncode != 0
        assert "checksum" in result.stderr.lower() or "computed checksum" in result.stderr.lower()
        assert not (installed / relative).exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (installed / relative).read_bytes() == content

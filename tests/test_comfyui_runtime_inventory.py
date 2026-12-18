"""Issue #83: the GPU runtime must be pinned by a verifiable inventory.

The inventory records the components the image was built from plus the
workflow/model content the node executes.  Every negative path (missing
inventory, malformed contract, version/commit drift, missing or tampered file)
must fail closed instead of silently running whatever is on disk.
"""

import json
import re

import pytest

from adapters import comfyui_runtime
from adapters.comfyui import ComfyUIAdapter
from adapters.comfyui_runtime import (INVENTORY_FORMAT, RuntimeInventoryError,
                                      installed_components, load_inventory,
                                      verify_components, verify_file_set, verify_runtime)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _inventory(tmp_path, **overrides):
    payload = {
        "format": INVENTORY_FORMAT,
        "components": {"comfyui": {"version": "v0.34.0", "commit": COMMIT_A}},
        "workflows": {},
        "models": {},
    }
    payload.update(overrides)
    path = tmp_path / "runtime-inventory.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _digest(path):
    return comfyui_runtime.file_sha256(path)


def test_missing_inventory_file_fails_closed(tmp_path):
    with pytest.raises(RuntimeInventoryError, match="inventory is missing"):
        verify_runtime(path=tmp_path / "absent.json")


def test_unconfigured_inventory_fails_closed(monkeypatch, tmp_path):
    monkeypatch.delenv("COMFYUI_RUNTIME_INVENTORY", raising=False)
    assert comfyui_runtime.inventory_path() is None
    with pytest.raises(RuntimeInventoryError, match="not configured"):
        verify_runtime()


def test_unreadable_inventory_fails_closed(tmp_path):
    broken = tmp_path / "runtime-inventory.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeInventoryError, match="unreadable"):
        load_inventory(broken)


def test_wrong_inventory_format_is_rejected(tmp_path):
    path = _inventory(tmp_path, format="something/v9")
    with pytest.raises(RuntimeInventoryError, match="must use format"):
        load_inventory(path)


def test_inventory_without_components_is_rejected(tmp_path):
    path = _inventory(tmp_path, components={})
    with pytest.raises(RuntimeInventoryError, match="declares no components"):
        load_inventory(path)


def test_matching_components_verify(tmp_path):
    inventory = load_inventory(_inventory(tmp_path))
    assert verify_components(inventory, {"comfyui": {"version": "v0.34.0", "commit": COMMIT_A}}) == []


def test_version_drift_is_reported(tmp_path):
    inventory = load_inventory(_inventory(tmp_path))
    problems = verify_components(inventory, {"comfyui": {"version": "v0.3.3", "commit": COMMIT_A}})
    assert problems and "pinned v0.34.0" in problems[0]


def test_commit_drift_is_reported(tmp_path):
    inventory = load_inventory(_inventory(tmp_path))
    problems = verify_components(inventory, {"comfyui": {"version": "v0.34.0", "commit": COMMIT_B}})
    assert problems and "pinned commit" in problems[0]


def test_absent_component_is_reported(tmp_path):
    inventory = load_inventory(_inventory(tmp_path))
    problems = verify_components(inventory, {})
    assert problems and "installed unknown" in problems[0]


def test_malformed_pinned_commit_is_rejected(tmp_path):
    path = _inventory(tmp_path, components={"comfyui": {"version": "v0.34.0", "commit": "abc"}})
    with pytest.raises(RuntimeInventoryError, match="malformed pinned commit"):
        verify_components(load_inventory(path), {})


def test_workflow_checksum_mismatch_fails_closed(tmp_path):
    workflow = tmp_path / "image" / "demo.json"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("{}", encoding="utf-8")
    good = _digest(workflow)
    inventory = load_inventory(_inventory(tmp_path, workflows={"image/demo.json": {"sha256": good}}))
    assert verify_file_set(inventory["workflows"], tmp_path, "workflow") == []
    workflow.write_text('{"tampered": true}', encoding="utf-8")
    problems = verify_file_set(inventory["workflows"], tmp_path, "workflow")
    assert problems and "checksum mismatch" in problems[0]


def test_missing_workflow_fails_closed(tmp_path):
    inventory = load_inventory(_inventory(
        tmp_path, workflows={"image/gone.json": {"sha256": "c" * 64}}))
    problems = verify_file_set(inventory["workflows"], tmp_path, "workflow")
    assert problems and "missing" in problems[0]


def test_entry_without_valid_sha256_is_rejected(tmp_path):
    inventory = load_inventory(_inventory(tmp_path, models={"model.safetensors": {"sha256": "nope"}}))
    with pytest.raises(RuntimeInventoryError, match="no valid sha256"):
        verify_file_set(inventory["models"], tmp_path, "model")


def test_entry_escaping_its_root_is_rejected(tmp_path):
    inventory = load_inventory(_inventory(tmp_path, workflows={"../escape.json": {"sha256": "d" * 64}}))
    with pytest.raises(RuntimeInventoryError, match="escapes its root"):
        verify_file_set(inventory["workflows"], tmp_path, "workflow")


def test_verify_runtime_reports_every_problem_together(tmp_path):
    inventory = load_inventory(_inventory(
        tmp_path,
        workflows={"image/demo.json": {"sha256": "e" * 64}},
        models={"model.safetensors": {"sha256": "f" * 64}}))
    with pytest.raises(RuntimeInventoryError) as error:
        verify_runtime({"comfyui": {"version": "v0.1.0", "commit": COMMIT_B}},
                       workflows_root=tmp_path, models_root=tmp_path, path=tmp_path / "runtime-inventory.json")
    message = str(error.value)
    assert "workflow image/demo.json: missing" in message
    assert "model model.safetensors: missing" in message
    assert "pinned v0.34.0" in message
    assert inventory["format"] == INVENTORY_FORMAT


def test_verify_runtime_passes_for_a_consistent_installation(tmp_path):
    workflow = tmp_path / "image" / "demo.json"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("{}", encoding="utf-8")
    _inventory(tmp_path, workflows={"image/demo.json": {"sha256": _digest(workflow)}})
    observed = verify_runtime({"comfyui": {"version": "v0.34.0", "commit": COMMIT_A}},
                              workflows_root=tmp_path, models_root=tmp_path,
                              path=tmp_path / "runtime-inventory.json")
    assert observed["workflows"] == ["image/demo.json"]


def test_installed_components_reads_the_image_report(tmp_path):
    root = tmp_path / "comfyui"
    root.mkdir()
    (root / "runtime-inventory.json").write_text(json.dumps(
        {"components": {"comfyui": {"version": "v0.34.0", "commit": COMMIT_A}}}), encoding="utf-8")
    assert installed_components(root)["comfyui"]["commit"] == COMMIT_A
    assert installed_components(tmp_path / "absent") == {}


def test_worker_self_test_blocks_a_drifted_gpu_runtime(monkeypatch, tmp_path):
    """A GPU node whose runtime drifted from its pin must fail its self-test."""
    from worker.service import worker_self_test

    inventory = _inventory(tmp_path, components={
        "comfyui": {"version": "v0.34.0", "commit": COMMIT_A},
        "ComfyUI-VideoHelperSuite": {"version": "1.0.4", "commit": COMMIT_B},
    })
    monkeypatch.setenv("COMFYUI_RUNTIME_INVENTORY", str(inventory))
    monkeypatch.setenv("WORKFLOWS_ROOT", str(tmp_path))
    monkeypatch.setenv("MODELS_ROOT", str(tmp_path))
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setattr("adapters.comfyui_runtime.installed_components", lambda: {
        "comfyui": {"version": "v0.34.0", "commit": COMMIT_A},
        "ComfyUI-VideoHelperSuite": {"version": "1.0.4", "commit": "c" * 40},
    })
    result = worker_self_test({"gpu_available": True}, plan={"schema": 2, "system_components": ["worker"],
                                      "selected_modules": ["image"]})["module_results"]["image"]
    assert result["status"] == "FAILED"
    assert "ComfyUI-VideoHelperSuite" in result["error"]


def test_worker_self_test_passes_for_a_matching_gpu_runtime(monkeypatch, tmp_path):
    from worker.service import worker_self_test

    inventory = _inventory(tmp_path)
    monkeypatch.setenv("COMFYUI_RUNTIME_INVENTORY", str(inventory))
    monkeypatch.setenv("WORKFLOWS_ROOT", str(tmp_path))
    monkeypatch.setenv("MODELS_ROOT", str(tmp_path))
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setattr("adapters.comfyui_runtime.installed_components", lambda: {
        "comfyui": {"version": "v0.34.0", "commit": COMMIT_A}})
    seen = {}

    class _Adapter:
        def generate_output(self, workflow, topic, task_type="image"):
            seen["workflow"] = workflow
            return b"P6\n2 2\n255\n" + b"\x22\x36\x30" * 4, "scene-001.ppm", "image"

    result = worker_self_test({"gpu_available": True}, _Adapter(), plan={"schema": 2, "system_components": ["worker"],
                                      "selected_modules": ["image"]})["module_results"]["image"]
    assert result["status"] == "PASSED"
    assert seen["workflow"] == "workflows/image/demo.json"


def test_workflow_path_has_no_non_persistent_fallback(tmp_path, monkeypatch):
    """A missing workflow must fail instead of resolving against a relative path."""
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("WORKFLOWS_ROOT", str(tmp_path / "persistent"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "image.json").write_text("{}", encoding="utf-8")
    adapter = ComfyUIAdapter()
    with pytest.raises(FileNotFoundError):
        adapter.generate_output("workflows/image.json", "topic")


def test_compose_pins_a_persistent_workflows_root():
    from pathlib import Path

    compose = (Path(__file__).parents[1] / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    worker = compose.split("  worker:", 1)[1].split("  comfyui:", 1)[0]
    # The GPU worker must resolve workflows through the mounted, persistent shared tree (#573).
    assert "WORKFLOWS_ROOT: /vertep_share/assets/workflows" in worker
    assert '"/vertep_share:/vertep_share"' in worker


# ---------------------------------------------------------------------------
# Issue #120 — immutable identity and production readiness wiring
# ---------------------------------------------------------------------------


def test_nvidia_dockerfile_pins_immutable_commits():
    from pathlib import Path

    dockerfile = (Path(__file__).parents[1] / "docker" / "comfyui-nvidia" / "Dockerfile").read_text(encoding="utf-8")
    # A floating branch/tag is forbidden: the build input must be a full commit.
    assert "VHS_VERSION=main" not in dockerfile
    comfyui = re.search(r"^ARG COMFYUI_COMMIT=([0-9a-f]{40})$", dockerfile, re.MULTILINE)
    vhs = re.search(r"^ARG VHS_COMMIT=([0-9a-f]{40})$", dockerfile, re.MULTILINE)
    assert comfyui and vhs, "both ComfyUI and the custom node must be pinned by commit"
    assert 'fetch --depth 1 origin "$COMFYUI_COMMIT"' in dockerfile
    assert 'fetch --depth 1 origin "$VHS_COMMIT"' in dockerfile


def test_nvidia_dockerfile_proves_the_pin_matches_the_recorded_commit():
    from pathlib import Path

    dockerfile = (Path(__file__).parents[1] / "docker" / "comfyui-nvidia" / "Dockerfile").read_text(encoding="utf-8")
    # The recorded commit must be proven equal to the pin, never a substitute for it.
    assert "runtime build pin mismatch" in dockerfile
    assert "raise SystemExit" in dockerfile


def test_compose_delivers_the_runtime_inventory_and_observed_report():
    from pathlib import Path

    compose = (Path(__file__).parents[1] / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    worker = compose.split("  worker:", 1)[1].split("  comfyui:", 1)[0]
    comfyui = compose.split("  comfyui:", 1)[1].split("  tts:", 1)[0]
    # Expected inventory and the observed build report reach the Worker by config.
    assert "COMFYUI_RUNTIME_INVENTORY: /data/config/comfyui-runtime-inventory.json" in worker
    assert "COMFYUI_ROOT: /data/config/comfyui-runtime" in worker
    assert '"./config/comfyui-runtime:/data/runtime-report"' in comfyui


def test_production_gpu_readiness_blocks_when_inventory_is_missing(monkeypatch):
    from worker.service import worker_self_test

    monkeypatch.delenv("COMFYUI_RUNTIME_INVENTORY", raising=False)
    monkeypatch.setenv("DEMO_MODE", "false")
    result = worker_self_test({"gpu_available": True}, plan={"schema": 2, "system_components": ["worker"],
                                      "selected_modules": ["image"]})["module_results"]["image"]
    assert result["status"] == "FAILED"
    assert "COMFYUI_RUNTIME_INVENTORY" in result["error"]


def test_demo_gpu_readiness_does_not_require_inventory(monkeypatch):
    from worker.service import worker_self_test

    monkeypatch.delenv("COMFYUI_RUNTIME_INVENTORY", raising=False)
    monkeypatch.setenv("DEMO_MODE", "true")

    class _Adapter:
        def generate_output(self, workflow, topic, task_type="image"):
            return b"P6\n2 2\n255\n" + b"\x22\x36\x30" * 4, "scene-001.ppm", "image"

    assert worker_self_test({"gpu_available": True}, _Adapter(), plan={"schema": 2, "system_components": ["worker"],
                                      "selected_modules": ["image"]})["module_results"]["image"]["status"] == "PASSED"


def test_worker_rejects_signature_only_media_for_runtime_inventory():
    """Issue #178.3 / #121: signature-only or truncated media must be rejected.
    This test demonstrates the media signature check used by GPU pipeline
    is fail-closed for signature-only payloads, supporting runtime inventory
    integrity requirements.
    """
    from worker.role_executor import verify_media

    # PNG signature only
    with pytest.raises(RuntimeError, match="media signature|too short"):
        verify_media(b"\x89PNG\r\n\x1a\n", ".png")
    # JPEG signature only
    with pytest.raises(RuntimeError, match="media signature|too short"):
        verify_media(b"\xff\xd8\xff", ".jpg")
    # Truncated video
    with pytest.raises(RuntimeError, match="media signature"):
        verify_media(b"\x00\x00\x00", ".mp4")


def test_amd_dockerfile_has_runtime_parity_with_nvidia():
    """#538 AC8: the AMD image ships VHS (VHS_VideoCombine), records VHS and IPAdapter in
    runtime-inventory.json and publishes it to /data/runtime-report, like NVIDIA."""
    from pathlib import Path

    docker = Path(__file__).parents[1] / "docker"
    amd = (docker / "comfyui-amd" / "Dockerfile").read_text(encoding="utf-8")
    nvidia = (docker / "comfyui-nvidia" / "Dockerfile").read_text(encoding="utf-8")
    for argument in ("COMFYUI_COMMIT", "VHS_COMMIT", "IPADAPTER_COMMIT"):
        pin = re.search(rf"^ARG {argument}=([0-9a-f]{{40}})$", nvidia, re.MULTILINE)
        assert pin and f"ARG {argument}={pin.group(1)}" in amd, argument
        assert f'fetch --depth 1 origin "${argument}"' in amd
    assert "ComfyUI-VideoHelperSuite/requirements.txt" in amd
    assert '"ComfyUI-VideoHelperSuite": {"version": vhs_pin' in amd
    assert '"ComfyUI_IPAdapter_plus": {"version": ipadapter_pin' in amd
    assert "runtime build pin mismatch" in amd
    assert "COPY docker/comfyui-nvidia/entrypoint.sh /usr/local/bin/vertep-comfyui-entrypoint.sh" in amd
    assert 'ENTRYPOINT ["/usr/local/bin/vertep-comfyui-entrypoint.sh"]' in amd
    entrypoint = (docker / "comfyui-nvidia" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "/data/runtime-report" in entrypoint

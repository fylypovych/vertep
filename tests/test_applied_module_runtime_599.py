"""Applied module IDs, not legacy role environment, drive local runtime features."""
import json

from core import health_checks
from worker import node_role


def _plan(tmp_path, *, components, modules, capabilities, runtimes=()):
    plan = {"schema": 2, "system_components": components, "selected_modules": modules,
            "capabilities": capabilities, "engine_runtimes": list(runtimes)}
    (tmp_path / "deployment-plan.json").write_text(json.dumps(plan))
    return plan


def test_universal_worker_uses_applied_module_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "credentials.json"))
    monkeypatch.setenv("NODE_ROLE", "gpu")
    monkeypatch.setenv("NODE_ADDITIONAL_ROLES", "gpu,voice")
    monkeypatch.setenv("NODE_CAPABILITIES", "image_generation")
    monkeypatch.setenv("SUPPORTED_TASKS", "image")
    _plan(tmp_path, components=["worker"], modules=["text"],
          capabilities=["text_generation", "video_assembly"])

    assert node_role.effective_modules() == {"text"}
    assert node_role.node_capabilities() == ["text_generation", "video_assembly"]
    assert node_role.detect_hardware_capabilities({"gpu_available": True}) == node_role.node_capabilities()
    assert {"script", "assembly", "storyboard"} <= set(node_role.supported_tasks())
    assert "image" not in node_role.supported_tasks()


def test_core_health_selects_actual_and_explicit_modules(tmp_path, monkeypatch):
    import core.first_run as first_run
    monkeypatch.setattr(first_run, "config_root", lambda: tmp_path)
    monkeypatch.setenv("NODE_ADDITIONAL_ROLES", "gpu,text")
    _plan(tmp_path, components=["core", "worker"], modules=["audio"], capabilities=["speech_synthesis"])

    roles, required = health_checks.health_selection("core")
    assert roles == {"audio"}
    assert "tts" in required and "gpu" not in required and "ollama" not in required
    roles, required = health_checks.health_selection("core", selected_modules=["image"])
    assert roles == {"image"}
    assert {"gpu", "cuda", "comfyui"} <= required and "tts" not in required


def test_engine_only_core_worker_advertises_assembly(tmp_path, monkeypatch):
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "credentials.json"))
    _plan(tmp_path, components=["core", "worker"], modules=[],
          capabilities=["video_assembly"], runtimes=["moneyprinter"])
    assert node_role.effective_modules() == set()
    assert not node_role.system_worker_only()
    assert node_role.node_capabilities() == ["video_assembly"]
    assert node_role.supported_tasks() == ["assembly"]


def test_cpu_host_keeps_image_selection_but_disables_image_runtime(tmp_path, monkeypatch):
    import core.first_run as first_run
    monkeypatch.setattr(first_run, "config_root", lambda: tmp_path)
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "credentials.json"))
    monkeypatch.setenv("VERTEP_DEPLOYMENT_FILE", "config/deployment-services.json")
    monkeypatch.setenv("DEMO_MODE", "false")  # demo stand-ins keep the image module on CPU hosts
    plan = _plan(tmp_path, components=["core", "worker"], modules=["image", "text"],
                 capabilities=["orchestration", "image_generation", "video_assembly", "text_generation"])
    (tmp_path / "hardware.json").write_text(json.dumps({"gpu": {"vendor": "none"}}))

    roles, required = health_checks.health_selection("core")
    assert roles == {"text"}
    assert "gpu" not in required and "comfyui" not in required
    assert node_role.node_capabilities() == ["text_generation", "video_assembly"]
    assert "image" not in node_role.supported_tasks() and "script" in node_role.supported_tasks()
    assert node_role.modular_plan()["selected_modules"] == plan["selected_modules"]

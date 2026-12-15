"""Role and capabilities this Worker node advertises."""

import json
import os
from pathlib import Path

from core.deployment_plan import ENGINE_RUNTIMES, deployment_services, is_core_system_worker, plan_scope


def _config_dir() -> Path:
    return Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).parent


def _applied_plan() -> dict:
    config = _config_dir()
    try:
        plan = json.loads((config / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    return plan if isinstance(plan, dict) else {}


def system_worker_only() -> bool:
    plan = _applied_plan()
    if plan.get("schema") == 2 and not effective_modules(plan):
        plan = {**plan, "selected_modules": []}
    return is_core_system_worker(plan)


MODULE_TASKS = {
    "image": {"image", "video", "assembly", "lora_train", "lipsync"},
    "text": {"text", "script", "storyboard", "assembly", "knowledge_extract"},
    "audio": {"voice", "stt"},
    "publisher": {"publish"},
    "backup": {"backup"},
}


def modular_plan() -> dict | None:
    plan = _applied_plan()
    return plan if plan.get("schema") == 2 else None


def effective_modules(plan: dict) -> set[str]:
    modules = set(plan.get("selected_modules") or [])
    try:
        hardware = json.loads((_config_dir() / "hardware.json").read_text(encoding="utf-8"))
        if (hardware.get("gpu") or {}).get("vendor") == "none":
            modules.discard("image")
    except (OSError, ValueError, AttributeError):
        pass
    return modules


def engine_runtimes() -> set[str]:
    plan = modular_plan()
    return (set(plan.get("engine_runtimes") or []) if plan is not None
            else {item.strip() for item in os.getenv("NODE_ENGINE_RUNTIMES", "").split(",") if item.strip()})


def execution_scope() -> tuple[str | None, list[str]]:
    plan = _applied_plan()
    if plan.get("schema") == 2:
        components = plan.get("system_components") or []
        role = "core" if "core" in components else "worker" if "worker" in components else None
        return ("unassigned", []) if plan.get("setup_pending") else (role, sorted(effective_modules(plan)))
    role, modules = plan_scope(plan)
    return (role or os.getenv("NODE_ROLE"), modules)


def configured_role() -> str:
    role = execution_scope()[0] or "gpu"
    if role != "unassigned":
        return role
    try:
        return str(json.loads((Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).parent
                               / "installation.json").read_text())["node_role"])
    except (OSError, ValueError, KeyError):
        return "gpu"


def node_capabilities() -> list[str]:
    if system_worker_only():
        return []
    plan = modular_plan()
    if plan is not None:
        if plan.get("setup_pending"):
            return []
        capabilities = set(plan.get("capabilities") or [])
        profiles = (deployment_services() or {}).get("execution", {})
        applied = set(plan.get("selected_modules") or [])
        active = effective_modules(plan)
        if "core" in (plan.get("system_components") or []):
            applied.add("core")
        if profiles:
            declared_active = {cap for module in active for cap in profiles.get(module, {}).get("capabilities", ())}
            declared_active.update(cap for runtime in engine_runtimes()
                                   for cap in ENGINE_RUNTIMES.get(runtime, {}).get("capabilities", ()))
            # Remove capabilities owned only by a disabled module or by CORE itself,
            # while retaining explicit additions carried by the applied plan.
            removed = {cap for module in applied - active for cap in profiles.get(module, {}).get("capabilities", ())}
            capabilities -= removed - declared_active
        return sorted(capabilities)
    # Assembly is CPU work; both CPU Text and GPU Workers may execute it.
    defaults = {"gpu": "image_generation,image_upscale,controlnet,inpainting,video_generation,video_assembly",
                "text": "text_generation,video_assembly", "voice": "speech_synthesis",
                "publisher": "publishing", "backup": "backup,snapshot,archive",
                "monitoring": "metrics,logs,alerting"}
    role = configured_role()
    raw = os.getenv("NODE_CAPABILITIES")
    if not raw:
        raw = defaults.get(role, "")
    return sorted({item.strip() for item in raw.split(",") if item.strip()})


def supported_tasks() -> list[str]:
    if system_worker_only():
        return []
    plan = modular_plan()
    if plan is not None:
        if plan.get("setup_pending"):
            return []
        tasks = {task for module in effective_modules(plan) for task in MODULE_TASKS.get(module, ())}
        tasks.update(task for runtime in engine_runtimes() for task in ENGINE_RUNTIMES.get(runtime, {}).get("tasks", ()))
        return sorted(tasks)
    defaults = {
        "gpu": "image,video,assembly",
        "text": "text,script,storyboard,assembly",
        "voice": "voice",
        "publisher": "publish",
        "backup": "backup",
    }
    raw = os.getenv("SUPPORTED_TASKS") or defaults.get(configured_role(), "")
    return list(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))


def requires_gpu() -> bool:
    if modular_plan() is not None:
        return ("image" in execution_scope()[1] and configured_role() == "worker"
                and os.getenv("DEMO_MODE", "false").lower() != "true")
    default = "true" if configured_role() == "gpu" else "false"
    return (os.getenv("WORKER_REQUIRE_GPU", default).lower() == "true"
            and os.getenv("DEMO_MODE", "false").lower() != "true")


def synced_config_path() -> Path:
    return Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).with_name("synced-node-config.json")


def read_synced_allowed_capabilities(path: Path | None = None) -> list[str] | None:
    target = path or synced_config_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("allowed_capabilities"), list):
        return None
    return sorted({str(item).strip() for item in data["allowed_capabilities"] if isinstance(item, str) and item.strip()})


def save_synced_node_config(config: dict, path: Path | None = None) -> Path:
    target = path or synced_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {
        "allowed_capabilities": sorted({
            str(item).strip() for item in (config.get("allowed_capabilities") or [])
            if isinstance(item, str) and item.strip()
        }),
        "heartbeat_seconds": int(config.get("heartbeat_seconds") or 15),
    }
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def detect_hardware_capabilities(metrics: dict | None = None) -> list[str]:
    detected = set(node_capabilities())
    if modular_plan() is not None:
        return sorted(detected)
    if metrics and metrics.get("gpu_available"):
        detected.update({"image_generation", "image_upscale", "controlnet", "inpainting", "video_generation", "video_assembly"})
    if configured_role() == "worker":
        detected.add("video_assembly")
    return sorted(detected)

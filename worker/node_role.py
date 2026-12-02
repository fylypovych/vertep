"""Role and capabilities this Worker node advertises."""

import json
import os
from pathlib import Path

from core.deployment_plan import is_core_system_worker, plan_scope


def _applied_plan() -> dict:
    config = Path(os.getenv("NODE_CONFIG_PATH", "/data/config/node-credentials.json")).parent
    try:
        plan = json.loads((config / "deployment-plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    return plan if isinstance(plan, dict) else {}


def system_worker_only() -> bool:
    return is_core_system_worker(_applied_plan())


def execution_scope() -> tuple[str | None, list[str]]:
    role, modules = plan_scope(_applied_plan())
    if role and role != "unassigned":
        return role, modules
    return os.getenv("NODE_ROLE"), [
        item.strip() for item in os.getenv("NODE_ADDITIONAL_ROLES", "").split(",") if item.strip()
    ]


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
    if metrics and metrics.get("gpu_available"):
        detected.update({"image_generation", "image_upscale", "controlnet", "inpainting", "video_generation", "video_assembly"})
    if configured_role() == "worker":
        detected.add("video_assembly")
    return sorted(detected)

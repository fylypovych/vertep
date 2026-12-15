"""Administrator upload of the local ComfyUI self-test checkpoint."""

import json
import os
import re
import shutil
import struct
from pathlib import Path

from .deployment_plan import plan_scope
from .first_run import _read

CHUNK_BYTES = 8 * 1024 * 1024
MAX_HEADER_BYTES = 16 * 1024 * 1024


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.safetensors")


def checkpoint_dir() -> Path | None:
    """The shared ComfyUI checkpoints folder (/vertep_share/models/comfyui/checkpoints)."""
    root = os.getenv("VERTEP_COMFYUI_CHECKPOINT_ROOT")
    plan = _read("deployment-plan.json")
    if plan.get("schema") == 2:
        enabled = "core" in plan.get("system_components", []) and "image" in plan.get("selected_modules", [])
    else:
        role, modules = plan_scope(plan)
        enabled = role == "core" and "gpu" in modules
    if not root or not enabled:
        return None
    directory = Path(root)
    return directory if directory.is_dir() else None


def valid_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name or ""))


def selected_checkpoint() -> str:
    """The administrator's choice, persisted in provider overrides and delivered to Workers."""
    from .provider_switch import load_provider_overrides
    return load_provider_overrides().get("COMFYUI_CHECKPOINT") or os.getenv("COMFYUI_CHECKPOINT", "model.safetensors")


def installed_checkpoints(directory: Path) -> list[str]:
    return sorted(item.name for item in directory.iterdir() if item.is_file() and valid_name(item.name))


def checkpoint_target(name: str | None = None) -> Path | None:
    directory = checkpoint_dir()
    name = name or selected_checkpoint()
    if directory is None or not valid_name(name):
        return None
    return directory / name


def select_checkpoint(name: str, actor: str | None = None) -> None:
    """Persist the active checkpoint; heartbeats carry it to the Worker as COMFYUI_CHECKPOINT."""
    from .provider_switch import set_executor_override
    set_executor_override("COMFYUI_CHECKPOINT", name, actor, "compute")


def _validate_checkpoint(data: bytes, total: int) -> None:
    if len(data) < 8:
        raise ValueError("Invalid safetensors header")
    header_size = struct.unpack_from("<Q", data)[0]
    if not 0 < header_size <= MAX_HEADER_BYTES or header_size + 8 > len(data):
        raise ValueError("Invalid safetensors header size")
    header = json.loads(data[8:8 + header_size])
    if not isinstance(header, dict):
        raise ValueError("Invalid safetensors metadata")
    offsets = []
    for key, tensor in header.items():
        if key == "__metadata__":
            continue
        limits = tensor.get("data_offsets") if isinstance(tensor, dict) else None
        if not isinstance(limits, list) or len(limits) != 2 or any(type(n) is not int for n in limits):
            raise ValueError("Invalid safetensors offsets")
        offsets.append(tuple(limits))
    end = 0
    for start, stop in sorted(offsets):
        if start != end or stop < start:
            raise ValueError("Invalid safetensors data layout")
        end = stop
    if not offsets or end <= 0 or end + header_size + 8 != total:
        raise ValueError("Safetensors size does not match the model metadata")


def upload_chunk(target: Path, upload_id: str, offset: int, total: int, chunk: bytes) -> dict:
    import fcntl

    partial = target.with_name(f".{target.name}.part")
    owner = target.with_name(f".{target.name}.upload")
    lock_path = target.with_name(f".{target.name}.lock")
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            raise FileExistsError("Checkpoint is already installed")
        identity = f"{upload_id}:{total}"
        if offset == 0:
            existing = partial.stat().st_size if partial.is_file() else 0
            if total > shutil.disk_usage(target.parent).free + existing:
                raise OSError("Not enough space for checkpoint")
            with partial.open("wb"):
                pass
            owner.write_text(identity, encoding="ascii")
        if not owner.is_file() or owner.read_text(encoding="ascii") != identity or not partial.is_file():
            raise FileExistsError("Another checkpoint upload has started")
        if partial.stat().st_size != offset:
            raise FileExistsError("Unexpected checkpoint upload offset")
        with partial.open("ab") as output:
            try:
                output.write(chunk)
                output.flush()
                if offset + len(chunk) == total:
                    with partial.open("rb") as model:
                        _validate_checkpoint(model.read(MAX_HEADER_BYTES + 8), total)
                    os.fsync(output.fileno())
            except (OSError, ValueError):
                output.truncate(offset)
                raise
        complete = offset + len(chunk) == total
        if complete:
            os.link(partial, target)
            partial.unlink()
            owner.unlink()
        return {"received": offset + len(chunk), "installed": complete}

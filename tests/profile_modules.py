"""Gateway doubles for suites using fixture directories instead of PostgreSQL containers."""
import base64
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from urllib.parse import unquote

from core.configuration import CharacterConfig, missing_character_files, read_import_profile, save_character
from core.models import Channel


def characters(method, parts, body, params):
    root = Path(os.getenv("CHARACTERS_ROOT", "characters"))
    if not parts and method == "GET":
        return 200, [read_import_profile(root, p.parent.name).model_dump()
                     for p in sorted(root.glob("*/character.json")) if not missing_character_files(root, p.parent.name)]
    cid = parts[0] if parts else body.get("id") or "ch-" + uuid.uuid4().hex[:9]
    directory = root / cid
    if not directory.resolve().is_relative_to(root.resolve()) or cid in {".", ".."}:
        return 400, {}
    if parts[1:2] == ["can-generate"]:
        if not directory.exists():
            return 200, {"allowed": False, "reasons": ["Character not found"]}
        missing = missing_character_files(root, cid)
        return 200, {"allowed": not missing, "reasons": ["incomplete: missing " + ", ".join(missing)] if missing else [],
                     "owner_brand_id": params.get("brand_id")}
    if parts[1:2] == ["references"]:
        folder = directory / "references"
        def entry(path):
            data = path.read_bytes()
            return {"filename": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if len(parts) == 3:
            path = folder / parts[2]
            if path.parent != folder or not path.is_file():
                return 404, {}
            if method == "DELETE":
                path.unlink()
                return 200, {"deleted": path.name}
            return 200, path.read_bytes()
        if method == "GET":
            return 200, [entry(p) for p in sorted(folder.glob("*")) if p.is_file()]
        from core.character_references import _suffix, MAX_REFERENCES
        raw = base64.b64decode(body["data_base64"])
        if not _suffix(raw):
            return 422, {}
        path = folder / (hashlib.sha256(raw).hexdigest()[:16] + _suffix(raw))
        if not path.exists() and len(list(folder.glob("*"))) >= MAX_REFERENCES:
            return 422, {}
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return 201, entry(path)
    if method in {"POST", "PUT"}:
        if method == "POST" and directory.exists():
            return 409, {}
        config = CharacterConfig.model_validate({**body, "id": cid})
        save_character(root, config)
        return 201, config.model_dump()
    if not (directory / "character.json").exists():
        return 404, {}
    if method == "DELETE":
        shutil.rmtree(directory)
        return 200, {"deleted": cid}
    if missing_character_files(root, cid):
        return 422, {"error": "incomplete character"}
    return 200, read_import_profile(root, cid).model_dump()


def brands(method, parts, body, params):
    from core.state import store
    repo = store.repository
    if parts[0] == "channels" or parts[-1] == "channels":
        if method == "POST":
            channel = Channel(**body, channel_id="ch-" + uuid.uuid4().hex[:12], brand_id=parts[1])
            repo.save_channel(channel)
            return 201, channel.model_dump()
        if len(parts) == 1:
            return 200, [c.model_dump() for c in repo.list_channels(params.get("brand_id"))]
        channel = repo.get_channel(parts[1])
        if channel is None:
            return 404, {}
        if method == "DELETE":
            repo.delete_channel(parts[1])
        if method == "PUT":
            channel = channel.model_copy(update=body)
            repo.save_channel(channel)
        return 200, channel.model_dump()
    root = Path(os.getenv("BRANDS_ROOT", "brands"))
    if len(parts) == 1 and method == "GET":
        return 200, [json.loads(p.read_text()) for p in sorted(root.glob("*/brand.json"))]
    path = root / (parts[1] if len(parts) > 1 else body["id"]) / "brand.json"
    if method in {"PUT", "POST"}:
        if method == "POST" and path.exists():
            return 409, {}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body))
    if not path.exists():
        return 404, {}
    data = json.loads(path.read_text())
    if method == "DELETE":
        shutil.rmtree(path.parent)
    return 200, data


def install(setattr_):
    from core.module import gateway
    from core.api import characters as api, jobs
    real = gateway.call_module

    def request(module_id, method, route, params=None, json_body=None, **options):
        answer = real(module_id, method, route, params, json_body, **options)
        if answer is not None or module_id not in {"characters", "brands"} or gateway.module_registered(module_id):
            return answer
        parts = [unquote(segment) for segment in route.strip("/").split("/")]
        if module_id == "characters" and parts[0] == "characters" and (
                len(parts) < 3 or parts[2] in {"references", "can-generate"}):
            return characters(method, parts[1:], json_body or {}, params or {})
        if module_id == "brands" and parts[0] in {"brands", "channels"}:
            return brands(method, parts, json_body or {}, params or {})
        return None

    for owner in (gateway, api, jobs):
        setattr_(owner, "call_module", request)

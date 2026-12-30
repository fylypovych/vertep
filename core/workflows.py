import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from adapters.comfyui import SUPPORTED_PLACEHOLDERS

WORKFLOW_TYPES = {"image", "video", "character"}
SAFE_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}\.json$")
VERSION_DIR = "versions"
DEFAULT_IMAGE_WORKFLOW = "workflows/image/demo.json"
DEFAULT_REFERENCE_WORKFLOW = "workflows/image/ip-adapter.json"


def reference_workflow_path() -> str:
    return os.getenv("COMFYUI_REFERENCE_WORKFLOW", DEFAULT_REFERENCE_WORKFLOW)



def character_workflow(character, kind: str) -> str | None:
    """Prefer the typed field; preserve a compatible legacy workflow."""
    generation = getattr(character, "generation", None) or {}
    explicit = generation.get(f"{kind}_workflow")
    if explicit:
        return explicit
    legacy = generation.get("workflow") or getattr(character, "workflow", None)
    if isinstance(legacy, str) and legacy.startswith(f"workflows/{kind}/"):
        return legacy
    return None


def workflow_metadata(reference: str | None, root: str | Path | None = None) -> dict:
    if not isinstance(reference, str):
        return {}
    parts = Path(reference).as_posix().split("/")
    if len(parts) != 3 or parts[0] != "workflows":
        return {}
    registry = WorkflowRegistry(root or os.getenv("WORKFLOWS_ROOT", "workflows"))
    registry._validate_path(parts[1], parts[2])
    return registry._load_meta(parts[1], parts[2])

class WorkflowUsageUnavailable(ValueError):
    """Dependencies unavailable; never interpret as unused."""


class WorkflowInUseError(ValueError):
    def __init__(self, message: str, usage: dict):
        super().__init__(message)
        self.message = message
        self.usage = usage



def _estimate_workflow_vram_mb(workflow: dict, meta: dict | None = None) -> int:
    """Resolve minimum VRAM requirement (MB) from sidecar metadata or known Wan2.2 nodes."""
    if isinstance(meta, dict):
        declared = meta.get("min_vram_mb")
        if isinstance(declared, int) and declared > 0:
            return declared
    serialized = json.dumps(workflow).lower()
    node_types = {
        node.get("class_type")
        for node in workflow.values()
        if isinstance(node, dict) and isinstance(node.get("class_type"), str)
    }
    if "wan_14b_model" in serialized or ("wan2.2" in serialized and "14b" in serialized):
        return 24576
    if "Wan22ImageToVideoLatent" in node_types or "wan_unet_model" in serialized or "wan2.2" in serialized:
        return 12288
    return 0


def workflow_min_vram_mb(workflow_ref: str | None, root: str | Path | None = None) -> int:
    """Return the declared/estimated minimum VRAM (MB) for a workflow reference."""
    if not workflow_ref or not isinstance(workflow_ref, str):
        return 0
    wf_root = Path(root or os.getenv("WORKFLOWS_ROOT", "workflows")).resolve()
    ref_path = Path(workflow_ref)
    if ref_path.is_absolute():
        resolved = ref_path.resolve()
    elif ref_path.parts and ref_path.parts[0] == "workflows":
        resolved = (wf_root / Path(*ref_path.parts[1:])).resolve()
    else:
        resolved = (wf_root / ref_path).resolve()
    if resolved != wf_root and wf_root not in resolved.parents:
        return 0
    if not resolved.is_file():
        return 0
    meta_path = resolved.parent / f"{resolved.name}.meta.json"
    meta: dict | None = None
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, ValueError):
            meta = None
    try:
        workflow = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return int((meta or {}).get("min_vram_mb") or 0)
    if not isinstance(workflow, dict):
        return int((meta or {}).get("min_vram_mb") or 0)
    return _estimate_workflow_vram_mb(workflow, meta)


def validate_workflow(workflow: dict, meta: dict | None = None) -> Dict[str, Any]:
    errors = []
    warnings = []
    schema_info = {
        "node_count": 0,
        "node_types": [],
        "has_placeholders": [],
        "estimated_vram_mb": 0,
    }

    if not isinstance(workflow, dict) or not workflow:
        return {"valid": False, "errors": ["Workflow must be a non-empty object"], "warnings": [], "schema": schema_info}

    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            errors.append(f"Node {node_id} must be an object")
            continue
        schema_info["node_count"] += 1
        class_type = node.get("class_type")
        if not isinstance(class_type, str):
            errors.append(f"Node {node_id} has no class_type")
        else:
            schema_info["node_types"].append(class_type)
        if not isinstance(node.get("inputs", {}), dict):
            errors.append(f"Node {node_id} inputs must be an object")
        elif isinstance(class_type, str):
            for name, value in node.get("inputs", {}).items():
                if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                        and type(value[1]) is int and value[0] not in workflow):
                    errors.append(f"Node {node_id} input {name} refers to a missing node {value[0]}")
        if "meta" in node and isinstance(node["meta"], dict):
            if "title" in node["meta"]:
                pass

    serialized = json.dumps(workflow)
    for placeholder in re.findall(r"\{\{([A-Z0-9_]+)\}\}", serialized):
        if placeholder not in SUPPORTED_PLACEHOLDERS:
            errors.append(f"Unsupported placeholder: {placeholder}")
        else:
            if placeholder not in schema_info["has_placeholders"]:
                schema_info["has_placeholders"].append(placeholder)

    schema_info["estimated_vram_mb"] = _estimate_workflow_vram_mb(workflow, meta)

    if schema_info["node_count"] == 0:
        warnings.append("Workflow has no nodes")

    if schema_info["node_count"] > 50:
        warnings.append(f"Large workflow ({schema_info['node_count']} nodes), consider splitting")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "schema": schema_info,
    }


class WorkflowRegistry:
    def __init__(self, root: str | Path = "workflows"):
        self.root = Path(root)

    def list(self) -> List[Dict]:
        result = []
        for kind in WORKFLOW_TYPES:
            for path in (self.root / kind).glob("*.json"):
                if path.name.endswith(".meta.json") or path.parent.name == VERSION_DIR:
                    continue
                meta = self._load_meta(kind, path.name)
                try:
                    workflow = json.loads(path.read_text(encoding="utf-8"))
                    validation = validate_workflow(workflow, meta=meta)
                except (OSError, ValueError) as error:
                    validation = {"valid": False, "errors": [str(error)], "warnings": [], "schema": {}}
                entry = {
                    "type": kind,
                    "name": path.name,
                    "path": f"workflows/{kind}/{path.name}",
                    **validation,
                }
                if meta:
                    entry["meta"] = meta
                min_vram = (validation.get("schema") or {}).get("estimated_vram_mb", 0)
                if min_vram:
                    entry["min_vram_mb"] = min_vram
                result.append(entry)
        return sorted(result, key=lambda item: (item["type"], item["name"]))

    def _collect_usage(self, reference: str) -> dict:
        from core.character_references import _safe_reference
        from urllib.parse import quote
        from core.state import store

        dependent_jobs = [
            {"job_id": job.job_id, "topic": job.topic, "status": job.status.value}
            for job in list(store.jobs.values())
            if job.workflow == reference
        ]
        ref_workflow = reference_workflow_path()
        import httpx
        from .module.gateway import call_module, module_registered
        from .configuration import CharacterConfig

        def read_characters(route):
            try:
                return call_module("characters", "GET", route)
            except (httpx.HTTPError, ValueError, OSError) as error:
                raise WorkflowUsageUnavailable("Characters module is unavailable") from error

        answer = read_characters("/characters")
        if answer is None and not module_registered("characters"):
            # A lifecycle-installed module might not have reported any instances yet.
            from .workflow.runtime import module_runtime
            runtime = module_runtime()
            if runtime is not None and runtime.modules.installed_manifest("characters") is None:
                answer = (200, [])  # never installed: no character can use the workflow
        if not answer or answer[0] != 200 or not isinstance(answer[1], list):
            raise WorkflowUsageUnavailable("Characters module is unavailable")
        dependent_characters = []
        # The list includes generation, workflow and references: no N+1 full-profile GETs.
        for item in answer[1]:
            if (not isinstance(item, dict) or not item.get("id")
                    or "workflow" not in item or "generation" not in item):
                raise WorkflowUsageUnavailable("Characters module returned incomplete workflow dependencies")
            try:
                profile = CharacterConfig.model_validate(item)
            except ValueError as error:
                raise WorkflowUsageUnavailable("Characters module returned invalid workflow dependencies") from error
            cid = profile.id

            def has_references():
                references = item.get("references")
                if "references" not in item:
                    response = read_characters(f"/characters/{quote(cid, safe='')}/references")
                    if not response or response[0] != 200:
                        raise WorkflowUsageUnavailable("Characters references are unavailable")
                    references = response[1]
                if not isinstance(references, list):
                    raise WorkflowUsageUnavailable("Characters module returned invalid references")
                if any(not isinstance(ref, dict) or not isinstance(ref.get("filename"), str)
                       or not _safe_reference(ref["filename"]) or not isinstance(ref.get("sha256"), str)
                       for ref in references):
                    raise WorkflowUsageUnavailable("Characters module returned invalid references")
                return bool(references)

            workflow = profile.generation.get("workflow")
            configured = {"generation": workflow, "character": profile.workflow,
                          "image_workflow": profile.generation.get("image_workflow"),
                          "video_workflow": profile.generation.get("video_workflow")}
            matched = next((field for field, selected in configured.items() if selected == reference), None)
            if matched:
                dependent_characters.append({"character_id": cid, "field": matched})
            elif (reference == ref_workflow and (configured["image_workflow"] or workflow or profile.workflow or DEFAULT_IMAGE_WORKFLOW)
                  == DEFAULT_IMAGE_WORKFLOW and has_references()):
                dependent_characters.append({"character_id": cid, "field": "references", "automatic": True})

        automatic_usage = []
        if reference == ref_workflow:
            automatic_usage.append({
                "scope": "character_references",
                "label": "Кадри персонажів з еталонними зображеннями (автоматично)",
            })

        return {
            "workflow": reference,
            "jobs": dependent_jobs,
            "characters": dependent_characters,
            "automatic": automatic_usage,
            "total_jobs": len(dependent_jobs),
            "total_characters": len(dependent_characters),
            "total_automatic": len(automatic_usage),
        }

    def usage(self, kind: str, name: str) -> dict:
        self._validate_path(kind, name)
        reference = f"workflows/{kind}/{name}"
        return self._collect_usage(reference)

    def load(self, kind: str, name: str) -> dict:
        self._validate_path(kind, name)
        path = self.root / kind / name
        workflow = json.loads(path.read_text(encoding="utf-8"))
        meta = self._load_meta(kind, name)
        validation = validate_workflow(workflow, meta=meta)
        return {
            "workflow": workflow,
            "validation": validation,
            "meta": meta,
        }

    def save(self, kind: str, name: str, workflow: dict, force: bool = False,
             *, metadata: dict | None = None) -> dict:
        self._validate_path(kind, name)
        meta = dict(self._load_meta(kind, name) if metadata is None else metadata)
        validation = validate_workflow(workflow, meta)
        if not validation["valid"]:
            raise ValueError("; ".join(validation["errors"]))

        directory = self.root / kind
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name

        if path.exists() and not force:
            existing = json.loads(path.read_text(encoding="utf-8"))
            existing_validation = validate_workflow(existing)
            if existing_validation["valid"]:
                self._archive_version(kind, name, existing)
                raise ValueError(
                    "Workflow already exists and is valid. Use force=true to overwrite. "
                    "Previous version archived."
                )

        if path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            self._archive_version(kind, name, previous)
            if previous != workflow and metadata is None and meta.get("origin") == "comfyui":
                meta.pop("verified_sha256", None)
                meta["verified"] = False

        path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")
        meta["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._save_meta(kind, name, meta)
        return {
            "type": kind,
            "name": name,
            "valid": True,
            "validation": validation,
        }

    def delete(self, kind: str, name: str, force: bool = False) -> dict:
        self._validate_path(kind, name)
        reference = f"workflows/{kind}/{name}"

        usage = self._collect_usage(reference)
        dependent_jobs = usage["jobs"]
        dependent_characters = usage["characters"]
        automatic_usage = usage["automatic"]

        dependencies = {
            "jobs": dependent_jobs,
            "characters": dependent_characters,
            "automatic": automatic_usage,
        }

        has_dependencies = bool(dependent_jobs or dependent_characters or automatic_usage)

        if has_dependencies and not force:
            parts = []
            if dependent_characters:
                parts.append(", ".join(f"персонаж {item['character_id']}" for item in dependent_characters))
            if automatic_usage:
                parts.append(
                    ", ".join(item["label"] for item in automatic_usage)
                    + " — оберіть інший дефолтний шаблон (COMFYUI_REFERENCE_WORKFLOW) перед видаленням"
                )
            if dependent_jobs:
                parts.append(", ".join(f"завдання {item['job_id']}" for item in dependent_jobs))
            references = "; ".join(parts) or "інші ресурси"
            raise WorkflowInUseError(
                message="Робочий процес використовується у: " + references
                + " (referenced by other resources); використовуйте force=true to delete anyway.",
                usage=dependencies
            )

        path = self.root / kind / name
        if not path.exists():
            raise FileNotFoundError("Workflow not found")

        self._archive_version(kind, name, json.loads(path.read_text(encoding="utf-8")), deleted=True)
        path.unlink()
        meta_path = self.root / kind / f"{name}.meta.json"
        if meta_path.exists():
            meta_path.unlink()

        return {
            "deleted": reference,
            "dependencies": dependencies if has_dependencies else None,
            "archived": True,
        }

    def get_versions(self, kind: str, name: str) -> List[Dict]:
        self._validate_path(kind, name)
        versions_dir = self.root / kind / VERSION_DIR
        if not versions_dir.exists():
            return []

        versions = []
        for vpath in sorted(versions_dir.glob(f"{name}.v*.json")):
            try:
                version_num = int(vpath.stem.split(".v")[-1])
                meta_path = versions_dir / f"{name}.v{version_num}.meta.json"
                meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
                versions.append({
                    "version": version_num,
                    "archived_at": meta.get("archived_at"),
                    "deleted": meta.get("deleted", False),
                    "size_bytes": vpath.stat().st_size,
                })
            except Exception:
                pass
        return sorted(versions, key=lambda v: v["version"], reverse=True)

    def load_version(self, kind: str, name: str, version: int) -> dict:
        self._validate_path(kind, name)
        versions_dir = self.root / kind / VERSION_DIR
        vpath = versions_dir / f"{name}.v{version}.json"
        if not vpath.exists():
            raise FileNotFoundError(f"Version {version} not found")
        workflow = json.loads(vpath.read_text(encoding="utf-8"))
        meta_path = versions_dir / f"{name}.v{version}.meta.json"
        archive_meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        meta = archive_meta.get("workflow_metadata", {})
        validation = validate_workflow(workflow, meta)
        return {
            "workflow": workflow,
            "validation": validation,
            "meta": {**archive_meta, **meta},
        }

    def restore_version(self, kind: str, name: str, version: int) -> dict:
        self._validate_path(kind, name)
        versions_dir = self.root / kind / VERSION_DIR
        vpath = versions_dir / f"{name}.v{version}.json"
        if not vpath.exists():
            raise FileNotFoundError(f"Version {version} not found")
        workflow = json.loads(vpath.read_text(encoding="utf-8"))
        validation = validate_workflow(workflow)
        if not validation["valid"]:
            raise ValueError(f"Archived version {version} is invalid: {validation['errors']}")
        meta_path = versions_dir / f"{name}.v{version}.meta.json"
        snapshot = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        # Historical archives may lack workflow metadata: preserve current
        # information instead of replacing it with archive bookkeeping.
        return self.save(kind, name, workflow, force=True, metadata=snapshot.get("workflow_metadata"))

    def copy(self, kind: str, name: str, destination: str) -> dict:
        data = self.load(kind, name)
        return self.save(kind, destination, data["workflow"], metadata=data["meta"])

    def get_form_schema(self, kind: str, name: str) -> dict:
        self._validate_path(kind, name)
        path = self.root / kind / name
        if not path.exists():
            raise FileNotFoundError("Workflow not found")
        workflow = json.loads(path.read_text(encoding="utf-8"))
        validation = validate_workflow(workflow)

        form_fields = []
        for node_id, node in workflow.items():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs", {})
            if isinstance(inputs, dict):
                for input_name, input_value in inputs.items():
                    if isinstance(input_value, (str, int, float, bool)):
                        field_type = type(input_value).__name__
                        form_fields.append({
                            "node_id": node_id,
                            "input_name": input_name,
                            "current_value": input_value,
                            "type": field_type,
                            "class_type": node.get("class_type"),
                        })

        return {
            "type": kind,
            "kind": kind,
            "name": name,
            "validation": validation,
            "form_fields": form_fields,
            "schema": {
                "placeholders": validation["schema"]["has_placeholders"],
                "node_types": validation["schema"]["node_types"],
                "node_count": validation["schema"]["node_count"],
                "editable_inputs": form_fields,
            },
        }

    def validate(self, workflow: Any) -> dict:
        """Validate an unsaved workflow payload without touching the registry."""
        if not isinstance(workflow, dict):
            return {
                "valid": False,
                "errors": ["Workflow must be a JSON object"],
                "warnings": [],
                "schema": {"node_count": 0, "node_types": [], "has_placeholders": [], "estimated_vram_mb": 0},
            }
        return validate_workflow(workflow)

    def _archive_version(self, kind: str, name: str, workflow: dict, deleted: bool = False) -> None:
        versions_dir = self.root / kind / VERSION_DIR
        versions_dir.mkdir(parents=True, exist_ok=True)

        existing_versions = list(versions_dir.glob(f"{name}.v*.json"))
        next_version = max((int(item.stem.rsplit(".v", 1)[-1]) for item in existing_versions
                            if item.stem.rsplit(".v", 1)[-1].isdigit()), default=0) + 1

        vpath = versions_dir / f"{name}.v{next_version}.json"
        vpath.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")

        meta = {
            "version": next_version,
            "archived_at": datetime.now(timezone.utc).isoformat(),
            "deleted": deleted,
            "workflow_metadata": self._load_meta(kind, name),
        }
        meta_path = versions_dir / f"{name}.v{next_version}.meta.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_meta(self, kind: str, name: str) -> dict:
        meta_path = self.root / kind / f"{name}.meta.json"
        if meta_path.exists():
            try:
                value = json.loads(meta_path.read_text(encoding="utf-8"))
                return value if isinstance(value, dict) else {}
            except Exception:
                pass
        return {}

    def _save_meta(self, kind: str, name: str, meta: dict) -> None:
        meta_path = self.root / kind / f"{name}.meta.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _validate_path(kind: str, name: str) -> None:
        if kind not in WORKFLOW_TYPES or not SAFE_NAME.fullmatch(name):
            raise ValueError("Invalid workflow type or name")
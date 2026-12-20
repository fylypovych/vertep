"""Runtime consumers must never inspect import directories (#637)."""
import ast
from pathlib import Path

import pytest

ROOTS = {"CHARACTERS_ROOT", "BRANDS_ROOT"}
IMPORT_HELPERS = {"read_import_profile", "missing_character_files", "save_character",
                  "persistent_characters_root", "persistent_brands_root", "persistent_roots"}
SEED = {"persistent_characters_root", "persistent_brands_root", "persistent_roots",
        "ensure_persistent_user_data", "ensure_persistent_user_data_legacy_migration",
        "migrate_staged_legacy_roots"}


def violations(path, code):
    tree = ast.parse(code)
    scopes = {}
    aliases = {}
    for parent in ast.walk(tree):
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.update((n, parent.name) for n in ast.walk(parent))
        if isinstance(parent, ast.ImportFrom):
            aliases.update((a.asname or a.name, a.name) for a in parent.names)
    for node in ast.walk(tree):
        scope = scopes.get(node)
        if path == "core/persistent_data.py" and scope in SEED:
            continue
        if path == "core/brand_store.py" and scope in {"_root", "migrate_to_module"}:
            continue
        if path == "core/configuration.py" and scope == "read_import_profile":
            continue
        if isinstance(node, ast.Constant) and node.value in ROOTS:
            yield node.lineno
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func).split(".")[-1]
            name = aliases.get(name, name)
            if name in IMPORT_HELPERS or (path == "core/brand_store.py" and name == "_root"):
                yield node.lineno
            if name == "Path" and node.args and isinstance(node.args[0], ast.Constant):
                if str(node.args[0].value).strip("/").split("/")[-1] in {"characters", "brands"}:
                    yield node.lineno


def test_runtime_profile_boundaries():
    files = [p for d in ("core", "worker") for p in Path(d).rglob("*.py")]
    files.append(Path("adapters/lora_training.py"))
    failures = [(p, line) for p in files for line in violations(p.as_posix(), p.read_text())]
    assert not failures


@pytest.mark.parametrize("snippet", [
    "os.environ['BRANDS_ROOT']", "getenv('CHARACTERS_ROOT')", "Path('characters')",
    "from core.configuration import read_import_profile as read\nread(root, cid)",
    "persistent_brands_root().glob('*')",
])
def test_guard_detects_bypasses(snippet):
    assert list(violations("worker/service.py", snippet))


@pytest.mark.strict_module_pages
def test_uninstalled_modules_do_not_expose_import_files(tmp_path, monkeypatch):
    from core import brand_store, configuration, character_references
    from core.module import gateway

    for key in ROOTS:
        monkeypatch.setenv(key, str(tmp_path))
    (tmp_path / "demo").mkdir()
    for name in ("character", "brand"):
        (tmp_path / "demo" / f"{name}.json").write_text('{"id":"demo","name":"stale"}')
    monkeypatch.setattr(gateway, "_modules_or_none", lambda: None)
    with pytest.raises(ValueError, match="unavailable"):
        configuration.load_character(tmp_path, "demo")
    with pytest.raises(ValueError, match="unavailable"):
        character_references.list_references("demo")
    with pytest.raises(brand_store.BrandStoreError, match="unavailable"):
        brand_store.get_brand("demo")
    with pytest.raises(brand_store.BrandStoreError, match="unavailable"):
        brand_store.list_channels()


@pytest.mark.strict_module_pages
@pytest.mark.parametrize("registered", [False, True])
def test_core_works_without_uninstalled_modules_but_not_past_an_offline_one(tmp_path, monkeypatch, registered):
    """A module never installed owns no data; an offline one may, so CORE must refuse, not guess."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.api import tasks
    from core.module import gateway
    from core.workflows import WorkflowRegistry

    monkeypatch.setattr(gateway, "call_module", lambda *args, **kwargs: None)
    monkeypatch.setattr(gateway, "module_registered", lambda module_id: registered)
    monkeypatch.setattr(tasks, "_valid_worker_request", lambda node, request: True)
    registry = WorkflowRegistry(tmp_path)
    registry.save("image", "probe.json", {"1": {"class_type": "KSampler", "inputs": {"seed": 1}}})
    app = FastAPI()
    app.include_router(tasks.router)
    readiness = TestClient(app).get("/api/tasks/publisher-readiness", headers={"x-vertep-node": "p"})
    if registered:
        assert readiness.status_code == 503
        with pytest.raises(ValueError, match="unavailable"):
            registry.delete("image", "probe.json")
    else:
        assert readiness.status_code == 200 and readiness.json()["targets"] == {"telegram": []}
        registry.delete("image", "probe.json")
    assert (tmp_path / "image" / "probe.json").exists() is registered

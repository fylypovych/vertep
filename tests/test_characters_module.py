"""i.0.0.4.99 (#499): Characters module — ownership, collaboration, activation."""

import base64
import json
import uuid
from http.client import HTTPConnection
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from fastapi.testclient import TestClient

from core.app import app
from core.module.lifecycle import ModuleLifecycle
from core.state import store
from core.workflow.runtime import WorkflowRuntime
from tests.module_postgres import module_postgres  # noqa: F401


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from core.app import app
    from core.state import store
    from core.workflow.runtime import WorkflowRuntime
    dag = tmp_path / "dag"
    dag.mkdir()
    (dag / "c.json").write_text(json.dumps({"name": "C", "version": "1.0.0", "tasks": [{"id": "a", "type": "text_generation"}]}))
    for name, value in {"VERTEP_MODULE_LIFECYCLE_ROOT": str(tmp_path / "lc"), "VERTEP_MODULE_PLACEMENT_FILE": str(tmp_path / "p.json"),
                        "WORKFLOW_STATE_ROOT": str(tmp_path / "s"), "VERTEP_MODULE_AUDIT_FILE": str(tmp_path / "a.jsonl"),
                        "VERTEP_CORE_URL": "http://localhost:8080", "VERTEP_MODULE_TOKEN": "test-token",
                        "CHARACTERS_ROOT": str(tmp_path / "characters")}.items():
        monkeypatch.setenv(name, value)
    runtime = WorkflowRuntime(dag)
    monkeypatch.setattr("core.workflow.runtime.workflow_runtime", lambda: runtime)
    # Enrolled nodes advertise their applied modules and hardware to the catalog.
    from tests.media_harness import heartbeat
    config = tmp_path / "node-config"
    config.mkdir()
    (config / "installation.json").write_text(json.dumps({"completed_at": "2026-01-01T00:00:00Z"}))
    monkeypatch.setenv("CONFIG_ROOT", str(config))
    client = TestClient(app)
    heartbeat(client, "text-node", vram_mb=0, cpu_cores=4, ram_mb=8192,
              capabilities=["text_generation"])
    heartbeat(client, "gpu-node", gpu_available=True, vram_mb=12288, cpu_cores=8, ram_mb=32768,
              capabilities=["image_generation"])
    client.runtime = runtime
    return client


@pytest.fixture
def characters_db(api, tmp_path, monkeypatch, module_postgres, character_database_pool):
    import pg8000.dbapi
    from modules.characters import characters_logic

    parsed = urlparse(module_postgres)
    connection = pg8000.dbapi.connect(
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        host=parsed.hostname,
        port=parsed.port,
        database=parsed.path.lstrip("/"),
    )
    connection.autocommit = True
    schema = f"characters_test_{uuid.uuid4().hex[:12]}"
    cursor = connection.cursor()
    cursor.execute(f'CREATE SCHEMA "{schema}"')
    cursor.execute(f'SET search_path TO "{schema}"')
    character_database_pool["connections"].append(connection)
    character_database_pool["max_size"] = 1
    characters_root = tmp_path / "characters-db"
    monkeypatch.setenv("CHARACTERS_ROOT", str(characters_root))
    module = characters_logic.CharactersModule()
    from tests.character_shared_store import bind_shared_store
    bind_shared_store(api, monkeypatch, tmp_path, module=module)
    try:
        yield module
    finally:
        cursor.execute(f'DROP SCHEMA "{schema}" CASCADE')
        connection.close()


def complete_profile(character_id, name="Test Character"):
    return {
        "id": character_id,
        "name": name,
        "language": "uk",
        "enabled": True,
        "system_prompt": "A complete profile",
        "voice": {"provider": "none"},
        "visual": {"style": "documentary"},
        "generation": {"steps": 20},
        "publishing": {"enabled": False},
    }


def test_characters_module_in_bundled(api):
    """Characters module should be available as bundled module."""
    catalog = api.get("/api/nodes/module-catalog").json()
    module_ids = {m["module_id"] for m in catalog["modules"]}
    assert "characters" in module_ids
    char_module = next(m for m in catalog["modules"] if m["module_id"] == "characters")
    assert char_module["kind"] == "application"
    assert char_module["label"] == "Персонажі"


def test_characters_module_install_and_lifecycle(api):
    """Test install, activate, deactivate of characters module."""
    # Install (bundled module)
    resp = api.post("/api/nodes/module-registry/lifecycle/install", json={"bundled": "characters"})
    # May be already installed in some test runs
    assert resp.status_code in {200, 409}
    if resp.status_code == 200:
        assert resp.json()["state"] == "INSTALLED"

    # Activate (requires placement and approval)
    resp = api.put("/api/nodes/module-registry/placement/characters", json={"node_ids": ["text-node"]})
    assert resp.status_code == 200

    resp = api.put("/api/nodes/module-registry/approval/characters", json={"permissions": ["characters.read", "characters.write", "characters.collaborate", "characters.files"]})
    assert resp.status_code == 200

    # Activation with the module's own schema, API/UI, archive and restore runs on a
    # disposable PostgreSQL in tests/test_characters_lifecycle_e2e.py.


def test_characters_module_catalog_entry(api):
    """Test characters module appears in catalog with correct metadata."""
    catalog = api.get("/api/nodes/module-catalog").json()
    char_module = next(m for m in catalog["modules"] if m["module_id"] == "characters")
    assert char_module["kind"] == "application"
    assert char_module["scaling"] == "single_owner"
    assert char_module["requires_gpu"] is False
    assert "characters.read" in char_module["permissions"]
    assert "characters.write" in char_module["permissions"]
    assert "characters.collaborate" in char_module["permissions"]


def test_characters_module_requires_text_node(api):
    """Characters module should be compatible with text-node (no GPU required)."""
    catalog = api.get("/api/nodes/module-catalog").json()
    char_module = next(m for m in catalog["modules"] if m["module_id"] == "characters")
    text_node = next(n for n in char_module["nodes"] if n["node_id"] == "text-node")
    assert text_node["compatible_reasons"] == []


def test_characters_module_incompatible_with_gpu_only(api):
    """Characters module should work on gpu-node too (no GPU required but compatible)."""
    catalog = api.get("/api/nodes/module-catalog").json()
    char_module = next(m for m in catalog["modules"] if m["module_id"] == "characters")
    gpu_node = next(n for n in char_module["nodes"] if n["node_id"] == "gpu-node")
    assert gpu_node["compatible_reasons"] == []


def test_characters_ac2_ownership(api, characters_db):
    """AC2: Each character has exactly one brand owner; non-owner cannot modify profile."""
    character = characters_db.create_character("brand-a", complete_profile("character-a"))
    assert character["owner_brand_id"] == "brand-a"
    assert character["active"] is False
    with pytest.raises(ValueError, match="Not owner"):
        characters_db.update_character("character-a", "brand-b", {"name": "Hijacked"})
    with pytest.raises(ValueError, match="Not owner"):
        characters_db.delete_character("character-a", "brand-b")
    assert characters_db.get_character("character-a", "brand-b") is None


def test_unqualified_moderator_catalog_includes_owned_inactive_and_shared_active(api, characters_db):
    for brand in ("brand-a", "brand-b", "brand-c"):
        characters_db.create_character(brand, complete_profile(brand + "-private"))
    characters_db.create_character("brand-c", complete_profile("shared"))
    characters_db.activate_character("shared", "brand-c")
    assert {row["id"] for row in characters_db.list_characters(allowed_brands=("brand-a", "brand-b"))} == {
        "brand-a-private", "brand-b-private", "shared",
    }
    assert characters_db.list_characters(allowed_brands=()) == []
    assert len(characters_db.list_characters()) == 4


def test_character_private_detail_scoped_and_invalid_retries_are_not_saved(characters_db):
    from modules.characters.characters_logic import InvalidCharacterProfile
    module = characters_db
    owned = module.create_character("brand-a", complete_profile("private-a"))
    module.create_character("brand-b", complete_profile("private-b"))
    assert module.get_character("private-a", allowed_brands=("brand-a",))["id"] == "private-a"
    assert module.get_character("private-b", allowed_brands=("brand-a",)) is None
    assert module.get_character("private-a", allowed_brands=("brand-b",)) is None
    assert module.get_character("private-b", allowed_brands=("brand-b",))["id"] == "private-b"
    assert module.get_character("private-b", "brand-b", allowed_brands=("brand-a",)) is None
    assert module.get_character("private-b", allowed_brands=()) is None
    module.activate_character("private-b", "brand-b")
    assert module.get_character("private-b", allowed_brands=("brand-a",))["active"]
    for invalid in (-5, True, 0.1, "2", None):
        with pytest.raises(InvalidCharacterProfile):
            module.update_character("private-a", "brand-a", {"name": "Bad", "generation": {"max_retries": invalid}})
        with pytest.raises(InvalidCharacterProfile):
            module.create_character("brand-a", {**complete_profile("bad-profile"), "generation": {"max_retries": invalid}})
        assert module.get_character("private-a", "brand-a") == owned
        assert module.get_character("bad-profile") is None
    root = module.characters_root / "private-a"
    assert json.loads((root / "generation.json").read_text()) == owned["generation"]
    assert module.update_character("private-a", "brand-a", {"generation": {"max_retries": 0}})["generation"] == {"max_retries": 0}
    history = module.character_versions("private-a")
    assert [(row["version"], row["action"]) for row in history] == [(2, "update"), (1, "create")]
    assert "generation" in history[0]["changed_fields"]
    assert not module.character_versions("bad-profile")

    # ID reuse does not expose unrelated old revisions, even after restart.
    from modules.characters.characters_logic import CharactersModule, execute
    execute("DELETE FROM characters WHERE id = %s", ("private-a",))
    module._audit("private-a", "delete", "brand-a")
    module.create_character("brand-b", complete_profile("private-a"))
    again = CharactersModule().character_versions("private-a")
    assert len(again) == 1 and again[0]["version"] == 1 and again[0]["actor_brand_id"] == "brand-b"


def test_characters_module_refuses_an_unsafe_character_id(api, characters_db):
    """The ID names the character's directory: the module applies CORE's rule, so no
    directory outside the character library is created."""
    from modules.characters.characters_logic import InvalidCharacterId
    for bad in ("bad id!", "../outside", "A", "Upper-Case", ""):
        with pytest.raises(InvalidCharacterId):
            characters_db.create_character("brand-a", {**complete_profile("x"), "id": bad} if bad else
                                           {**complete_profile("x"), "id": 7})
    assert not (characters_db.characters_root.parent / "outside").exists()
    assert characters_db.create_character("brand-a", complete_profile("ok-id_1"))["id"] == "ok-id_1"


def test_characters_ac3_active_availability(api, characters_db):
    """AC3: New characters are not open for collaboration by default; active characters available to all."""
    characters_db.create_character("brand-a", complete_profile("character-a"))
    assert characters_db.get_character("character-a", "brand-b") is None
    activated = characters_db.activate_character("character-a", "brand-a")
    assert activated["active"] is True
    assert characters_db.get_character("character-a", "brand-b")["is_owner"] is False
    assert [item["id"] for item in characters_db.list_characters("brand-b")] == ["character-a"]
    from modules.characters import characters_logic
    assert not characters_logic.query(
        "SELECT 1 FROM character_collaborations WHERE character_id = %s", ("character-a",)
    )


def test_characters_ac4_deactivation_preserves_references(api, characters_db):
    """AC4: Deactivation blocks new collaborations but keeps references/materials."""
    characters_db.create_character("brand-a", complete_profile("character-a"))
    characters_db.activate_character("character-a", "brand-a")
    uploaded = characters_db.upload_reference("character-a", "brand-a", b"\x89PNG\r\n\x1a\nreference")

    deactivated = characters_db.deactivate_character("character-a", "brand-a")
    assert deactivated["active"] is False
    assert characters_db.get_character("character-a", "brand-b") is None
    from modules.characters import characters_logic
    references = characters_logic.query(
        "SELECT filename FROM character_references WHERE character_id = %s", ("character-a",)
    )
    assert references[0][0] == uploaded["filename"]
    from core import shared_storage
    assert (shared_storage.SHARE_ROOT / "library/brand-a/character-a/references" / uploaded["filename"]).is_file()
    assert not (characters_db.characters_root / "character-a" / "references" / uploaded["filename"]).exists()
    assert characters_db.read_reference("character-a", uploaded["filename"]) == b"\x89PNG\r\n\x1a\nreference"
    assert characters_db.check_generation_allowed("character-a") == (False, ["Character is not active"])
    assert characters_db.check_generation_allowed("character-a", "brand-b") == (False, ["Character is not active"])
    assert characters_db.check_generation_allowed("character-a", "brand-a") == (True, [])  # the owner keeps using it


def test_characters_ac5_incomplete_profile_blocks_generation(api, characters_db):
    """AC5: Incomplete profile blocks new generation with explanation of missing fields."""
    characters_db.create_character("brand-a", {"id": "incomplete", "name": "Incomplete"})
    allowed, reasons = characters_db.check_generation_allowed("incomplete")
    assert allowed is False
    assert "system_prompt.txt" in reasons[0]
    assert "voice.json" in reasons[0]


def test_characters_ac5_invalid_profile_json_is_not_ready(api, characters_db):
    characters_db.create_character("brand-a", complete_profile("character-a"))
    voice_path = characters_db.characters_root / "character-a" / "voice.json"
    voice_path.write_text("[]", encoding="utf-8")
    allowed, reasons = characters_db.check_generation_allowed("character-a")
    assert allowed is False
    assert reasons == ["Incomplete profile: missing voice.json must contain an object"]
    with pytest.raises(ValueError, match="voice.json must contain an object"):
        characters_db.activate_character("character-a", "brand-a")


def test_characters_ac6_migration_requires_explicit_owner_and_preserves_data(tmp_path, monkeypatch):
    """AC6: Migration requires an owner and preserves the character ID, profile, and references."""
    monkeypatch.setenv("VERTEP_CORE_URL", "http://localhost")
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", "test-token")
    from modules.characters import characters_logic

    legacy_root = tmp_path / "legacy"
    character_dir = legacy_root / "character-a"
    references_dir = character_dir / "references"
    references_dir.mkdir(parents=True)
    (character_dir / "character.json").write_text(json.dumps({
        "id": "character-a", "name": "Test Character", "language": "uk", "enabled": True,
    }), encoding="utf-8")
    (character_dir / "system_prompt.txt").write_text("A test prompt", encoding="utf-8")
    for name in ("voice", "visual", "generation", "publishing"):
        (character_dir / f"{name}.json").write_text(json.dumps({"source": name}), encoding="utf-8")
    (references_dir / "reference.png").write_bytes(b"reference-bytes")

    statements = []
    monkeypatch.setattr(characters_logic, "query", lambda *args: [])
    monkeypatch.setattr(characters_logic, "execute", lambda sql, args=(): statements.append((sql, args)))
    module_root = tmp_path / "module-characters"
    module = type("TestModule", (), {"characters_root": module_root})()

    missing_owner = characters_logic.migrate_existing_characters(module, legacy_root)
    assert missing_owner["migrated"] == []
    assert missing_owner["skipped"] == [{"id": "character-a", "reason": "owner_required"}]
    assert statements == []

    result = characters_logic.migrate_existing_characters(module, legacy_root, " owner-brand ")
    assert result == {"migrated": ["character-a"], "skipped": [], "errors": []}
    character_insert = next(args for sql, args in statements if "INSERT INTO characters (" in sql)
    profile_insert = next(args for sql, args in statements if "INSERT INTO character_profiles" in sql)
    assert character_insert == ("character-a", "Test Character", "uk", True, None, "owner-brand")
    assert profile_insert[0:2] == ("character-a", "A test prompt")
    assert json.loads(profile_insert[2]) == {"source": "voice"}
    assert json.loads(profile_insert[3]) == {"source": "visual"}
    assert json.loads(profile_insert[4]) == {"source": "generation"}
    assert json.loads(profile_insert[5]) == {"source": "publishing"}
    assert all((module_root / "character-a" / name).is_file() for name in characters_logic.REQUIRED_PROFILE_FILES)
    assert characters_logic._character_profile_complete("character-a", module_root) == (True, [])
    assert (module_root / "character-a" / "references" / "reference.png").read_bytes() == b"reference-bytes"


def test_characters_ac7_module_contract(api):
    """AC7: Characters module follows module contract with proper lifecycle."""
    # Module should install, activate, deactivate via standard lifecycle
    # Should have proper manifest with permissions
    catalog = api.get("/api/nodes/module-catalog").json()
    char_module = next(m for m in catalog["modules"] if m["module_id"] == "characters")

    # Verify module has required permissions
    assert "characters.read" in char_module["permissions"]
    assert "characters.write" in char_module["permissions"]
    assert "characters.collaborate" in char_module["permissions"]

    # Verify module kind and placement
    assert char_module["kind"] == "application"
    assert char_module["scaling"] == "single_owner"
    assert char_module["requires_gpu"] is False


def test_characters_get_nested_routes_and_migration_endpoint(monkeypatch):
    monkeypatch.setenv("VERTEP_CORE_URL", "http://core.invalid")
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", "module-token")
    from modules.characters import characters_module
    from modules.characters import characters_logic

    class FakeCharactersModule:
        characters_root = Path("/module-characters")

        def get_character(self, character_id, brand_id):
            return {"id": character_id, "references": [{"filename": "ref.png"}]}

        def check_generation_allowed(self, character_id, brand_id=None):
            return brand_id == "brand-a", [] if brand_id == "brand-a" else ["Character is not active"]

        def upload_reference(self, character_id, brand_id, data, purpose="reference"):
            return {"filename": "uploaded.png", "size": len(data), "head": data[:4].hex()}

    monkeypatch.setattr(characters_module, "TOKEN", "module-token")
    monkeypatch.setattr(characters_module, "health_check", lambda: {"ready": True})
    monkeypatch.setattr(characters_module, "CharactersModule", FakeCharactersModule)
    monkeypatch.setattr(characters_logic, "migrate_existing_characters", lambda module, root, owner: {"owner": owner})
    server = ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_address[1])
        connection.request("GET", "/health")
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read()) == {"ready": True}
        headers = {"x-vertep-module-token": "module-token", "x-vertep-user": "brand-a"}

        def request_json(method, path, role, body=None):
            request_headers = {**headers, "x-vertep-role": role}
            if body is not None:
                request_headers["content-type"] = "application/json"
            connection.request(method, path, json.dumps(body).encode() if body is not None else None,
                               headers=request_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

        connection.request("GET", "/characters/character-a/references", headers=headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == 200, body
        assert body == [{"filename": "ref.png"}]
        connection.request("GET", "/characters/character-a/can-generate", headers=headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == 200, body
        assert body == {"allowed": False, "reasons": ["Character is not active"], "owner_brand_id": None}  # the user is not a brand
        connection.request("GET", "/characters/character-a/can-generate?brand_id=brand-a", headers=headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == 200, body
        assert body == {"allowed": True, "reasons": [], "owner_brand_id": None}
        assert request_json("POST", "/characters/character-a/activate?brand_id=brand-a", "moderator")[0] == 403
        assert request_json("POST", "/migrate", "moderator", {"default_owner_brand": "brand-a"})[0] == 403
        assert request_json("POST", "/migrate", "admin")[0] == 400
        assert request_json("POST", "/migrate", "admin", {"default_owner_brand": " brand-a "}) == (
            200, {"owner": "brand-a"}
        )
        # The panel uploads the image file itself; the JSON base64 envelope keeps working.
        png = b"\x89PNG\r\n\x1a\nrest"
        connection.request("POST", "/characters/character-a/references?brand_id=brand-a", png,
                           headers={**headers, "x-vertep-role": "admin", "content-type": "image/png"})
        response = connection.getresponse()
        assert (response.status, json.loads(response.read())) == (
            201, {"filename": "uploaded.png", "size": len(png), "head": "89504e47"})
        assert request_json("POST", "/characters/character-a/references?brand_id=brand-a", "admin",
                            {"data_base64": base64.b64encode(png).decode()})[0] == 201
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()



def test_core_job_creation_follows_owner_and_activation_and_spares_existing_jobs(api, characters_db, monkeypatch):
    """#499 AC2-AC4/AC7: with the Characters module READY, CORE asks it before a new
    job: the owner brand may always use its character, another brand only while it
    is active; deactivation blocks new jobs only, an already created job stays."""
    from core.module.gateway import issue_token
    from core.module.manifest import ModuleManifest
    from modules.characters import characters_module
    from core.module.lifecycle import bundled_manifest

    monkeypatch.setattr(characters_module, "TOKEN", issue_token("characters", "text-node"))
    monkeypatch.setattr(characters_module, "CharactersModule", lambda: characters_db)
    server = ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        registry = api.runtime.modules
        manifest = ModuleManifest.from_dict(bundled_manifest("characters"))
        registry.report_node("text-node", [{**manifest.to_dict(), "ready": True,
                                            "endpoint": f"http://127.0.0.1:{server.server_address[1]}"}])
        registry.set_placement("characters", ["text-node"])
        registry.approve_permissions("characters", list(manifest.permissions))
        assert registry.ready_instances("characters")
        monkeypatch.setenv("CHARACTERS_ROOT", str(characters_db.characters_root))
        characters_db.create_character("brand-a", complete_profile("character-a"))

        def create(brand):
            return api.post("/api/jobs", json={"topic": "Тест", "character_id": "character-a", "brand_id": brand})

        refused = create("brand-b")
        assert refused.status_code == 422 and "not active" in refused.json()["detail"], refused.text
        owner = create("brand-a")  # the owner does not need activation
        assert owner.status_code == 200, owner.text
        with monkeypatch.context() as core_storage:
            core_storage.setenv("CHARACTERS_ROOT", str(characters_db.characters_root / "core-only"))
            module_only_owner = create("brand-a")
            assert module_only_owner.status_code == 200, module_only_owner.text
        characters_db.activate_character("character-a", "brand-a")
        collaborating = create("brand-b")
        assert collaborating.status_code == 200, collaborating.text
        before = {job_id for job_id, job in store.jobs.items() if job.character_id == "character-a"}
        characters_db.deactivate_character("character-a", "brand-a")
        assert create("brand-b").status_code == 422
        after = {job_id for job_id, job in store.jobs.items() if job.character_id == "character-a"}
        assert before <= after  # existing jobs are neither removed nor re-checked
        # A READY module that does not answer fails closed instead of skipping the check.
        server.shutdown()
        server.server_close()
        assert create("brand-a").status_code == 503
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        thread.join(timeout=5)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_shared_file_migration_preserves_logical_reference_and_is_idempotent(characters_db):
    import hashlib
    from core import shared_storage
    from modules.characters import characters_logic as cl
    from modules.characters.storage_migration import migrate_character
    hero = "character-a"
    characters_db.create_character("brand-a", complete_profile(hero))
    data = b"\x89PNG\r\n\x1a\nlegacy"
    digest = hashlib.sha256(data).hexdigest()
    old = characters_db.characters_root / hero / "references" / "face.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(data)
    cl.execute("INSERT INTO character_references (character_id, filename, sha256, size) VALUES (%s,%s,%s,%s)",
               (hero, "face.png", digest, len(data)))
    assert migrate_character(characters_db.characters_root, hero) == {"references": 1, "knowledge": 0}
    assert (shared_storage.SHARE_ROOT / "library/brand-a" / hero / "references" / (digest[:16]+".png")).read_bytes() == data
    assert old.read_bytes() == data
    assert characters_db.read_reference(hero, "face.png") == data
    assert migrate_character(characters_db.characters_root, hero) == {"references": 0, "knowledge": 0}


def test_migration_mismatch_does_not_switch_metadata(characters_db):
    import hashlib
    from modules.characters import characters_logic as cl
    from modules.characters.storage_migration import migrate_character
    hero = "character-a"
    characters_db.create_character("brand-a", complete_profile(hero))
    old = characters_db.characters_root / hero / "references" / "face.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"corrupt")
    cl.execute("INSERT INTO character_references (character_id, filename, sha256, size) VALUES (%s,%s,%s,%s)",
               (hero, "face.png", hashlib.sha256(b"original").hexdigest(), len(b"original")))
    with pytest.raises(RuntimeError, match="size or type"):
        migrate_character(characters_db.characters_root, hero)
    assert cl.query("SELECT storage_filename FROM character_references WHERE character_id=%s", (hero,))[0][0] is None
    assert old.read_bytes() == b"corrupt"


def test_lifecycle_migration_works_with_read_only_role_default(characters_db):
    import hashlib
    from core import shared_storage
    from modules.characters import characters_logic as cl
    from modules.characters.storage_migration import migrate_all

    hero = "character-a"
    characters_db.create_character("brand-a", complete_profile(hero))
    data = b"\x89PNG\r\n\x1a\nlegacy"
    digest = hashlib.sha256(data).hexdigest()
    old = characters_db.characters_root / hero / "references" / "face.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(data)
    cl.execute("INSERT INTO character_references (character_id, filename, sha256, size) VALUES (%s,%s,%s,%s)",
               (hero, "face.png", digest, len(data)))
    cl.execute("SET default_transaction_read_only = on")
    try:
        # Lifecycle fences the role read-only. Only the migration's explicitly
        # verified metadata transaction may write before READY.
        assert migrate_all(characters_db.characters_root) == {"verified": True, "references": 1, "knowledge": 0}
        assert cl.query("SHOW default_transaction_read_only")[0][0] == "on"
        assert old.read_bytes() == data
        assert (shared_storage.SHARE_ROOT / "library/brand-a" / hero / "references" / (digest[:16]+".png")).read_bytes() == data
    finally:
        cl.execute("SET default_transaction_read_only = off")


def test_651_module_update_migrates_files_while_the_database_is_read_only(characters_db, monkeypatch):
    """An update keeps the module role read-only until the self-test passed (#513), and the
    file migration is part of that self-test: only its own transaction may write."""
    import hashlib
    from modules.characters import characters_logic, characters_module, file_storage

    data = b"\x89PNG\r\n\x1a\n" + b"face"
    digest = hashlib.sha256(data).hexdigest()
    characters_db.create_character("brand-a", complete_profile("character-a"))
    legacy = characters_db.characters_root / "character-a" / "references"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "face.png").write_bytes(data)
    characters_logic.execute("INSERT INTO character_references (character_id, filename, sha256, size) "
                             "VALUES (%s, %s, %s, %s)", ("character-a", "face.png", digest, len(data)))
    shared = {}
    monkeypatch.setattr(file_storage, "put", lambda *args: shared.__setitem__(args[:3], args[3]))
    monkeypatch.setattr(file_storage, "read", lambda *args: shared[args[:3]])
    monkeypatch.setattr(characters_module, "TOKEN", "core-token")
    server = ThreadingHTTPServer(("127.0.0.1", 0), characters_module.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    characters_logic.execute("SET default_transaction_read_only = on")
    try:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
        connection.request("POST", "/migration/shared-storage", headers={
            "x-vertep-module-token": "core-token", "x-vertep-caller": "core", "content-length": "0"})
        response = connection.getresponse()
        assert (response.status, json.loads(response.read())) == (
            200, {"verified": True, "references": 1, "knowledge": 0})
    finally:
        characters_logic.execute("SET default_transaction_read_only = off")
        server.shutdown()
        server.server_close()
    assert list(shared.values()) == [data]
    assert [row[0] for row in characters_logic.query("SELECT storage_filename FROM character_references")] == [f"{digest[:16]}.png"]
    assert (legacy / "face.png").read_bytes() == data


def test_a_character_gets_the_voice_of_its_gender_its_brand_hears_least(characters_db):
    from modules.characters import characters_logic
    from services import holos_voice, tts_service

    for engine, known in (("piper", tts_service.SPEAKER_VOICES), ("holos", holos_voice.VOICES)):
        for gender, voices in characters_logic.VOICES[engine].items():
            assert set(voices) == {key for key, voice in known.items() if voice.gender == gender}

    def create(number, gender, brand="brand-a", **voice):
        return characters_db.create_character(brand, {
            **complete_profile(f"hero-{number}"), "voice": {"provider": "piper", "gender": gender, **voice}})["voice"]

    men, women = (characters_logic.VOICES["piper"][gender] for gender in ("male", "female"))
    assert [create(number, "male")["voice"] for number in range(3)] == list(men)
    assert create(3, "female")["voice"] == women[0]
    assert create(4, "male")["voice"] == men[0]  # every male voice of the brand is taken
    assert create(5, "male", "brand-b")["voice"] == men[1]  # free in the brand and rarer elsewhere
    assert create(6, "male", voice="uk-mykyta")["voice"] == "uk-mykyta"
    assert "voice" not in create(7, "male", provider="none")
    assert "voice" not in create(8, "male", language="en")
    assert create(9, "female", provider="holos")["voice"] == characters_logic.VOICES["holos"]["female"][0]

    same = characters_db.update_character("hero-2", "brand-a", {"voice": {"provider": "piper", "gender": "male", "voice": ""}})
    assert same["voice"]["voice"] == men[2]  # saving again keeps the voice
    changed = characters_db.update_character("hero-2", "brand-a", {"voice": {"provider": "piper", "gender": "female"}})
    assert changed["voice"]["voice"] == women[1]

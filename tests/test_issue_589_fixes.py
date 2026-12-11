"""Regression tests for Issue #589 (i.0.0.5.89) remaining fixes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock


def test_installation_manifest_filters_administrator_from_file(monkeypatch, tmp_path: Path):
    """Manifest (#558): /api/system/installation-manifest filters administrator even when reading file."""
    from fastapi.testclient import TestClient
    import core.app as app_module
    import core.api.system as system_api

    manifest_file = tmp_path / "installation-manifest.json"
    manifest_file.write_text(
        json.dumps({"node_role": "core", "administrator": {"username": "admin", "password_hash": "secret"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(system_api, "config_root", lambda: tmp_path)
    client = TestClient(app_module.app)
    resp = client.get("/api/system/installation-manifest")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("node_role") == "core"
    assert "administrator" not in data


def test_characters_logic_reconnects_on_dropped_pg(monkeypatch, request):
    """D1: Characters module automatically reconnects to PostgreSQL after a dropped connection."""
    monkeypatch.setenv("VERTEP_CORE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("VERTEP_MODULE_TOKEN", "test-token")
    import modules.characters.characters_logic as cl

    character_database_pool = request.getfixturevalue("character_database_pool")
    broken_conn = MagicMock()
    broken_cursor = MagicMock()
    broken_cursor.execute.side_effect = cl.pg8000.dbapi.InterfaceError("connection closed")
    broken_conn.cursor.return_value = broken_cursor

    fresh_conn = MagicMock()
    fresh_cursor = MagicMock()
    fresh_cursor.description = [("id",)]
    fresh_cursor.fetchall.return_value = [("char-1",)]
    fresh_conn.cursor.return_value = fresh_cursor

    character_database_pool["connections"].append(broken_conn)
    monkeypatch.setattr(cl, "_calculate_backoff", lambda attempt: 0)
    monkeypatch.setattr(cl, "_core", lambda method, path: {
        "role": "u", "password": "p", "host": "h", "port": 5432, "database": "d",
    })
    monkeypatch.setattr(cl.pg8000.dbapi, "connect", lambda **kw: fresh_conn)

    rows = cl.query("SELECT id FROM characters")
    assert rows == [("char-1",)]
    broken_conn.close.assert_called_once()
    assert character_database_pool["connections"] == [fresh_conn]
    assert character_database_pool["in_use"] == 0


def test_removal_uses_installation_network_to_classify_module_resources(tmp_path: Path):
    """D7: Removal recognizes module resources only with installation ownership evidence."""
    import core.removal as removal

    mod_container = {
        "Id": "cid-mod-brands",
        "Name": "/vertep-mod-brands",
        "Image": "sha256:img1",
        "Config": {"Labels": {}},
        "NetworkSettings": {"Networks": {"vertep_net": {}}},
        "Mounts": [{"Type": "volume", "Name": "vertep-mod-brands-data"}],
    }
    assert not removal.owned_container(mod_container, tmp_path)
    mod_container["Config"]["Labels"] = {"vertep.module": "brands"}
    mod_container["NetworkSettings"]["Networks"] = {"vertep-mod-brands": {}}
    core = {"Id": "cid-core", "Config": {"Labels": {
        "com.docker.compose.project.working_dir": str(tmp_path),
        "com.docker.compose.project.config_files": str(tmp_path / "docker-compose.yml"),
    }}}
    host = MagicMock()
    network = {"Labels": {"vertep.module": "brands"}, "Containers": {"cid-mod-brands": {}}}
    host.docker.return_value = json.dumps([network])
    assert removal.owned_containers(host, [core, mod_container], tmp_path) == [core]
    network["Containers"]["cid-core"] = {}
    host.docker.return_value = json.dumps([network])
    assert removal.owned_containers(host, [core, mod_container], tmp_path) == [core, mod_container]

    mod_vol = {"Name": "vertep-mod-brands-data", "Labels": {}}
    assert not removal.volume_exclusive(mod_vol, set(), [])
    assert removal.volume_exclusive(mod_vol, set(), [], {"vertep-mod-brands-data"})

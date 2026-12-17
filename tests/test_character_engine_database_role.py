"""Engine accepts only the CORE-issued login bound to its own schema/database."""
import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from modules.character_engine import module_app


def _role(database):
    return "mod_character_engine_" + hashlib.sha256(database.encode()).hexdigest()[:8]


@pytest.mark.parametrize(
    ("changed", "allowed"),
    [
        ({}, True),
        ({"role": "mod_character_engine"}, False),
        ({"role": "postgres"}, False),
        ({"role": "mod_character_engine_deadbeef"}, False),
        ({"role": _role("other-database")}, False),
        ({"role": _role("fixture-db") + "_extra"}, False),
        ({"role": "mod_characters_" + _role("fixture-db").rsplit("_", 1)[1]}, False),
        ({"schema": "mod_characters"}, False),
        ({"database": "other-database"}, False),
    ],
)
def test_module_database_role_is_bound_to_engine_and_database(monkeypatch, changed, allowed):
    credentials = {
        "role": _role("fixture-db"), "schema": "mod_character_engine", "database": "fixture-db",
        "host": "fixture-postgres", "port": 5432, "password": "fixture-only",
    } | changed
    opener = Mock()
    opener.open.return_value = io.BytesIO(json.dumps(credentials).encode())
    monkeypatch.setattr(module_app.urllib.request, "build_opener", lambda *_: opener)
    connect = Mock()
    monkeypatch.setattr("pg8000.dbapi.connect", connect)
    if allowed:
        assert module_app._db_connection("http://fixture-core", b"fixture-token") == connect.return_value
        connect.assert_called_once_with(user=credentials["role"], password="fixture-only", host="fixture-postgres",
                                        port=5432, database="fixture-db", timeout=3)
    else:
        with pytest.raises(ValueError, match="invalid module database credential response"):
            module_app._db_connection("http://fixture-core", b"fixture-token")
        connect.assert_not_called()
    request = opener.open.call_args.args[0]
    assert request.full_url == "http://fixture-core/api/modules/self/database"
    assert request.get_header("X-vertep-module-token") == "fixture-token"

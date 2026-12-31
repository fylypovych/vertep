"""Characters Application Module logic (#499).

Business logic for the Characters module: ownership, collaboration, activation,
profile completeness, and reference images. Runs inside the module's container.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pg8000.dbapi

from . import file_storage

CORE = os.environ["VERTEP_CORE_URL"].rstrip("/")
TOKEN = os.environ["VERTEP_MODULE_TOKEN"]
UI_DIR = Path(__file__).with_name("ui")
#: The ID names the character's directory: the same rule as CORE (core/configuration.SAFE_ID).
CHARACTER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_DB_AVAILABLE = threading.Condition()
_SCHEMA_LOCK = threading.Lock()


class InvalidCharacterId(ValueError):
    """A request error (422), not a conflict with an existing character (409)."""


class InvalidCharacterProfile(ValueError):
    """Invalid generation configuration; must fail before any write."""


# Voices of services/tts_service.py by engine and gender, the most distinct first.
VOICES = {
    "holos": {
        "male": tuple(f"holos-{n}" for n in (24, 69, 16, 0, 1, 84, 11, 21, 56, 35, 34, 53, 36, 29, 18, 42)),
        "female": tuple(f"holos-{n}" for n in (30, 37, 59, 43, 78, 12, 3, 67, 26, 17)),
    },
    "piper": {
        "male": ("uk-mykyta-low", "uk-mykyta", "uk-mykyta-high"),
        "female": ("uk-tetiana", "uk-lada", "uk-tetiana-low", "uk-lada-low"),
    },
}


def _with_voice(data: dict, character_id: str, brand_id: str, current: dict | None = None) -> dict:
    """Give a narrated Ukrainian character without a voice the one its brand hears least."""
    voice = data.get("voice")
    if not isinstance(voice, dict) or voice.get("voice"):
        return data
    options = VOICES.get(voice.get("provider"), {}).get(voice.get("gender"), ())
    if not options or str(voice.get("language") or data.get("language") or "uk")[:2].lower() != "uk":
        return data
    chosen = ((current or {}).get("voice") or {}).get("voice")
    if chosen not in options:
        used = query("""SELECT p.voice->>'voice', c.owner_brand_id = %s FROM character_profiles p
                        JOIN characters c ON c.id = p.character_id WHERE c.id <> %s""", (brand_id, character_id))
        chosen = min(options, key=lambda item: (sum(1 for name, own in used if own and name == item),
                                                sum(1 for name, _own in used if name == item)))
    return {**data, "voice": {**voice, "voice": chosen}}


def _validate_profile(data: dict) -> None:
    if "generation" not in data:
        return
    generation = data["generation"]
    if not isinstance(generation, dict):
        raise InvalidCharacterProfile("generation must be an object")
    import re
    for kind in ("image", "video"):
        value = generation.get(f"{kind}_workflow")
        if value not in (None, "") and (not isinstance(value, str) or not re.fullmatch(
                rf"workflows/{kind}/[A-Za-z0-9][A-Za-z0-9_.-]{{0,79}}\.json", value)):
            raise InvalidCharacterProfile(f"generation.{kind}_workflow must reference a {kind} workflow")
    if "max_retries" in generation:
        retries = generation["max_retries"]
        if type(retries) is not int or retries < 0:
            raise InvalidCharacterProfile("generation.max_retries must be a non-negative integer")


# D1: Connection pool with exponential backoff for PostgreSQL reconnection
_DB_POOL: dict[str, Any] = {
    "connections": [],
    "max_size": max(1, int(os.getenv("DB_POOL_MAX_SIZE", "5"))),
    "credentials": None,
    "in_use": 0,
}

REQUIRED_PROFILE_FILES = (
    "character.json",
    "system_prompt.txt",
    "voice.json",
    "visual.json",
    "generation.json",
    "publishing.json",
)


def _core(method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        CORE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"x-vertep-module-token": TOKEN, "content-type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60 if body and "data_base64" in body else 10) as response:
        return json.loads(response.read())


def _calculate_backoff(failure_count: int) -> float:
    """Calculate exponential backoff with jitter."""
    base_delay = 1.0  # seconds
    max_delay = 60.0  # seconds
    delay = min(base_delay * (2 ** (failure_count - 1)), max_delay)
    # Add jitter (±25%)
    return delay * (0.75 + random.random() * 0.5)


def _get_credentials() -> dict | None:
    """Fetch database credentials from CORE."""
    try:
        return _core("GET", "/api/modules/self/database")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _create_connection(credentials: dict) -> pg8000.dbapi.Connection:
    """Create a new database connection."""
    connection = pg8000.dbapi.connect(
        user=credentials["role"],
        password=credentials["password"],
        host=credentials["host"],
        port=credentials["port"],
        database=credentials["database"],
    )
    connection.autocommit = True
    return connection


class DatabaseUnavailable(RuntimeError):
    """CORE has not provisioned the module database or it cannot be reached."""


def _release_connection(connection: pg8000.dbapi.Connection, *, reusable: bool) -> None:
    try:
        if not reusable:
            try:
                connection.close()
            except (pg8000.dbapi.Error, OSError):
                pass
    finally:
        with _DB_AVAILABLE:
            _DB_POOL["in_use"] -= 1
            if reusable:
                _DB_POOL["connections"].append(connection)
            else:
                _DB_POOL["credentials"] = None
            _DB_AVAILABLE.notify()


def _checkout_connection() -> pg8000.dbapi.Connection:
    attempts = max(1, int(os.getenv("DB_MAX_RETRIES", "3")))
    for attempt in range(1, attempts + 1):
        try:
            fresh_only = False
            while True:
                with _DB_AVAILABLE:
                    _DB_AVAILABLE.wait_for(
                        lambda: _DB_POOL["in_use"] < _DB_POOL["max_size"]
                    )
                    reused = not fresh_only and bool(_DB_POOL["connections"])
                    if reused:
                        connection = _DB_POOL["connections"].pop()
                    else:
                        credentials = _DB_POOL["credentials"] or _get_credentials()
                        if not credentials:
                            raise DatabaseUnavailable("module database is not provisioned")
                        try:
                            connection = _create_connection(credentials)
                        except (pg8000.dbapi.Error, OSError):
                            _DB_POOL["credentials"] = None
                            raise
                        _DB_POOL["credentials"] = credentials
                    _DB_POOL["in_use"] += 1
                if reused:
                    try:
                        cursor = connection.cursor()
                        try:
                            # Rotate login-time read-only defaults; never change the
                            # session default (which would bypass an active fence).
                            cursor.execute("SELECT setting, source, rolconfig FROM pg_settings CROSS JOIN pg_roles "
                                           "WHERE name = 'default_transaction_read_only' AND rolname = current_user")
                            setting, source, role_config = cursor.fetchone()
                        finally:
                            cursor.close()
                    except (pg8000.dbapi.Error, OSError):
                        _release_connection(connection, reusable=False)
                        fresh_only = True
                        continue
                    if setting == "on" and source == "user" and "default_transaction_read_only=on" not in (role_config or ()):
                        _release_connection(connection, reusable=False)
                        fresh_only = True
                        continue
                return connection
        except (pg8000.dbapi.Error, OSError) as error:
            if attempt == attempts:
                raise DatabaseUnavailable("module database connection failed") from error
        time.sleep(_calculate_backoff(attempt))


@contextmanager
def _connection_from_pool():
    """Lease a connection for exactly one use and release the pool lock during SQL."""
    connection = _checkout_connection()
    reusable = True
    try:
        yield connection
    except (pg8000.dbapi.Error, OSError) as error:
        # pg8000 carries PostgreSQL error fields in args[0]. A rejected write
        # must not be retried, but the next lease must not inherit that session.
        detail = error.args[0] if error.args else None
        if (isinstance(error, (pg8000.dbapi.InterfaceError, OSError))
                or isinstance(detail, dict) and detail.get("C") == "25006"):
            reusable = False
        raise
    finally:
        _release_connection(connection, reusable=reusable)


def _run_sql(sql: str, args: tuple = (), *, fetch: bool = False) -> list:
    attempts = max(1, int(os.getenv("DB_MAX_RETRIES", "3"))) if fetch else 1
    for attempt in range(1, attempts + 1):
        try:
            with _connection_from_pool() as connection:
                cursor = connection.cursor()
                try:
                    cursor.execute(sql, args)
                    return cursor.fetchall() if fetch and cursor.description else []
                finally:
                    cursor.close()
        except (pg8000.dbapi.InterfaceError, OSError):
            if attempt == attempts:
                raise
            time.sleep(_calculate_backoff(attempt))


def query(sql: str, args: tuple = ()) -> list:
    return _run_sql(sql, args, fetch=True)


def execute(sql: str, args: tuple = ()) -> None:
    _run_sql(sql, args, fetch=False)


def _verify_token(request_headers: dict) -> bool:
    return hmac.compare_digest(request_headers.get("x-vertep-module-token", ""), TOKEN)


def _character_profile_complete(character_id: str, characters_root: Path) -> tuple[bool, list[str]]:
    """Check if character has all required profile files."""
    directory = characters_root / character_id
    missing = [name for name in REQUIRED_PROFILE_FILES if not (directory / name).is_file()]
    if not missing:
        try:
            _load_character_profile(character_id, characters_root)
        except (OSError, ValueError) as error:
            return False, [str(error)]
    return len(missing) == 0, missing


def _load_character_profile(character_id: str, characters_root: Path) -> dict | None:
    """Load character profile from files."""
    directory = characters_root / character_id
    if not (directory / "character.json").is_file():
        return None
    import json as json_lib
    base = json_lib.loads((directory / "character.json").read_text(encoding="utf-8"))
    if not isinstance(base, dict):
        raise ValueError("character.json must contain an object")
    for name in ("system_prompt", "voice", "visual", "generation", "publishing"):
        path = directory / f"{name}.txt" if name == "system_prompt" else directory / f"{name}.json"
        if path.is_file():
            if name == "system_prompt":
                base[name] = path.read_text(encoding="utf-8")
            else:
                base[name] = json_lib.loads(path.read_text(encoding="utf-8"))
                if not isinstance(base[name], dict):
                    raise ValueError(f"{path.name} must contain an object")
        else:
            base[name] = {} if name != "system_prompt" else ""
    return base


def _animated(data: bytes) -> bool:
    """Whether a PNG or WebP declares animation; colour profiles and metadata may precede it."""
    if data[:4] == b"RIFF":
        return data[12:16] == b"VP8X" and len(data) > 20 and bool(data[20] & 0x02)
    position = 8
    while position + 8 <= len(data):
        kind = data[position + 4:position + 8]
        if kind in (b"acTL", b"IDAT"):
            return kind == b"acTL"
        position += 12 + int.from_bytes(data[position:position + 4], "big")
    return False


_SPRITES = {"sprite_static": "static", "sprite_dynamic": "dynamic"}


def _character_images(character_id: str) -> dict:
    """References feed generation; the Virtual Studio sprites are listed apart from them."""
    rows = query("SELECT filename, sha256, size, purpose FROM character_references WHERE character_id = %s "
                 "ORDER BY uploaded_at, filename", (character_id,))
    return {"references": [{"filename": r[0], "sha256": r[1], "size": r[2]} for r in rows if r[3] == "reference"],
            "sprites": {_SPRITES[r[3]]: r[0] for r in rows if r[3] in _SPRITES}}


class CharactersModule:
    """Characters Application Module business logic."""

    def __init__(self):
        self.characters_root = Path(os.getenv("CHARACTERS_ROOT", "/data/characters"))
        self.characters_root.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Initialize database tables through the connection pool."""
        try:
            with _SCHEMA_LOCK, _connection_from_pool() as connection:
                cursor = connection.cursor()
                # CORE holds the role read-only during a module update and applies the schema itself (#513).
                cursor.execute("SHOW transaction_read_only")
                if cursor.fetchone()[0] == "on":
                    return
                # Characters table with ownership
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS characters (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        language TEXT NOT NULL DEFAULT 'uk',
                        enabled BOOLEAN NOT NULL DEFAULT TRUE,
                        workflow TEXT,
                        owner_brand_id TEXT NOT NULL,
                        active BOOLEAN NOT NULL DEFAULT FALSE,
                        created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    )
                """)
                # Character profile files stored as JSONB
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS character_profiles (
                        character_id TEXT PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
                        system_prompt TEXT,
                        voice JSONB,
                        visual JSONB,
                        generation JSONB,
                        publishing JSONB,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    )
                """)
                # References (images)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS character_references (
                        character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
                        filename TEXT NOT NULL,
                        sha256 TEXT NOT NULL,
                        size INTEGER NOT NULL,
                        uploaded_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                        PRIMARY KEY (character_id, filename)
                    )
                """)
                # Collaborations: which brands can use which characters
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS character_collaborations (
                        character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
                        brand_id TEXT NOT NULL,
                        granted_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                        granted_by TEXT NOT NULL,
                        PRIMARY KEY (character_id, brand_id)
                    )
                """)
                # Audit log
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS character_audit (
                        id BIGSERIAL PRIMARY KEY,
                        character_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        actor_brand_id TEXT,
                        details JSONB,
                        at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    )
                """)
                # Knowledge & Memory tables (#506 m002_knowledge_memory), epistemic state (#575 m003_epistemic_state)
                for name in ("m002_knowledge_memory.sql", "m003_epistemic_state.sql", "m005_shared_files.sql",
                             "m006_studio_sprites.sql"):
                    migration_path = Path(__file__).resolve().parent / "migrations" / name
                    if not migration_path.is_file():
                        continue
                    sql_text = migration_path.read_text(encoding="utf-8")
                    for stmt in sql_text.split(";"):
                        cleaned = "\n".join(
                            line for line in stmt.splitlines()
                            if line.strip() and not line.strip().startswith("--")
                        ).strip()
                        if cleaned:
                            cursor.execute(cleaned)
        except DatabaseUnavailable:
            # CORE has not provisioned the module database yet; the first
            # request retries initialization through the pool.
            return

    def _audit(self, character_id: str, action: str, actor_brand_id: str | None, details: dict | None = None) -> None:
        execute(
            "INSERT INTO character_audit (character_id, action, actor_brand_id, details) VALUES (%s, %s, %s, %s)",
            (character_id, action, actor_brand_id, json.dumps(details) if details else None),
        )

    def list_characters(self, brand_id: str | None = None, include_inactive: bool = False, *,
                        allowed_brands: tuple[str, ...] | None = None) -> list[dict]:
        """List characters visible to the brand.

        Per AC3: Active characters are available to all brands without allowlist.
        Owner sees their characters + all active characters from other owners.
        """
        if allowed_brands is not None and not allowed_brands:
            return []
        if brand_id:
            # Owner's characters + all active characters (AC3: no allowlist)
            rows = query("""
                SELECT c.id, c.name, c.language, c.enabled, c.workflow, c.owner_brand_id, c.active, c.created_at, c.updated_at
                FROM characters c
                WHERE c.owner_brand_id = %s OR c.active = TRUE
                ORDER BY c.owner_brand_id = %s DESC, c.created_at DESC
            """, (brand_id, brand_id))
        elif allowed_brands is not None:
            rows = query("""
                SELECT id, name, language, enabled, workflow, owner_brand_id, active, created_at, updated_at
                FROM characters
                WHERE owner_brand_id = ANY(%s) OR active = TRUE
                ORDER BY created_at DESC
            """, (list(allowed_brands),))
        else:
            rows = query("SELECT id, name, language, enabled, workflow, owner_brand_id, active, created_at, updated_at FROM characters ORDER BY created_at DESC")
        result = []
        for row in rows:
            char_id = row[0]
            profile = query("SELECT system_prompt, voice, visual, generation, publishing FROM character_profiles WHERE character_id = %s", (char_id,))
            images = _character_images(char_id)
            p = profile[0] if profile else (None, {}, {}, {}, {})
            result.append({
                "id": char_id,
                "name": row[1],
                "language": row[2],
                "enabled": row[3],
                "workflow": row[4],
                "owner_brand_id": row[5],
                "active": row[6],
                "created_at": row[7].isoformat() if row[7] else None,
                "updated_at": row[8].isoformat() if row[8] else None,
                "system_prompt": p[0] or "",
                "voice": p[1] or {},
                "visual": p[2] or {},
                "generation": p[3] or {},
                "publishing": p[4] or {},
                **images,
                "is_owner": brand_id is not None and row[5] == brand_id,
            })
        return result

    def get_character(self, character_id: str, brand_id: str | None = None, *,
                      allowed_brands: tuple[str, ...] | None = None) -> dict | None:
        """Get single character with full profile.

        Per AC3: Active characters are visible to all brands.
        Inactive characters are visible only to owner.
        """
        if allowed_brands is not None and (not allowed_brands or brand_id and brand_id not in allowed_brands):
            return None
        sql = """SELECT id, name, language, enabled, workflow, owner_brand_id, active, created_at, updated_at
                 FROM characters WHERE id = %s"""
        args: tuple = (character_id,)
        if allowed_brands is not None:
            sql += " AND (owner_brand_id = ANY(%s) OR active = TRUE)"
            args += (list(allowed_brands),)
        row = query(sql, args)
        if not row:
            return None
        row = row[0]
        # Check access: owner or active character (AC3)
        if brand_id and row[5] != brand_id and not row[6]:
            return None
        profile = query("SELECT system_prompt, voice, visual, generation, publishing FROM character_profiles WHERE character_id = %s", (character_id,))
        images = _character_images(character_id)
        p = profile[0] if profile else (None, {}, {}, {}, {})
        return {
            "id": row[0],
            "name": row[1],
            "language": row[2],
            "enabled": row[3],
            "workflow": row[4],
            "owner_brand_id": row[5],
            "active": row[6],
            "created_at": row[7].isoformat() if row[7] else None,
            "updated_at": row[8].isoformat() if row[8] else None,
            "system_prompt": p[0] or "",
            "voice": p[1] or {},
            "visual": p[2] or {},
            "generation": p[3] or {},
            "publishing": p[4] or {},
            **images,
            "is_owner": brand_id is not None and row[5] == brand_id,
        }

    def character_versions(self, character_id: str) -> list[dict]:
        """Recorded profile revisions, including legacy audit entries.

        Keep history across process restarts, but never mix previous owners'
        revisions when a deleted character ID has been reused. Legacy create
        entries only contain the name; expose recorded change fields, not a
        guessed full historical profile. Exclude private knowledge audit data.
        """
        rows = query("""
            SELECT id, action, actor_brand_id, at, details
            FROM character_audit
            WHERE character_id = %s AND action IN ('create', 'migrate', 'update', 'activate', 'deactivate',
                                                    'reference_upload', 'reference_delete')
              AND id > COALESCE((SELECT MAX(id) FROM character_audit
                                WHERE character_id = %s AND action = 'delete'), 0)
            ORDER BY id
        """, (character_id, character_id))
        return [
            {"version": version, "revision_id": row[0], "action": row[1], "actor_brand_id": row[2],
             "at": row[3].isoformat() if row[3] else None,
             "changed_fields": sorted((row[4] or {}).keys()) if isinstance(row[4], dict) else []}
            for version, row in reversed(list(enumerate(rows, 1)))
        ]

    def character_usage(self, character_id: str) -> dict:
        """Query only aggregate dependencies through CORE's token-authenticated broker."""
        result = _core("GET", f"/api/modules/self/characters/{character_id}/usage")
        for key in ("total_jobs", "total_brands"):
            if type(result.get(key)) is not int or result[key] < 0:
                raise RuntimeError("Character usage response is invalid")
        return {"character_id": character_id, "total_jobs": result["total_jobs"],
                "total_brands": result["total_brands"]}

    def create_character(self, brand_id: str, data: dict) -> dict:
        """Create a new character owned by brand_id."""
        _validate_profile(data)
        character_id = data.get("id") or f"character_{hashlib.sha256(str(time.time()).encode()).hexdigest()[:12]}"
        if not isinstance(character_id, str) or not CHARACTER_ID.fullmatch(character_id):
            raise InvalidCharacterId("Invalid character ID")
        # Check if exists
        if query("SELECT 1 FROM characters WHERE id = %s", (character_id,)):
            raise ValueError("Character already exists")
        data = _with_voice(data, character_id, brand_id)
        execute("""
            INSERT INTO characters (id, name, language, enabled, workflow, owner_brand_id, active)
            VALUES (%s, %s, %s, %s, %s, %s, FALSE)
        """, (character_id, data["name"], data.get("language", "uk"), data.get("enabled", True),
              data.get("workflow"), brand_id))
        # Save profile
        execute("""
            INSERT INTO character_profiles (character_id, system_prompt, voice, visual, generation, publishing)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (character_id, data.get("system_prompt", ""), json.dumps(data.get("voice", {})),
              json.dumps(data.get("visual", {})), json.dumps(data.get("generation", {})),
              json.dumps(data.get("publishing", {}))))
        self._write_character_files(character_id, data, creating=True)
        self._audit(character_id, "create", brand_id, data)
        return self.get_character(character_id, brand_id) or {"id": character_id}

    def _write_character_files(self, character_id: str, data: dict, *, creating: bool = False) -> None:
        directory = self.characters_root / character_id
        directory.mkdir(parents=True, exist_ok=True)
        current = {}
        character_path = directory / "character.json"
        if not creating and character_path.is_file():
            current = json.loads(character_path.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                raise ValueError("character.json must contain an object")
        character = {
            "id": character_id,
            "name": data.get("name", current.get("name", "")),
            "language": data.get("language", current.get("language", "uk")),
            "enabled": data.get("enabled", current.get("enabled", True)),
            "workflow": data.get("workflow", current.get("workflow")),
        }
        character_path.write_text(json.dumps(character, ensure_ascii=False, indent=2), encoding="utf-8")
        for name in ("system_prompt", "voice", "visual", "generation", "publishing"):
            if name not in data:
                continue
            value = data[name]
            path = directory / ("system_prompt.txt" if name == "system_prompt" else f"{name}.json")
            if name == "system_prompt":
                path.write_text(str(value), encoding="utf-8")
            else:
                path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    def update_character(self, character_id: str, brand_id: str, data: dict) -> dict:
        """Update character (owner only)."""
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        _validate_profile(data)
        data = _with_voice(data, character_id, brand_id, char)
        execute("""
            UPDATE characters SET name = %s, language = %s, enabled = %s, workflow = %s, updated_at = NOW()
            WHERE id = %s
        """, (data.get("name", char["name"]), data.get("language", char["language"]),
              data.get("enabled", char["enabled"]), data.get("workflow", char.get("workflow")), character_id))
        execute("""
            UPDATE character_profiles SET system_prompt = %s, voice = %s, visual = %s, generation = %s, publishing = %s, updated_at = NOW()
            WHERE character_id = %s
        """, (data.get("system_prompt", char["system_prompt"]), json.dumps(data.get("voice", char["voice"])),
              json.dumps(data.get("visual", char["visual"])), json.dumps(data.get("generation", char["generation"])),
              json.dumps(data.get("publishing", char["publishing"])), character_id))
        self._write_character_files(character_id, data)
        self._audit(character_id, "update", brand_id, data)
        return self.get_character(character_id, brand_id) or {}

    @file_storage.serialized
    def delete_character(self, character_id: str, brand_id: str) -> None:
        """Delete character (owner only, no dependencies)."""
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        # Check for active jobs using this character
        usage = self.character_usage(character_id)
        if usage["total_jobs"] or usage["total_brands"]:
            raise ValueError(f"Character is referenced by other resources "
                             f"(jobs: {usage['total_jobs']}, brands: {usage['total_brands']})")
        # Validate all knowledge paths before removing any file. A shared file
        # must not be deleted as a side effect of deleting either character.
        knowledge = query("SELECT file_path FROM character_knowledge_sources "
                          "WHERE character_id = %s AND shared_file AND file_path IS NOT NULL", (character_id,))
        for (path,) in knowledge:
            if (not path.startswith(f"knowledge/{character_id}/")
                    or query("SELECT 1 FROM character_knowledge_sources WHERE file_path = %s "
                             "AND character_id <> %s LIMIT 1", (path, character_id))):
                raise ValueError("Knowledge file is linked to another character")
        # CORE resolves the folder through the character, so its shared files go before the row.
        # Old volume files stay: they are the rollback copy.
        stored = query("SELECT DISTINCT 'references', storage_filename FROM character_references "
                       "WHERE character_id = %s AND storage_filename IS NOT NULL "
                       "UNION SELECT 'knowledge', split_part(file_path, '/', 3) FROM character_knowledge_sources "
                       "WHERE character_id = %s AND shared_file AND file_path IS NOT NULL", (character_id, character_id))
        for kind, filename in stored:
            file_storage.delete(character_id, kind, filename)
        execute("DELETE FROM characters WHERE id = %s", (character_id,))
        self._audit(character_id, "delete", brand_id, {})

    def activate_character(self, character_id: str, brand_id: str) -> dict:
        """Activate character for collaboration (owner/admin only)."""
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        # Check profile completeness
        complete, missing = _character_profile_complete(character_id, self.characters_root)
        if not complete:
            raise ValueError(f"Character profile incomplete: missing {', '.join(missing)}")
        execute("UPDATE characters SET active = TRUE, updated_at = NOW() WHERE id = %s", (character_id,))
        self._audit(character_id, "activate", brand_id, {})
        return self.get_character(character_id, brand_id) or {}

    def deactivate_character(self, character_id: str, brand_id: str) -> dict:
        """Deactivate character (blocks new collaborations, keeps references/materials).

        Per AC4: Deactivation blocks new collaborations but preserves references/materials.
        Already running generation completes, already created pending approval material can be approved/published.
        Does not automatically revoke approvals.
        """
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        execute("UPDATE characters SET active = FALSE, updated_at = NOW() WHERE id = %s", (character_id,))
        self._audit(character_id, "deactivate", brand_id, {})
        return self.get_character(character_id, brand_id) or {}

    @file_storage.serialized
    def upload_reference(self, character_id: str, brand_id: str, data: bytes, purpose: str = "reference") -> dict:
        """Upload a reference image or replace a Virtual Studio sprite (owner only)."""
        if purpose not in ("reference", *_SPRITES):
            raise ValueError("Unknown image purpose")
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        # Validate image
        if len(data) > 10 * 1024 * 1024:
            raise ValueError("Image exceeds 10 MB")
        suffix = None
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            suffix = ".png"
        elif data.startswith(b"\xff\xd8\xff"):
            suffix = ".jpg"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            suffix = ".webp"
        elif purpose == "sprite_dynamic" and data[:6] in (b"GIF87a", b"GIF89a"):
            suffix = ".gif"
        else:
            raise ValueError("Only PNG, JPEG, WebP supported")
        if purpose == "sprite_dynamic" and suffix != ".gif" and not (suffix in (".png", ".webp") and _animated(data)):
            raise ValueError("Dynamic sprite must be an animated GIF, WebP or PNG")
        digest = hashlib.sha256(data).hexdigest()
        canonical = f"{digest[:16]}{suffix}"
        refs = query("SELECT filename, sha256, size, storage_filename FROM character_references "
                     "WHERE character_id = %s AND purpose = %s", (character_id, purpose))
        # A manager rename keeps the logical reference ID. Re-uploading the
        # same bytes must not recreate its old physical name or orphan the
        # renamed file.
        for logical, sha, size, stored in refs:
            if sha == digest and stored:
                file_storage.read(character_id, "references", stored, sha, size)
                return {"filename": logical, "sha256": sha, "size": size}
        legacy = next((row for row in refs if row[0] == canonical and row[1] == digest and not row[3]), None)
        if purpose == "reference" and legacy is None and len(refs) >= 5:
            raise ValueError("Maximum 5 references allowed")
        filename = canonical
        # A replaced reference may retain the old logical id; allocate a new
        # logical and storage identity rather than overwriting that reference.
        if purpose != "reference" or legacy is None and any(row[0] == canonical or row[3] == canonical for row in refs):
            import uuid
            filename = f"{digest[:16]}-{uuid.uuid4().hex[:12]}{suffix}"
            file_storage.replace(character_id, "references", filename, data, None)
        else:
            file_storage.put(character_id, "references", filename, data)
        execute("""
            INSERT INTO character_references (character_id, filename, sha256, size, storage_filename, purpose)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (character_id, filename) DO UPDATE SET sha256 = EXCLUDED.sha256,
                size = EXCLUDED.size, storage_filename = EXCLUDED.storage_filename
        """, (character_id, filename, digest, len(data), filename, purpose))
        self._audit(character_id, "reference_upload", brand_id, {"filename": filename})
        if purpose != "reference":
            for old, *_ in refs:
                self.delete_reference(character_id, brand_id, old)
        return {"filename": filename, "sha256": digest, "size": len(data)}

    @file_storage.serialized
    def delete_reference(self, character_id: str, brand_id: str, filename: str) -> None:
        """Delete reference image (owner only)."""
        char = self.get_character(character_id, brand_id)
        if not char or char["owner_brand_id"] != brand_id:
            raise ValueError("Not owner or character not found")
        rows = query("SELECT storage_filename FROM character_references WHERE character_id = %s AND filename = %s",
                     (character_id, filename))
        if not rows:
            return
        stored = rows[0][0]
        if stored:
            # Several logical legacy names may point at one immutable digest.
            others = query("SELECT 1 FROM character_references WHERE character_id = %s AND storage_filename = %s AND filename <> %s",
                           (character_id, stored, filename))
            if not others:
                file_storage.delete(character_id, "references", stored)
        else:
            if Path(filename).name != filename or filename in {".", ".."}:
                raise ValueError("Invalid reference filename")
            path = self.characters_root / character_id / "references" / filename
            if path.is_file() and not path.is_symlink():
                path.unlink()
        execute("DELETE FROM character_references WHERE character_id = %s AND filename = %s", (character_id, filename))
        self._audit(character_id, "reference_delete", brand_id, {"filename": filename})

    @file_storage.serialized
    def read_reference(self, character_id: str, filename: str) -> bytes | None:
        rows = query("SELECT sha256, size, storage_filename FROM character_references WHERE character_id = %s AND filename = %s",
                     (character_id, filename))
        if not rows:
            return None
        digest, size, stored = rows[0]
        if stored:
            return file_storage.read(character_id, "references", stored, digest, size)
        # Only explicitly unmigrated rows may read the preserved old volume.
        if Path(filename).name != filename or filename in {".", ".."}:
            raise ValueError("Invalid reference filename")
        path = self.characters_root / character_id / "references" / filename
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError("Legacy reference checksum mismatch")
        return data

    def check_generation_allowed(self, character_id: str, brand_id: str | None = None) -> tuple[bool, list[str]]:
        """Whether a NEW generation of ``brand_id`` may use the character.

        The owner brand always may (complete profile); another brand only while
        the owner keeps the character active for collaboration (AC2/AC3).
        Running generations and pending material are never re-checked (AC4).
        """
        char = query("SELECT active, owner_brand_id FROM characters WHERE id = %s", (character_id,))
        if not char:
            return False, ["Character not found"]
        complete, missing = _character_profile_complete(character_id, self.characters_root)
        if not complete:
            return False, [f"Incomplete profile: missing {', '.join(missing)}"]
        active, owner = char[0]
        self.last_owner = owner
        if brand_id is not None and brand_id == owner:
            return True, []
        if not active:
            return False, ["Character is not active"]
        return True, []


def migrate_existing_characters(module: CharactersModule, legacy_root: Path, default_owner_brand: str | None = None,
                                *, owners: dict[str, str] | None = None) -> dict:
    """Migrate existing characters from filesystem to module database.

    Scans the legacy CHARACTERS_ROOT for complete character directories and imports them
    into the module's database.

    Per AC6: Ambiguous owner must not be assigned silently. If default_owner_brand is None,
    migration requires explicit owner mapping and skips characters without clear ownership.
    Preserves IDs/profiles/references/history and existing jobs.
    """
    results = {"migrated": [], "skipped": [], "errors": []}

    if not legacy_root.is_dir():
        return results

    default_owner_brand = (default_owner_brand or "").strip()
    for char_dir in sorted(legacy_root.iterdir()):
        if not char_dir.is_dir():
            continue
        character_id = char_dir.name
        if character_id == "references":
            continue

        # Check completeness without importing CORE code into the isolated module container.
        missing = [name for name in REQUIRED_PROFILE_FILES if not (char_dir / name).is_file()]
        if missing:
            results["skipped"].append({"id": character_id, "reason": f"incomplete: missing {', '.join(missing)}"})
            continue

        # Check if already exists in module database
        existing = query("SELECT 1 FROM characters WHERE id = %s", (character_id,))
        if existing:
            results["skipped"].append({"id": character_id, "reason": "already exists in module database"})
            continue

        owner = owners.get(character_id, "").strip() if owners is not None else default_owner_brand
        if not owner:
            results["skipped"].append({"id": character_id, "reason": "owner_required"})
            continue

        try:
            # Load character from filesystem
            config = _load_character_profile(character_id, legacy_root)
            if config is None or config.get("id", character_id) != character_id:
                raise ValueError("character.json ID does not match its directory")
            if not isinstance(config.get("name"), str) or not config["name"].strip():
                raise ValueError("character.json must contain a character name")
            if not isinstance(config.get("system_prompt"), str):
                raise ValueError("system_prompt.txt must contain text")
            module_dir = module.characters_root / character_id
            same_directory = module_dir.resolve() == char_dir.resolve()
            if not same_directory:
                for filename in REQUIRED_PROFILE_FILES:
                    target = module_dir / filename
                    source_data = (char_dir / filename).read_bytes()
                    if target.is_file() and target.read_bytes() != source_data:
                        raise ValueError(f"Module profile file already differs: {filename}")
            legacy_refs = char_dir / "references"
            module_refs = module_dir / "references"
            if legacy_refs.is_dir() and not same_directory:
                for ref_file in legacy_refs.iterdir():
                    target = module_refs / ref_file.name
                    if ref_file.is_file() and target.is_file() and target.read_bytes() != ref_file.read_bytes():
                        raise ValueError(f"Module reference already differs: {ref_file.name}")

            # Insert into module database
            execute("""
                INSERT INTO characters (id, name, language, enabled, workflow, owner_brand_id, active, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, FALSE, NOW(), NOW())
            """, (character_id, config["name"], config.get("language", "uk"), config.get("enabled", True),
                  config.get("workflow"), owner))

            # Insert profile
            execute("""
                INSERT INTO character_profiles (character_id, system_prompt, voice, visual, generation, publishing, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
            """, (character_id, config["system_prompt"], json.dumps(config["voice"]), json.dumps(config["visual"]),
                  json.dumps(config["generation"]), json.dumps(config["publishing"])))

            if not same_directory:
                module_dir.mkdir(parents=True, exist_ok=True)
                for filename in REQUIRED_PROFILE_FILES:
                    target = module_dir / filename
                    if not target.exists():
                        shutil.copy2(char_dir / filename, target)

            # Copy reference images
            if legacy_refs.is_dir():
                module_refs.mkdir(parents=True, exist_ok=True)
                for ref_file in legacy_refs.iterdir():
                    if ref_file.is_file():
                        target = module_refs / ref_file.name
                        if not target.exists():
                            shutil.copy2(ref_file, target)
                        # Record in database
                        data = ref_file.read_bytes()
                        digest = hashlib.sha256(data).hexdigest()
                        execute("""
                            INSERT INTO character_references (character_id, filename, sha256, size, uploaded_at)
                            VALUES (%s, %s, %s, %s, NOW())
                            ON CONFLICT (character_id, filename) DO NOTHING
                        """, (character_id, ref_file.name, digest, ref_file.stat().st_size))

            # Audit log
            execute("""
                INSERT INTO character_audit (character_id, action, actor_brand_id, details, at)
                VALUES (%s, 'migrate', %s, %s, NOW())
            """, (character_id, owner, json.dumps({"source": "legacy_filesystem"})))

            results["migrated"].append(character_id)

        except Exception as e:
            results["errors"].append({"id": character_id, "error": str(e)})

    return results


def health_check() -> dict:
    # Container liveness only: CORE gives database credentials to a READY module, and
    # READY needs this answer, so waiting for the database here would never activate.
    return {"ready": True}
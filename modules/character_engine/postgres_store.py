"""Scoped PostgreSQL persistence for Character Engine synthetic scenarios."""

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from .domain import apply_event
from .package import MAX_PERSONALITY_BYTES, _validated_personality
from .store import Conflict, KEY, MAX_EVENTS, MAX_INSTANCES, NUM, NotFound

_TRAIT = re.compile(r"[a-z][a-z0-9_]{0,31}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _id(instance_id):
    if not isinstance(instance_id, str) or not re.fullmatch(r"[a-f0-9]{32}", instance_id):
        raise NotFound()
    return str(UUID(hex=instance_id))


def _event(body):
    keys = ("event_id", "expected_revision", "trait", "delta")
    if type(body) is not dict or set(body) != set(keys):
        raise ValueError("invalid event fields")
    eid, rev, trait, delta = (body[name] for name in keys)
    if (not isinstance(eid, str) or not KEY.fullmatch(eid)
            or type(rev) is not int or not 0 <= rev <= MAX_EVENTS
            or not isinstance(trait, str) or not _TRAIT.fullmatch(trait)
            or not isinstance(delta, str) or not NUM.fullmatch(delta)):
        raise ValueError("invalid event values")
    number = Decimal(delta)
    normal = format(number.normalize() if number else Decimal(0), "f")
    return eid, rev, trait, normal, _digest(_json([rev, trait, normal]))


class PostgresStore:
    """The trusted caller supplies scope and a fresh transactional connection.

    The factory must set the established module-owned search_path and tuple rows.
    No secrets, connection endpoints, or caller-supplied scope setters live here.
    """

    def __init__(self, connect, *, scope_id, clock=None, policy_version="ce4-v1"):
        scope = scope_id if isinstance(scope_id, UUID) else UUID(scope_id)
        if not scope.int:
            raise ValueError("scope must be a non-nil trusted UUID")
        if not isinstance(policy_version, str) or not policy_version or len(policy_version) > 64:
            raise ValueError("invalid policy version")
        self._scope = str(scope)
        self._connect = connect
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._policy_version = policy_version
        key = hashlib.sha256(b"ce4-instance-quota:" + scope.bytes).digest()[:8]
        self._quota_lock = int.from_bytes(key, "big", signed=True)

    @contextmanager
    def _transaction(self):
        connection = self._connect()
        try:
            if getattr(connection, "autocommit", False):
                raise ValueError("transactional connection required")
            cursor = connection.cursor()
            try:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                yield cursor
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                cursor.close()
        finally:
            connection.close()

    @staticmethod
    def _instance(cursor, ids, *, lock=False):
        sql = ("SELECT character_ref,current_revision,budget_day FROM ce_instance "
               "WHERE scope_id=%s::uuid AND instance_id=%s::uuid")
        cursor.execute(sql + (" FOR UPDATE" if lock else ""), ids)
        row = cursor.fetchone()
        if row is None:
            raise NotFound()
        return row

    @staticmethod
    def _state(cursor, ids, revision):
        cursor.execute("""SELECT state::text FROM ce_revision
                          WHERE scope_id=%s::uuid AND instance_id=%s::uuid AND revision=%s""",
                       (*ids, revision))
        row = cursor.fetchone()
        if row is None:
            raise RuntimeError("missing Character Engine revision")
        return json.loads(row[0])

    @classmethod
    def _snapshot(cls, cursor, ids, reference, revision):
        state = cls._state(cursor, ids, revision)
        cursor.execute("""SELECT event_id,revision,changes::text FROM ce_receipt
                          WHERE scope_id=%s::uuid AND instance_id=%s::uuid
                          AND revision<=%s ORDER BY revision""", (*ids, revision))
        events = [{"event_id": key, "revision": rev, "changes": json.loads(changes)}
                  for key, rev, changes in cursor.fetchall()]
        return {"id": UUID(ids[1]).hex, "character_ref": reference, "revision": revision,
                "state": state, "events": events}

    def create(self, ref, state, *, source_digest=None):
        if not isinstance(ref, str) or not KEY.fullmatch(ref):
            raise ValueError("invalid character_ref")
        encoded = _json(state)
        raw = encoded.encode("utf-8")
        if len(raw) > MAX_PERSONALITY_BYTES:
            raise ValueError("seed state too large")
        validated = _validated_personality(raw)
        digest = _digest(encoded) if source_digest is None else source_digest
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError("invalid seed digest")
        identifier = uuid4()
        ids = (self._scope, str(identifier))
        with self._transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (self._quota_lock,))
            cursor.execute("SELECT count(*) FROM ce_instance WHERE scope_id=%s::uuid", (self._scope,))
            if cursor.fetchone()[0] >= MAX_INSTANCES:
                raise Conflict("instance_limit")
            cursor.execute("""INSERT INTO ce_instance (scope_id,instance_id,character_ref)
                              VALUES (%s::uuid,%s::uuid,%s)""", (*ids, ref))
            cursor.execute("""INSERT INTO ce_revision
                              (scope_id,instance_id,revision,state,origin,source_digest,policy_version)
                              VALUES (%s::uuid,%s::uuid,0,%s::jsonb,'synthetic_seed',%s,%s)""",
                           (*ids, encoded, digest, self._policy_version))
        return {"id": identifier.hex, "character_ref": ref, "revision": 0, "state": validated, "events": []}

    def get(self, instance_id):
        ids = (self._scope, _id(instance_id))
        with self._transaction() as cursor:
            ref, revision, _ = self._instance(cursor, ids)
            return self._snapshot(cursor, ids, ref, revision)

    def event(self, instance_id, body):
        event_id, expected, trait, delta, digest = _event(body)
        ids = (self._scope, _id(instance_id))
        with self._transaction() as cursor:
            ref, revision, last_day = self._instance(cursor, ids, lock=True)
            cursor.execute("""SELECT request_digest,revision FROM ce_receipt
                              WHERE scope_id=%s::uuid AND instance_id=%s::uuid AND event_id=%s""",
                           (*ids, event_id))
            prior = cursor.fetchone()
            if prior is not None:
                if prior[0] != digest:
                    raise Conflict("event_id_conflict")
                return self._snapshot(cursor, ids, ref, prior[1])
            if revision != expected:
                raise Conflict("revision_conflict")
            if revision >= MAX_EVENTS:
                raise Conflict("event_limit")
            now = self._clock()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("trusted clock must supply a timezone")
            today = now.astimezone(timezone.utc).date()
            day = max(today, last_day or today)
            state = self._state(cursor, ids, revision)
            cursor.execute("""SELECT spent FROM ce_trait_budget WHERE scope_id=%s::uuid
                              AND instance_id=%s::uuid AND day_utc=%s AND trait_key=%s""", (*ids, day, trait))
            row = cursor.fetchone()
            spent = {trait: format(row[0], "f")} if row is not None else {}
            updated, changes, next_spent = apply_event(state, {"trait": trait, "delta": delta}, spent=spent)
            after = revision + 1
            cursor.execute("""INSERT INTO ce_revision
                              (scope_id,instance_id,revision,parent_revision,state,origin,source_digest,policy_version)
                              VALUES (%s::uuid,%s::uuid,%s,%s,%s::jsonb,'synthetic_event',%s,%s)""",
                           (*ids, after, revision, _json(updated), digest, self._policy_version))
            cursor.execute("""INSERT INTO ce_receipt
                              (scope_id,instance_id,event_id,request_digest,revision,changes)
                              VALUES (%s::uuid,%s::uuid,%s,%s,%s,%s::jsonb)""",
                           (*ids, event_id, digest, after, _json(changes)))
            if trait in next_spent and next_spent[trait] != spent.get(trait):
                cursor.execute("""INSERT INTO ce_trait_budget (scope_id,instance_id,day_utc,trait_key,spent)
                                  VALUES (%s::uuid,%s::uuid,%s,%s,%s)
                                  ON CONFLICT (scope_id,instance_id,day_utc,trait_key)
                                  DO UPDATE SET spent=EXCLUDED.spent""",
                               (*ids, day, trait, Decimal(next_spent[trait])))
            cursor.execute("""UPDATE ce_instance SET current_revision=%s,budget_day=%s
                              WHERE scope_id=%s::uuid AND instance_id=%s::uuid AND current_revision=%s""",
                           (after, day, *ids, revision))
            if cursor.rowcount != 1:
                raise Conflict("revision_conflict")
            return self._snapshot(cursor, ids, ref, after)

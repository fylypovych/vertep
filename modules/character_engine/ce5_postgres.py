"""Private CE5 PostgreSQL ledger for trusted synthetic callers.

The caller supplies a connection factory for the Vertep-owned schema, verified
scope and current policy/grants. No prompt, reply, observations or intents are
stored here, and a receipt is not a delivery instruction.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import re

from .ce5_runtime import TurnProjection, _fingerprint, _scope_key
from .evolution import reduce_proposals
from .memory import Scope
from .store import Conflict, NotFound
from .modes import read_mode

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_REVISION = (1 << 63) - 1


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid scope or operation identifier")
    return value


def _revision(value):
    if type(value) is not int or not 0 <= value < _MAX_REVISION:
        raise ValueError("invalid revision")
    return value


def _day(value):
    if type(value) is not date:
        raise ValueError("trusted UTC day is required")
    return value


def _serialize(value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(body.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("CE5 snapshot is too large")
    return body


@dataclass(frozen=True)
class Receipt:
    operation_id: str
    revision: int
    result_digest: str
    replayed: bool


@dataclass(frozen=True)
class Snapshot:
    revision: int
    policy_revision: int
    state: dict
    spent: dict
    budget_day: date


class TurnLedger:
    def __init__(self, connect, *, brand_id, character_id, scope: Scope, require_dispatch=False):
        if not isinstance(scope, Scope):
            raise ValueError("verified scope is required")
        self._connect = connect
        self._require_dispatch = require_dispatch is True
        self._keys = (_identifier(brand_id), _identifier(character_id), _scope_key(scope))
        self._scope = (scope.instance_id, scope.timeline_id, scope.principal_id, scope.actor_id)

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

    def create(self, state: dict, *, policy_revision: int, budget_day: date):
        """Create a verified scoped snapshot; a replay cannot replace the original."""
        encoded = _serialize(state)
        reduce_proposals(state, (), spent={}, evidence_ids=frozenset())
        with self._transaction() as cursor:
            cursor.execute("""INSERT INTO ce5_snapshot
                (brand_id,character_id,scope_digest,instance_id,timeline_id,principal_id,actor_id,
                 policy_revision,state,budget_day_utc)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""",
                (*self._keys, *self._scope, _revision(policy_revision), encoded, _day(budget_day)))
            if cursor.rowcount != 1:
                raise Conflict("scope_exists")

    def _read(self, cursor, *, lock=False):
        sql = """SELECT revision,policy_revision,state::text,spent::text,budget_day_utc
                 FROM ce5_snapshot WHERE brand_id=%s AND character_id=%s AND scope_digest=%s
                 AND instance_id=%s AND timeline_id=%s AND principal_id=%s AND actor_id=%s"""
        cursor.execute(sql + (" FOR UPDATE" if lock else ""), (*self._keys, *self._scope))
        row = cursor.fetchone()
        if row is None:
            raise NotFound()
        return Snapshot(row[0], row[1], json.loads(row[2]), json.loads(row[3]), row[4])

    def snapshot(self):
        with self._transaction() as cursor:
            return self._read(cursor)

    def reserve_dispatch(self, claim) -> bool:
        """CAS and reserve before sending a task; expiry never enables a replay."""
        from .turn_service import DispatchClaim

        if (type(claim) is not DispatchClaim
                or (claim.key.brand_id, claim.key.character_id, _scope_key(claim.key.scope)) != self._keys
                or type(claim.request_digest) is not str or not _SHA.fullmatch(claim.request_digest)
                or type(claim.deadline) is not int):
            raise ValueError("invalid scoped dispatch claim")
        op = _identifier(claim.key.operation_id)
        before = _revision(claim.expected_revision)
        policy = _revision(claim.expected_policy_revision)
        deadline = datetime.fromtimestamp(claim.deadline, timezone.utc)
        with self._transaction() as cursor:
            if claim.mode is not None and read_mode(cursor, *self._keys[:2], lock=True) != claim.mode:
                return False
            current = self._read(cursor, lock=True)
            if (current.revision, current.policy_revision) != (before, policy):
                return False
            cursor.execute("""INSERT INTO ce5_dispatch_claim
                (brand_id,character_id,scope_digest,operation_id,expected_revision,
                 expected_policy_revision,request_digest,deadline)
                SELECT %s,%s,%s,%s,%s,%s,%s,%s
                WHERE %s > clock_timestamp() AND NOT EXISTS (
                    SELECT 1 FROM ce5_turn_receipt WHERE brand_id=%s AND character_id=%s
                        AND scope_digest=%s AND operation_id=%s
                )
                ON CONFLICT (brand_id,character_id,scope_digest,operation_id) DO NOTHING""",
                (*self._keys, op, before, policy, claim.request_digest, deadline, deadline, *self._keys, op))
            return cursor.rowcount == 1

    def commit(self, plan: TurnProjection, *, budget_day: date, request_digest: str) -> Receipt:
        """CAS update state and receipt atomically; an exact retry returns a receipt only."""
        if (type(plan) is not TurnProjection or plan.scope_digest != self._keys[2]
                or plan.character_id != self._keys[1]):
            raise ValueError("projection cannot be used with this scope")
        if not isinstance(request_digest, str) or not _SHA.fullmatch(request_digest):
            raise ValueError("invalid request digest")
        op = _identifier(plan.operation_id)
        day = _day(budget_day)
        before = _revision(plan.expected_revision)
        policy = _revision(plan.expected_policy_revision)
        state, spent = _serialize(plan.state), _serialize(plan.spent)
        reduce_proposals(plan.state, (), spent=plan.spent, evidence_ids=frozenset())
        fingerprint = _fingerprint([plan.state, plan.spent, policy, before + 1])
        with self._transaction() as cursor:
            if plan.mode is not None and read_mode(cursor, *self._keys[:2], lock=True) != plan.mode:
                raise Conflict("mode_changed")
            current = self._read(cursor, lock=True)
            if plan.mode is not None and plan.mode.name == "simple" and (
                    current.state != plan.state or (current.spent if day == current.budget_day else {}) != plan.spent):
                raise Conflict("simple_mode_cannot_change_character")
            cursor.execute("""SELECT request_digest,result_digest,result_revision
                              FROM ce5_turn_receipt WHERE brand_id=%s AND character_id=%s
                              AND scope_digest=%s AND operation_id=%s""", (*self._keys, op))
            old = cursor.fetchone()
            if old:
                if old[0] != request_digest:
                    raise Conflict("operation_id_conflict")
                return Receipt(op, old[2], old[1], True)
            if self._require_dispatch:
                cursor.execute("""SELECT 1 FROM ce5_dispatch_claim WHERE brand_id=%s AND character_id=%s
                                  AND scope_digest=%s AND operation_id=%s AND request_digest=%s
                                  AND expected_revision=%s AND expected_policy_revision=%s
                                  AND deadline > clock_timestamp()""",
                               (*self._keys, op, request_digest, before, policy))
                if cursor.fetchone() is None:
                    raise Conflict("dispatch_claim_required")
            if day < current.budget_day:
                raise Conflict("budget_day_conflict")
            current_spent = current.spent if day == current.budget_day else {}
            if (current.revision != before or current.policy_revision != policy
                    or _fingerprint(current.state) != plan.base_state_digest
                    or _fingerprint(current_spent) != plan.base_spent_digest):
                raise Conflict("revision_policy_or_budget_conflict")
            cursor.execute("""UPDATE ce5_snapshot SET revision=%s,state=%s::jsonb,spent=%s::jsonb,budget_day_utc=%s
                              WHERE brand_id=%s AND character_id=%s AND scope_digest=%s
                              AND revision=%s AND policy_revision=%s""",
                           (before + 1, state, spent, day, *self._keys, before, policy))
            if cursor.rowcount != 1:
                raise Conflict("revision_conflict")
            cursor.execute("""INSERT INTO ce5_turn_receipt
                              (brand_id,character_id,scope_digest,operation_id,expected_revision,result_revision,
                               policy_revision,budget_day_utc,request_digest,result_digest)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (*self._keys, op, before, before + 1, policy, day, request_digest, fingerprint))
            return Receipt(op, before + 1, fingerprint, False)

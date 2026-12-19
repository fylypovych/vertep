"""Private CE5 support store for an already authorized TurnLedger scope.

Only the Vertep-assigned module schema is used. Revocation and retrieval
serialize on the CE5 scope row. A returned hit is a one-time projection, not
permission to cache or dispatch it after a later authorization change.
Simulation receipts contain drafts, never instructions to execute them.
"""

from dataclasses import asdict, fields, replace
from datetime import datetime
from decimal import Decimal
import json

from . import memory
from .ce5_postgres import TurnLedger, _revision, _serialize
from .simulation import (
    ScheduledCycleDraft, SimulationCheckpoint, SimulationDraft, SimulationPolicy, SimulationScope,
    plan_aging_toggle, plan_catch_up, plan_due_cycles,
)
from .simulation_runtime import (
    PendingAgingChange, SimulationCommand, SimulationConflict, SimulationJournalSnapshot,
    SimulationReceipt, SimulationScopeNotFound,
)
from .store import Conflict
from .modes import read_mode

_KEYS = "brand_id=%s AND character_id=%s AND scope_digest=%s"
_HISTORY_BATCHES = 16


def _wire(value):
    """JSON-safe lossless projection for the private simulation contract."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        # No context rounding; replay compares decoded Decimal values.
        return str(value)
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_wire(item) for item in value]
    return value


def _checkpoint(data):
    return SimulationCheckpoint(
        datetime.fromisoformat(data["cursor"]), data["aging_enabled"], Decimal(data["age_elapsed_days"]),
        Decimal(data["aging_rate"]),
        datetime.fromisoformat(data["age_anchor_cursor"]) if data["age_anchor_cursor"] else None,
        Decimal(data["age_anchor_days"]) if data["age_anchor_days"] is not None else None,
    )


def _pending(data):
    if data is None:
        return None
    return PendingAgingChange(datetime.fromisoformat(data["effective_at"]), data["enabled"],
                              Decimal(data["rate"]), SimulationPolicy(**data["policy"]))


def _command(data):
    return SimulationCommand(
        data["request_id"], data["expected_revision"], datetime.fromisoformat(data["now"]),
        SimulationPolicy(**data["policy"]), data["aging_enabled"],
        Decimal(data["aging_rate"]) if data["aging_rate"] is not None else None,
    )


def _receipt(scope, data):
    return SimulationReceipt(
        scope, data["request_id"], data["revision"], _checkpoint(data["before"]), _checkpoint(data["after"]),
        datetime.fromisoformat(data["schedule_cursor"]), _pending(data["pending_aging_change"]),
        tuple(SimulationDraft(**{**item, "start": datetime.fromisoformat(item["start"]),
                                "end": datetime.fromisoformat(item["end"])}) for item in data["intervals"]),
        tuple(ScheduledCycleDraft(**{**item, "due_at": datetime.fromisoformat(item["due_at"])})
              for item in data["due_cycles"]), data["has_more"], data["clock_rollback"],
    )


class SupportLedger(TurnLedger):
    """Scope-bound support operations; authorize entry before construction/use."""

    def __init__(self, connect, *, brand_id, character_id, scope: memory.Scope, mode_aware=False):
        super().__init__(connect, brand_id=brand_id, character_id=character_id, scope=scope)
        self._memory_scope = scope
        self._mode_aware = mode_aware is True
        self._simulation_scope = SimulationScope(brand_id, character_id, scope.timeline_id)

    def put_memory(self, record: memory.Memory, text: str) -> None:
        """Insert immutable scoped runtime memory; retries cannot replace text."""
        if not isinstance(record, memory.Memory) or record.scope != self._memory_scope:
            raise ValueError("verified scoped memory is required")
        if not isinstance(text, str) or len(text) > memory._MAX_TEXT:
            raise ValueError("invalid authorized memory text")
        metadata = {field.name: getattr(record, field.name) for field in fields(record)
                    if field.name not in {"scope", "memory_id", "occurred_at"}}
        # Keep legacy scalar rows byte-equivalent for duplicate-ID idempotency.
        for name in ("salience_components", "salience_weights"):
            if metadata.get(name) is None:
                metadata.pop(name, None)
        metadata["provenance"] = [asdict(item) for item in record.provenance]
        encoded = _serialize(_wire(metadata))
        with self._transaction() as cursor:
            self._read(cursor, lock=True)
            cursor.execute(f"""SELECT 1 FROM ce5_memory_revocation
                WHERE {_KEYS} AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(%s::jsonb->'provenance') AS source
                    WHERE source->>'source_id'=source_id
                    AND (source_version='' OR source->>'version'=source_version))""", (*self._keys, encoded))
            if cursor.fetchone() is not None:
                raise Conflict("memory_source_revoked")
            cursor.execute("""INSERT INTO ce5_memory
                  (brand_id,character_id,scope_digest,memory_id,occurred_at,metadata,body)
                  VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s)
                  ON CONFLICT (brand_id,character_id,scope_digest,memory_id) DO NOTHING""",
                (*self._keys, record.memory_id, record.occurred_at, encoded, text))
            if cursor.rowcount != 1:
                cursor.execute(f"""SELECT 1 FROM ce5_memory WHERE {_KEYS}
                        AND memory_id=%s AND occurred_at=%s AND metadata=%s::jsonb AND body=%s""",
                    (*self._keys, record.memory_id, record.occurred_at, encoded, text))
                if cursor.fetchone() is None:
                    raise Conflict("memory_id_conflict")

    def revoke_source(self, ref: memory.SourceRef | str) -> None:
        """Irreversibly withdraw a source identity or one source version in this scope."""
        if isinstance(ref, memory.SourceRef):
            source_id, version = ref.source_id, ref.version
        else:
            memory._identifier(ref)
            source_id, version = ref, ""
        with self._transaction() as cursor:
            self._read(cursor, lock=True)
            cursor.execute("""INSERT INTO ce5_memory_revocation
                    (brand_id,character_id,scope_digest,source_id,source_version)
                    VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (brand_id,character_id,scope_digest,source_id,source_version) DO NOTHING""",
                (*self._keys, source_id, version))
            if cursor.rowcount == 1:
                # A plan pinned before revocation must fail the TurnLedger CAS,
                # even if it passed evidence validation before this transaction.
                cursor.execute(f"""UPDATE ce5_snapshot SET policy_revision=policy_revision+1
                    WHERE {_KEYS}""", self._keys)
                if cursor.rowcount != 1:
                    raise Conflict("scope_changed")

    def retrieve_memory(self, *, query: str, now: datetime, limit: int = memory.MAX_HITS):
        memory._utc(now)
        if not isinstance(query, str) or len(query) > memory._MAX_QUERY or type(limit) is not int or not 0 <= limit <= memory.MAX_HITS:
            raise ValueError("invalid query or retrieval limit")
        if not limit:
            return ()
        dataset = self.load_memory_dataset(now=now)
        return memory.retrieve(dataset, scope=self._memory_scope, query=query, now=now, limit=limit)

    def load_memory_dataset(self, *, now: datetime):
        """One private scoped projection; caller must recheck policy before dispatch."""
        memory._utc(now)
        with self._transaction() as cursor:
            self._read(cursor, lock=True)
            cursor.execute("""SELECT m.memory_id,m.occurred_at,m.metadata::text,m.body
                FROM ce5_memory m WHERE m.brand_id=%s AND m.character_id=%s AND m.scope_digest=%s
                AND m.occurred_at <= %s AND NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(m.metadata->'provenance') AS source
                    JOIN ce5_memory_revocation r ON r.brand_id=m.brand_id AND r.character_id=m.character_id
                        AND r.scope_digest=m.scope_digest AND r.source_id=source->>'source_id'
                        AND (r.source_version='' OR r.source_version=source->>'version')
                ) ORDER BY m.occurred_at DESC,m.memory_id COLLATE "C" LIMIT %s""",
                (*self._keys, now, memory.MAX_CANDIDATES))
            records, bodies = [], {}
            for ident, occurred, metadata, body in cursor.fetchall():
                data = json.loads(metadata)
                data["last_recalled_at"] = datetime.fromisoformat(data["last_recalled_at"])
                data["provenance"] = tuple(memory.SourceRef(**source) for source in data["provenance"])
                data["links"] = tuple(data["links"])
                # timestamptz uses the server session time zone on its way back.
                records.append(memory.Memory(ident, self._memory_scope,
                    occurred_at=occurred.astimezone(now.tzinfo), **data))
                bodies[ident] = body
            return memory.Dataset(self._memory_scope, tuple(records), lambda item: bodies[item.memory_id])

    def _simulation(self, cursor):
        cursor.execute(f"""SELECT revision,initial_checkpoint::text,checkpoint::text,pending::text
                          FROM ce5_simulation WHERE {_KEYS}""", self._keys)
        row = cursor.fetchone()
        if row is None:
            raise SimulationScopeNotFound("simulation scope is not initialized")
        rev, initial, checkpoint, pending = row
        return rev, _checkpoint(json.loads(initial)), _checkpoint(json.loads(checkpoint)), (
            _pending(json.loads(pending)) if pending is not None else None)

    def _active_mode(self, cursor):
        if not self._mode_aware:
            return None
        mode = read_mode(cursor, lock=True)
        if mode.name != "advanced":
            raise SimulationConflict("simple mode pauses simulation")
        return mode

    def initialize_simulation(self, checkpoint: SimulationCheckpoint) -> SimulationJournalSnapshot:
        if not isinstance(checkpoint, SimulationCheckpoint):
            raise ValueError("a simulation checkpoint is required")
        encoded = _serialize(_wire(asdict(checkpoint)))
        with self._transaction() as cursor:
            self._active_mode(cursor)
            self._read(cursor, lock=True)
            cursor.execute("""INSERT INTO ce5_simulation
                    (brand_id,character_id,scope_digest,initial_checkpoint,checkpoint)
                    VALUES (%s,%s,%s,%s::jsonb,%s::jsonb)
                    ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""", (*self._keys, encoded, encoded))
            rev, initial, current, pending = self._simulation(cursor)
            if initial != checkpoint:
                raise SimulationConflict("scope is already initialized")
            # Leave default epoch on old records; their first tick rebases.
            return self._simulation_snapshot(cursor, rev, current, pending)

    def _simulation_snapshot(self, cursor, revision, current, pending):
        cursor.execute(f"""SELECT receipt::text FROM ce5_simulation_receipt WHERE {_KEYS}
            AND result_revision > base_revision ORDER BY result_revision DESC LIMIT %s""",
            (*self._keys, _HISTORY_BATCHES))
        tail = [_receipt(self._simulation_scope, json.loads(row[0])) for row in reversed(cursor.fetchall())]
        return SimulationJournalSnapshot(self._simulation_scope, revision, current, current.cursor, pending,
            tuple(item for receipt in tail for item in receipt.intervals),
            tuple(item for receipt in tail for item in receipt.due_cycles))

    def simulation_snapshot(self) -> SimulationJournalSnapshot:
        """Read checkpoint plus the most recent bounded tail of draft batches."""
        with self._transaction() as cursor:
            self._read(cursor, lock=True)
            revision, _, checkpoint, pending = self._simulation(cursor)
            return self._simulation_snapshot(cursor, revision, checkpoint, pending)

    def commit_simulation(self, command: SimulationCommand) -> SimulationReceipt:
        with self._transaction() as cursor:
            return self._commit_simulation(cursor, command)

    def _commit_simulation(self, cursor, command: SimulationCommand) -> SimulationReceipt:
        """Commit simulation inside an existing module-owned transaction."""
        if not isinstance(command, SimulationCommand):
            raise ValueError("a simulation command is required")
        _revision(command.expected_revision)
        mode = self._active_mode(cursor)
        self._read(cursor, lock=True)
        revision, _, checkpoint, prior_pending = self._simulation(cursor)
        cursor.execute(f"""SELECT request::text,receipt::text FROM ce5_simulation_receipt
                        WHERE {_KEYS} AND request_id=%s""", (*self._keys, command.request_id))
        prior = cursor.fetchone()
        if prior is not None:
            if _command(json.loads(prior[0])) != command:
                raise SimulationConflict("request ID reused with a different command")
            return _receipt(self._simulation_scope, json.loads(prior[1]))
        if command.expected_revision != revision:
            raise SimulationConflict("simulation revision is stale")
        scope = self._simulation_scope
        rebase = False
        if mode is not None:
            cursor.execute(f"SELECT mode_epoch FROM ce5_simulation WHERE {_KEYS}", self._keys)
            epoch, = cursor.fetchone()
            rebase = epoch != mode.epoch
            if rebase:
                floor = max(checkpoint.cursor, mode.advanced_since)
                if command.now < floor:
                    raise SimulationConflict("simulation command predates mode resume")
                checkpoint = replace(checkpoint, cursor=floor, age_anchor_cursor=floor,
                                     age_anchor_days=checkpoint.age_elapsed_days)
                if prior_pending is not None:
                    prior_pending = replace(prior_pending, effective_at=max(floor, prior_pending.effective_at))
        change = None if command.aging_enabled is None else PendingAgingChange(
            command.now, command.aging_enabled,
            checkpoint.aging_rate if command.aging_rate is None else command.aging_rate, command.policy)
        if self._mode_aware and prior_pending is not None and change is None:
            if command.now < prior_pending.effective_at:
                raise SimulationConflict("simulation command predates pending aging change")
            change = prior_pending
        if prior_pending is not None and change != prior_pending:
            raise SimulationConflict("continue the pending aging change at its original effective time")
        plan = (plan_catch_up(scope, checkpoint, command.now, command.policy) if change is None else
                plan_aging_toggle(scope, checkpoint, change.effective_at, change.enabled, change.policy,
                                  rate=change.rate))
        pending = change if plan.has_more else None
        if plan.before != checkpoint or plan.after.cursor < checkpoint.cursor:
            raise SimulationConflict("simulation plan moved backwards")
        watermark = plan.after.cursor
        cycles = plan_due_cycles(scope, checkpoint.cursor, watermark,
                                 change.policy if change else command.policy)
        changed = int(rebase or plan.after != checkpoint or pending != prior_pending)
        receipt = SimulationReceipt(scope, command.request_id, revision + changed, checkpoint, plan.after,
                                    watermark, pending, plan.drafts, cycles, plan.has_more, plan.clock_rollback)
        cursor.execute(f"""UPDATE ce5_simulation SET revision=%s,checkpoint=%s::jsonb,pending=%s::jsonb
            WHERE {_KEYS} AND revision=%s""",
            (receipt.revision, _serialize(_wire(asdict(receipt.after))),
             _serialize(_wire(asdict(pending))) if pending else None, *self._keys, revision))
        if cursor.rowcount != 1:
            raise SimulationConflict("simulation revision is stale")
        if rebase:
            cursor.execute(f"UPDATE ce5_simulation SET mode_epoch=%s WHERE {_KEYS}", (mode.epoch, *self._keys))
        data = asdict(receipt)
        del data["scope"]
        cursor.execute("""INSERT INTO ce5_simulation_receipt
            (brand_id,character_id,scope_digest,request_id,base_revision,result_revision,request,receipt)
            VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)""",
            (*self._keys, command.request_id, revision, receipt.revision,
             _serialize(_wire(asdict(command))), _serialize(_wire(data))))
        return receipt

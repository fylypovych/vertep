"""Consume persisted simulation cycles into a local, evidence-only journal."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json

from .ce5_support_postgres import SupportLedger, _receipt
from .modes import read_mode
from .store import Conflict, NotFound

_FIELDS = "brand_id=%s AND character_id=%s AND scope_digest=%s"


@dataclass(frozen=True)
class CycleJournalEntry:
    kind: str
    period_key: str
    draft_id: str
    source_request_id: str
    intervals: tuple[str, ...]
    activity_microseconds: tuple[tuple[str, int], ...]
    coverage: str = "fictional_simulation_source_batch_only"


def _lower(draft):
    first = date.fromisoformat(draft.period_key.split("..")[0])
    count = 1 if draft.kind == "daily_consolidation" else 7
    return datetime.combine(first, time(), timezone.utc) - timedelta(days=count)


class CycleJournal(SupportLedger):
    """Trusted scheduler entry point; no prompts, memories, messages, or LLM calls."""

    def available(self):
        with self._transaction() as cursor:
            cursor.execute("SELECT to_regclass('ce5_cycle_journal') IS NOT NULL")
            return bool(cursor.fetchone()[0])

    def record_cycle(self, source_request_id: str, draft_id: str, *, now: datetime):
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("aware clock required")
        if any(type(s) is not str or not 1 <= len(s) <= 160 for s in (source_request_id, draft_id)):
            raise ValueError("invalid cycle reference")
        with self._transaction() as cursor:
            if read_mode(cursor, *self._keys[:2], lock=True).name != "advanced":
                raise Conflict("simple mode pauses cycle journal")
            self._read(cursor, lock=True)
            cursor.execute(f"""SELECT receipt::text FROM ce5_simulation_receipt
                WHERE {_FIELDS} AND request_id=%s""", (*self._keys, source_request_id))
            row = cursor.fetchone()
            if row is None:
                raise NotFound()
            source = _receipt(self._simulation_scope, json.loads(row[0]))
            draft = next((cycle for cycle in source.due_cycles if cycle.draft_id == draft_id), None)
            if draft is None:
                raise NotFound()
            if now < draft.due_at:
                raise Conflict("scheduled cycle is not due")

            cursor.execute(f"""SELECT draft_id,source_request_id,receipt::text FROM ce5_cycle_journal
                WHERE {_FIELDS} AND kind=%s AND period_key=%s""", (*self._keys, draft.kind, draft.period_key))
            existing = cursor.fetchone()
            if existing is not None:
                return self._entry(draft, *existing)

            totals = {}
            references = []
            start = _lower(draft)
            for interval in source.intervals:
                # Clipping avoids attributing another calendar period to this cycle.
                delta = min(interval.end, draft.due_at) - max(interval.start, start)
                duration = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
                if duration <= 0:
                    continue
                totals[interval.activity] = totals.get(interval.activity, 0) + duration
                references.append(interval.draft_id)
            if not references:
                raise Conflict("no simulated evidence in the source batch")
            data = json.dumps({"intervals": references, "totals": sorted(totals.items())}, separators=(",", ":"))
            cursor.execute("""INSERT INTO ce5_cycle_journal
                (brand_id,character_id,scope_digest,kind,period_key,source_request_id,draft_id,receipt)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                (*self._keys, draft.kind, draft.period_key, source_request_id, draft_id, data))
            return self._entry(draft, draft_id, source_request_id, data)

    @staticmethod
    def _entry(draft, draft_id, source_request_id, encoded):
        payload = json.loads(encoded)
        return CycleJournalEntry(draft.kind, draft.period_key, draft_id, source_request_id,
                                 tuple(payload["intervals"]), tuple(tuple(t) for t in payload["totals"]))

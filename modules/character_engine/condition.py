"""Private, advanced-mode-only emotional and physical condition, not personality."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from types import MappingProxyType

from .ce5_postgres import TurnLedger, _revision
from .evolution import decay_emotion
from .modes import read_mode
from .store import Conflict, NotFound

_KEY = re.compile(r"[a-z][a-z0-9_]{0,47}")
_PHYSICAL = frozenset({"energy", "fatigue", "stress", "hunger", "sleepiness", "wellbeing"})
_KEYS = "brand_id=%s AND character_id=%s AND scope_digest=%s"
_MIN_HALF_LIFE = Decimal(".001")
_MAX_HOURS = Decimal("1000000000")


def _number(value, minimum=Decimal(0), maximum=Decimal(100)):
    if not isinstance(value, Decimal) or not value.is_finite() or not minimum <= value <= maximum:
        raise ValueError("invalid bounded indicator number")
    return value


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("an aware datetime is required")
    return value.astimezone(timezone.utc)


def _key(key):
    if not isinstance(key, tuple) or len(key) != 2 or not all(type(v) is str for v in key):
        raise ValueError("invalid condition key")
    family, name = key
    if not ((family == "emotion" and _KEY.fullmatch(name)) or (family == "physical" and name in _PHYSICAL)):
        raise ValueError("invalid condition indicator")
    return f"{family}:{name}"


@dataclass(frozen=True)
class Indicator:
    value: Decimal
    baseline: Decimal
    half_life_hours: Decimal

    def __post_init__(self):
        _number(self.value)
        _number(self.baseline)
        _number(self.half_life_hours, _MIN_HALF_LIFE, _MAX_HOURS)


@dataclass(frozen=True)
class ConditionSnapshot:
    revision: int
    mode_epoch: int
    as_of: datetime
    indicators: MappingProxyType


def _row(revision, epoch, at, payload):
    entries = {}
    for key, entry in payload.items():
        family, name = key.split(":", 1)
        entries[(family, name)] = Indicator(Decimal(entry["value"]), Decimal(entry["baseline"]),
                                             Decimal(entry["half_life"]))
    return ConditionSnapshot(revision, epoch, _utc(at), MappingProxyType(entries))


def _projection(entry, now):
    diff = now - datetime.fromisoformat(entry["anchor_at"])
    microseconds = (diff.days * 86400 + diff.seconds) * 1000000 + diff.microseconds
    hours = Decimal(microseconds) / Decimal(3600000000)
    return decay_emotion(entry["anchor"], entry["baseline"], hours, entry["half_life"])


class ConditionLedger(TurnLedger):
    """Call only from trusted, already authorized domain code; never LLM output."""

    def _active(self, cursor, now):
        mode = read_mode(cursor, *self._keys[:2], lock=True)
        if mode.name != "advanced":
            raise Conflict("simple mode pauses condition")
        if now < mode.advanced_since:
            raise Conflict("condition time predates mode resume")
        self._read(cursor, lock=True)
        return mode

    def _stored(self, cursor):
        cursor.execute(f"SELECT revision,mode_epoch,as_of,indicators::text FROM ce5_condition WHERE {_KEYS}",
                       self._keys)
        prior = cursor.fetchone()
        if prior is None:
            raise NotFound()
        return (*prior[:3], json.loads(prior[3]))

    def available(self):
        """Older signed migration profiles have no condition storage."""
        with self._transaction() as cursor:
            cursor.execute("SELECT to_regclass('ce5_condition') IS NOT NULL")
            return bool(cursor.fetchone()[0])

    def snapshot_condition(self):
        """Read the last committed condition, even while paused; never ticks."""
        with self._transaction() as cursor:
            self._read(cursor)
            return _row(*self._stored(cursor))

    def initialize_condition(self, indicators, *, now):
        now = _utc(now)
        if type(indicators) is not dict or not 1 <= len(indicators) <= 64:
            raise ValueError("invalid indicator configuration")
        payload = {}
        for key, cfg in indicators.items():
            if type(cfg) is not Indicator:
                raise ValueError("indicator configuration required")
            payload[_key(key)] = {"value": str(cfg.value), "anchor": str(cfg.value),
                                  "baseline": str(cfg.baseline), "half_life": str(cfg.half_life_hours),
                                  "anchor_at": now.isoformat()}
        with self._transaction() as cursor:
            mode = self._active(cursor, now)
            cursor.execute("""INSERT INTO ce5_condition
                (brand_id,character_id,scope_digest,mode_epoch,as_of,indicators)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING""",
                (*self._keys, mode.epoch, now, json.dumps(payload)))
            if cursor.rowcount != 1:
                raise Conflict("condition already initialized")
            return _row(0, mode.epoch, now, payload)

    def advance_condition(self, *, expected_revision, now, impulses=None):
        """Advance UTC decay, with optional explicitly trusted bounded impulses."""
        now = _utc(now)
        expected = _revision(expected_revision)
        if impulses is None:
            impulses = {}
        if type(impulses) is not dict or len(impulses) > 64:
            raise ValueError("invalid impulses")
        updates = {_key(key): _number(value, Decimal(-100), Decimal(100)) for key, value in impulses.items()}
        with self._transaction() as cursor:
            mode = self._active(cursor, now)
            revision, epoch, prior_at, entries = self._stored(cursor)
            if revision != expected or now < _utc(prior_at):
                raise Conflict("stale condition revision or clock")
            if updates.keys() - entries.keys():
                raise ValueError("unknown indicator")
            if epoch == mode.epoch and now == prior_at and not updates:
                return _row(revision, epoch, prior_at, entries)
            for key, entry in entries.items():
                if epoch != mode.epoch:
                    # Rebase from the last persisted value, never from paused time.
                    entry.update(anchor=entry["value"], anchor_at=max(_utc(prior_at),
                                 _utc(mode.advanced_since)).isoformat())
                value = _projection(entry, now)
                if key in updates:
                    changed = max(Decimal(0), min(Decimal(100), Decimal(value) + updates[key]))
                    value = str(changed)
                    entry.update(anchor=value, anchor_at=now.isoformat())
                entry["value"] = value
            cursor.execute(f"""UPDATE ce5_condition SET revision=%s,mode_epoch=%s,as_of=%s,indicators=%s::jsonb
                WHERE {_KEYS} AND revision=%s""",
                (revision + 1, mode.epoch, now, json.dumps(entries), *self._keys, revision))
            if cursor.rowcount != 1:
                raise Conflict("stale condition revision")
            return _row(revision + 1, mode.epoch, now, entries)

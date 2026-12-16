"""Private, explicitly owner-controlled goals. No inference and no autonomous actions."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re

from .ce5_postgres import TurnLedger, _revision
from .modes import read_mode
from .store import Conflict, NotFound

_KEYS = "brand_id=%s AND character_id=%s AND scope_digest=%s"
_COLUMNS = "goal_id,revision,title,horizon,priority,deadline,progress,status"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def _identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError("invalid goal identifier")
    return value


def _percent(value):
    if type(value) is not int or not 0 <= value <= 100:
        raise ValueError("invalid goal percentage")
    return value


def _utc(value):
    if value is None:
        return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("goal deadline requires an aware datetime")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Goal:
    goal_id: str
    revision: int
    title: str
    horizon: str
    priority: int
    deadline: datetime | None
    progress: int
    status: str


def _goal(row):
    if row is None:
        raise NotFound()
    return Goal(*row[:5], _utc(row[5]), *row[6:])


class GoalLedger(TurnLedger):
    """Call after verifying scoped owner authority; never wire in model output."""

    def _active(self, cursor):
        if read_mode(cursor, *self._keys[:2], lock=True).name != "advanced":
            raise Conflict("simple mode pauses goals")
        self._read(cursor, lock=True)

    def available(self):
        with self._transaction() as cursor:
            cursor.execute("SELECT to_regclass('ce5_goal') IS NOT NULL")
            return bool(cursor.fetchone()[0])

    def read_goal(self, goal_id):
        with self._transaction() as cursor:
            self._read(cursor)
            cursor.execute(f"SELECT {_COLUMNS} FROM ce5_goal WHERE {_KEYS} AND goal_id=%s",
                           (*self._keys, _identifier(goal_id)))
            return _goal(cursor.fetchone())

    def list_goals(self):
        with self._transaction() as cursor:
            self._read(cursor)
            cursor.execute(f"""SELECT {_COLUMNS} FROM ce5_goal WHERE {_KEYS}
                            ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END,
                            priority DESC,deadline ASC NULLS LAST,goal_id""", self._keys)
            return tuple(_goal(row) for row in cursor.fetchall())

    def create_goal(self, goal_id, *, title, horizon, priority, deadline=None):
        goal_id, priority, deadline = _identifier(goal_id), _percent(priority), _utc(deadline)
        if (type(title) is not str or not 1 <= len(title.strip()) <= 160 or not title.isprintable()
                or horizon not in ("short", "long")):
            raise ValueError("invalid goal definition")
        with self._transaction() as cursor:
            self._active(cursor)
            cursor.execute(f"""INSERT INTO ce5_goal
                (brand_id,character_id,scope_digest,goal_id,title,horizon,priority,deadline)
                SELECT %s,%s,%s,%s,%s,%s,%s,%s WHERE
                    (SELECT count(*) FROM ce5_goal WHERE {_KEYS}) < 128
                ON CONFLICT DO NOTHING RETURNING {_COLUMNS}""",
                (*self._keys, goal_id, title.strip(), horizon, priority, deadline, *self._keys))
            row = cursor.fetchone()
            if row is None:
                raise Conflict("goal already exists or scoped goal limit reached")
            return _goal(row)

    def advance_goal(self, goal_id, *, expected_revision, progress, status, priority=None):
        goal_id, expected, progress = _identifier(goal_id), _revision(expected_revision), _percent(progress)
        if priority is not None:
            _percent(priority)
        if status not in ("active", "completed", "abandoned") or (status == "completed") != (progress == 100):
            raise ValueError("invalid goal progress/status")
        with self._transaction() as cursor:
            self._active(cursor)
            cursor.execute(f"SELECT {_COLUMNS} FROM ce5_goal WHERE {_KEYS} AND goal_id=%s",
                           (*self._keys, goal_id))
            before = _goal(cursor.fetchone())
            if before.revision != expected or progress < before.progress:
                raise Conflict("stale revision or decreasing goal progress")
            priority = before.priority if priority is None else priority
            if (progress, status, priority) == (before.progress, before.status, before.priority):
                return before
            if before.status != "active":
                raise Conflict("terminal goal is immutable")
            cursor.execute(f"""UPDATE ce5_goal SET revision=revision+1,progress=%s,status=%s,priority=%s
                WHERE {_KEYS} AND goal_id=%s AND revision=%s RETURNING {_COLUMNS}""",
                (progress, status, priority, *self._keys, goal_id, expected))
            row = cursor.fetchone()
            if row is None:
                raise Conflict("stale goal revision")
            return _goal(row)

"""Transactionally isolated demo instances and event receipts."""

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from .domain import apply_event


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
NUM = re.compile(r"[+-]?(?:[0-9]{1,6}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})")
MAX_EVENTS = 500
MAX_INSTANCES = 100


class Store:
    def __init__(self, path, clock=None):
        self.path = path
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with self.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS instance (
                id TEXT PRIMARY KEY, ref TEXT NOT NULL, rev INTEGER NOT NULL,
                state TEXT NOT NULL, day TEXT, spent TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS receipt (
                instance_id TEXT NOT NULL REFERENCES instance(id), event_id TEXT NOT NULL,
                rev INTEGER NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
                item TEXT NOT NULL, PRIMARY KEY(instance_id,event_id), UNIQUE(instance_id,rev))""")

    @contextmanager
    def tx(self, write=True):
        c = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        finally:
            c.close()

    @staticmethod
    def row(c, instance_id):
        result = c.execute("SELECT * FROM instance WHERE id=?", (instance_id,)).fetchone()
        if result is None:
            raise NotFound()
        return result

    @staticmethod
    def payload(c, row, rev, state):
        events = c.execute("SELECT item FROM receipt WHERE instance_id=? AND rev<=? ORDER BY rev",
                           (row["id"], rev))
        return dict(id=row["id"], character_ref=row["ref"], revision=rev,
                    state=json.loads(state), events=[json.loads(i[0]) for i in events])

    def create(self, ref, state):
        if not isinstance(ref, str) or not KEY.fullmatch(ref):
            raise ValueError("invalid character_ref")
        instance_id = uuid.uuid4().hex
        state = json.dumps(state, allow_nan=False)
        with self.tx() as c:
            if c.execute("SELECT COUNT(*) FROM instance").fetchone()[0] >= MAX_INSTANCES:
                raise Conflict("instance_limit")
            c.execute("INSERT INTO instance VALUES (?,?,0,?,NULL,?)", (instance_id, ref, state, "{}"))
            return self.payload(c, self.row(c, instance_id), 0, state)

    def get(self, instance_id):
        with self.tx(False) as c:
            row = self.row(c, instance_id)
            return self.payload(c, row, row["rev"], row["state"])

    def event(self, instance_id, body):
        keys = ("event_id", "expected_revision", "trait", "delta")
        if type(body) is not dict or set(body) != set(keys):
            raise ValueError("invalid event fields")
        eid, rev, trait, delta = (body[k] for k in keys)
        if (any(not isinstance(s, str) or not KEY.fullmatch(s) for s in (eid, trait))
                or type(rev) is not int or not 0 <= rev <= MAX_EVENTS
                or not isinstance(delta, str) or not NUM.fullmatch(delta)):
            raise ValueError("invalid event values")
        n = Decimal(delta)
        normalized = format(n.normalize() if n else Decimal(0), "f")
        canonical = json.dumps([rev, trait, normalized], separators=(",", ":"))
        with self.tx() as c:
            row = self.row(c, instance_id)
            old = c.execute("SELECT * FROM receipt WHERE instance_id=? AND event_id=?",
                            (instance_id, eid)).fetchone()
            if old:
                if old["payload"] != canonical:
                    raise Conflict("event_id_conflict")
                return self.payload(c, row, old["rev"], old["state"])
            if rev != row["rev"]:
                raise Conflict("revision_conflict")
            if rev >= MAX_EVENTS:
                raise Conflict("event_limit")
            today = self.clock().astimezone(timezone.utc).date().isoformat()
            day = max(today, row["day"] or today)
            spent = json.loads(row["spent"]) if row["day"] == day else {}
            state, changes, spent = apply_event(json.loads(row["state"]),
                                                dict(trait=trait, delta=normalized), spent=spent)
            state = json.dumps(state, allow_nan=False)
            item = json.dumps(dict(event_id=eid, revision=rev + 1, changes=changes), allow_nan=False)
            c.execute("UPDATE instance SET rev=?, state=?, day=?, spent=? WHERE id=?",
                      (rev + 1, state, day, json.dumps(spent, allow_nan=False), instance_id))
            c.execute("INSERT INTO receipt VALUES (?,?,?,?,?,?)",
                      (instance_id, eid, rev + 1, canonical, state, item))
            return self.payload(c, row, rev + 1, state)

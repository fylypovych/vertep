"""One authoritative mode for the whole Character Engine, outside interlocutor state."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .dbapi import transaction
from .store import Conflict

MODE_ROUTE = "/mode"
MODES = frozenset({"simple", "advanced"})


@dataclass(frozen=True, slots=True)
class Mode:
    name: str = "simple"
    epoch: int = 0
    advanced_since: datetime | None = None


def read_mode(cursor, *, lock=False) -> Mode:
    # FOR SHARE keeps concurrent character work parallel while blocking a mode change.
    cursor.execute("SELECT mode,epoch,advanced_since FROM ce6_engine_mode"
                   + (" FOR SHARE" if lock else ""))
    row = cursor.fetchone()
    return Mode(*row) if row is not None else Mode()


class EngineMode:
    def __init__(self, connect):
        self._connect = connect

    def current(self) -> Mode:
        with transaction(self._connect) as cursor:
            return read_mode(cursor)

    def set(self, name: str, *, expected_epoch: int) -> Mode:
        """Trusted owner/admin caller only; never inferred from chat or LLM output."""
        if type(name) is not str or name not in MODES or type(expected_epoch) is not int or expected_epoch < 0:
            raise ValueError("invalid mode change")
        with transaction(self._connect) as cursor:
            cursor.execute("SELECT mode,epoch,advanced_since FROM ce6_engine_mode FOR UPDATE")
            row = cursor.fetchone()
            if row is None:
                raise Conflict("mode_missing")
            mode = Mode(*row)
            if mode.epoch != expected_epoch:
                raise Conflict("mode_changed")
            if mode.name == name:
                return mode
            cursor.execute("""UPDATE ce6_engine_mode SET mode=%s,epoch=epoch+1,
                              advanced_since=CASE WHEN %s='advanced' THEN clock_timestamp() ELSE NULL END
                              RETURNING mode,epoch,advanced_since""", (name, name))
            return Mode(*cursor.fetchone())

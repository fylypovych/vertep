"""One authoritative mode per brand/character, outside interlocutor state."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

from .dbapi import transaction
from .store import Conflict, NotFound

_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
MODE_ROUTE = re.compile(rf"/modes/({_ID})/({_ID})")
MODES = frozenset({"simple", "advanced"})


@dataclass(frozen=True, slots=True)
class Mode:
    name: str = "simple"
    epoch: int = 0
    advanced_since: datetime | None = None


def _validate(brand, character):
    if any(type(value) is not str or not re.fullmatch(_ID, value) for value in (brand, character)):
        raise ValueError("invalid mode scope")


def read_mode(cursor, brand: str, character: str, *, lock=False) -> Mode:
    _validate(brand, character)
    if lock:
        cursor.execute("""INSERT INTO ce6_character_mode(brand_id,character_id) VALUES (%s,%s)
                          ON CONFLICT DO NOTHING""", (brand, character))
    cursor.execute("""SELECT mode,epoch,advanced_since FROM ce6_character_mode
                      WHERE brand_id=%s AND character_id=%s""" + (" FOR UPDATE" if lock else ""),
                   (brand, character))
    row = cursor.fetchone()
    return Mode(*row) if row is not None else Mode()


class CharacterModes:
    def __init__(self, connect):
        self._connect = connect

    def current(self, brand: str, character: str) -> Mode:
        with transaction(self._connect) as cursor:
            return read_mode(cursor, brand, character)

    def set(self, brand: str, character: str, name: str, *, expected_epoch: int) -> Mode:
        """Trusted owner/admin caller only; never inferred from chat or LLM output."""
        _validate(brand, character)
        if type(name) is not str or name not in MODES or type(expected_epoch) is not int or expected_epoch < 0:
            raise ValueError("invalid mode change")
        with transaction(self._connect) as cursor:
            cursor.execute("SELECT 1 FROM ce5_snapshot WHERE brand_id=%s AND character_id=%s LIMIT 1",
                           (brand, character))
            if cursor.fetchone() is None:
                raise NotFound()
            mode = read_mode(cursor, brand, character, lock=True)
            if mode.epoch != expected_epoch:
                raise Conflict("mode_changed")
            if mode.name == name:
                return mode
            cursor.execute("""UPDATE ce6_character_mode SET mode=%s,epoch=epoch+1,
                              advanced_since=CASE WHEN %s='advanced' THEN clock_timestamp() ELSE NULL END
                              WHERE brand_id=%s AND character_id=%s
                              RETURNING mode,epoch,advanced_since""", (name, name, brand, character))
            return Mode(*cursor.fetchone())

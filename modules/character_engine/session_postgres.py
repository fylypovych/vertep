"""Private history storage for a verified consumer; no bot credentials or routes."""
import re

from .sessions import (
    HistoryEntry, HistoryPage, MAX_HISTORY_ROWS, MAX_PAGE_SIZE, SessionError,
    _identifier, _message, _scope,
)


class PostgresSessionHistory:
    """Intended history, not a workflow log. Keep the module schema private."""

    def __init__(self, connect):
        self._connect = connect

    def bind_inbound(self, principal, character_id, context_id, *, delivery_digest):
        """Pin a source delivery to its first authorized character/context."""
        scope = _scope(principal, character_id, context_id)
        if type(delivery_digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", delivery_digest):
            raise SessionError("invalid delivery digest")
        with self._connect() as conn:
            if conn.autocommit:
                raise SessionError("transactional history connection required")
            conn.execute("""INSERT INTO ce6_conversation_scope(scope_digest) VALUES (%s)
                            ON CONFLICT DO NOTHING""", (scope,))
            conn.execute("""INSERT INTO ce6_conversation_delivery(delivery_digest,scope_digest)
                            VALUES (%s,%s) ON CONFLICT DO NOTHING""", (delivery_digest, scope))
            found = conn.execute("""SELECT scope_digest FROM ce6_conversation_delivery
                                    WHERE delivery_digest=%s""", (delivery_digest,)).fetchone()
            return found is not None and found[0] == scope

    def history(self, principal, character_id, context_id, *, after=0, limit=20):
        scope = _scope(principal, character_id, context_id)
        if (type(after) is not int or not 0 <= after <= MAX_HISTORY_ROWS
                or type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE):
            raise SessionError("invalid history page")
        with self._connect() as conn:
            rows = conn.execute("""SELECT sequence,speaker,body FROM ce6_conversation_message
                                    WHERE scope_digest=%s AND sequence>%s
                                    ORDER BY sequence LIMIT %s""", (scope, after, limit + 1)).fetchall()
        entries = tuple(HistoryEntry(*r) for r in rows[:limit])
        return HistoryPage(entries, entries[-1].sequence if len(rows) > limit else None)

    def append_interlocutor(self, principal, character_id, context_id, *, delivery_id, text):
        return self._append(principal, character_id, context_id, "interlocutor", delivery_id, text)

    def append_committed_reply(self, principal, character_id, context_id, *, operation_id, text):
        # Trusted caller only, after validating and committing a turn.
        return self._append(principal, character_id, context_id, "character", operation_id, text)

    def _append(self, principal, character_id, context_id, speaker, delivery_id, text):
        scope = _scope(principal, character_id, context_id)
        delivery, body = _identifier(delivery_id), _message(text)
        with self._connect() as conn:
            if conn.autocommit:
                raise SessionError("transactional history connection required")
            conn.execute("""INSERT INTO ce6_conversation_scope(scope_digest) VALUES (%s)
                            ON CONFLICT DO NOTHING""", (scope,))
            sequence, = conn.execute("""SELECT next_sequence FROM ce6_conversation_scope
                                         WHERE scope_digest=%s FOR UPDATE""", (scope,)).fetchone()
            existing = conn.execute("""SELECT sequence,speaker,body FROM ce6_conversation_message
                                        WHERE scope_digest=%s AND speaker=%s AND delivery_id=%s""",
                                    (scope, speaker, delivery)).fetchone()
            if existing is not None:
                if existing[2] != body:
                    raise SessionError("history delivery conflicts with an existing receipt")
                return HistoryEntry(*existing)
            if sequence > MAX_HISTORY_ROWS:
                raise SessionError("history capacity reached")
            conn.execute("""INSERT INTO ce6_conversation_message(scope_digest,sequence,speaker,delivery_id,body)
                            VALUES (%s,%s,%s,%s,%s)""", (scope, sequence, speaker, delivery, body))
            conn.execute("""UPDATE ce6_conversation_scope SET next_sequence=next_sequence+1
                            WHERE scope_digest=%s""", (scope,))
        return HistoryEntry(sequence, speaker, body)

from concurrent.futures import ThreadPoolExecutor

import pytest

from modules.character_engine import sessions


def principal(brand="brand-a", actor="user-a", character="char-a", context="space-a"):
    return sessions.VerifiedInterlocutor(brand, actor, frozenset({(character, context)}))


def read(store, actor, character="char-a", context="space-a", **kwargs):
    return store.history(actor, character, context, **kwargs)


def test_histories_are_separate_along_every_verified_dimension():
    store = sessions.MemorySessionHistory()
    one = principal()
    own = store.append_interlocutor(one, "char-a", "space-a", delivery_id="1", text="private")
    for actor, char, context in [
        (principal(brand="brand-b"), "char-a", "space-a"),
        (principal(actor="user-b"), "char-a", "space-a"),
        (principal(character="char-b"), "char-b", "space-a"),
        (principal(context="space-b"), "char-a", "space-b"),
    ]:
        assert read(store, actor, char, context).entries == ()
        other = store.append_interlocutor(actor, char, context, delivery_id="1", text="different")
        assert other.sequence == 1
        assert read(store, actor, char, context).entries == (other,)
    assert read(store, one).entries == (own,)


def test_unverified_or_revoked_principal_cannot_read_or_write():
    store = sessions.MemorySessionHistory()
    revoked = sessions.VerifiedInterlocutor("brand-a", "user-a", frozenset())
    for invalid in [revoked, {"brand_id": "brand-a", "interlocutor_id": "user-a"}]:
        with pytest.raises(sessions.SessionError):
            read(store, invalid)
        with pytest.raises(sessions.SessionError):
            store.append_interlocutor(invalid, "char-a", "space-a", delivery_id="1", text="no")
    with pytest.raises(sessions.SessionError):
        read(store, principal(), context="not-granted")


def test_atomic_receipt_pagination_and_bounded_content(monkeypatch):
    store = sessions.MemorySessionHistory()
    one = principal()

    def deliver(_):
        return store.append_interlocutor(one, "char-a", "space-a", delivery_id="same", text="hello")

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert {entry.sequence for entry in pool.map(deliver, range(16))} == {1}
    with pytest.raises(sessions.SessionError):
        store.append_interlocutor(one, "char-a", "space-a", delivery_id="same", text="changed")
    reply = store.append_committed_reply(one, "char-a", "space-a", operation_id="same", text="reply")
    first = read(store, one, limit=1)
    assert first.next_after == 1 and first.entries[0].speaker == "interlocutor"
    assert read(store, one, after=first.next_after).entries == (reply,)
    assert reply.speaker == "character"
    with pytest.raises(sessions.SessionError):
        read(store, one, after=True)
    with pytest.raises(sessions.SessionError):
        store.append_interlocutor(one, "char-a", "space-a", delivery_id="new", text="ї" * 2049)
    monkeypatch.setattr(sessions, "MAX_HISTORY_ROWS", 2)
    assert deliver(0) == first.entries[0]
    with pytest.raises(sessions.SessionError):
        store.append_interlocutor(one, "char-a", "space-a", delivery_id="new", text="new")

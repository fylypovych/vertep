"""Offline boundary contract for the manual reflection command (#539)."""

from dataclasses import replace
from datetime import datetime, timezone
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest

from modules.character_engine import telegram_bot
from modules.character_engine.memory import Dataset, Memory, SourceRef
from modules.character_engine.modes import Mode
from modules.character_engine.telegram_text import Reply


@pytest.fixture
def reflection_bot(monkeypatch):
    stamp = int(time.time()) - 1
    instant = datetime.fromtimestamp(stamp, timezone.utc)
    selection = telegram_bot.Selection(
        "fixture-brand", "fixture-character", "fixture-chat", "fixture-instance",
        "fixture-peer", "fixture-model", 3,
    )
    scope = selection.scope()
    record = Memory("fixture-id", scope, "episodic", "interactive",
                    (SourceRef("fixture-source", "1"),), instant, instant)
    state = SimpleNamespace(mode=Mode("advanced", 5, instant), selected=selection,
                            revision=4, loads=[], grants=[], calls=[], bound=set())
    transport_grant = "fixture-local-memory-grant"

    def read(brand, character, supplied_scope, *, through, now, grant):
        assert (brand, character, supplied_scope) == (selection.brand, selection.character, scope)
        assert through == stamp
        assert now.utcoffset() == instant.utcoffset()
        assert grant == transport_grant
        state.loads.append(through)
        return Dataset(scope, (record,), lambda _: "synthetic local memory")

    def snapshot(*args, **kwargs):
        assert kwargs["scope"] == scope
        assert (kwargs["brand_id"], kwargs["character_id"]) == (selection.brand, selection.character)
        return SimpleNamespace(snapshot=lambda: SimpleNamespace(policy_revision=state.revision))

    def bind(peer, character, context, *, delivery_digest):
        assert (peer.interlocutor_id, character, context) == (selection.peer, selection.character, selection.context)
        if delivery_digest in state.bound:
            return False
        state.bound.add(delivery_digest)
        return True

    def change_nothing():
        return None

    state.change_during_runner = change_nothing

    def fake_runner(key, *, connect, modes, resolve_live_grant, read_dataset, question,
                    digest_key, core_origin, module_token):
        assert key.scope == scope
        assert (key.brand_id, key.character_id) == (selection.brand, selection.character)
        assert key.operation_id in state.bound
        assert question.strip()
        assert core_origin == "https://fixture.invalid"
        assert digest_key == b"fixture-digest" and module_token == b"fixture-module-token"
        assert resolve_live_grant(replace(key, operation_id="unrelated-operation")) is None
        captured = resolve_live_grant(key)
        assert captured.allowed_evidence == frozenset({record.memory_id})
        assert (captured.model_id, captured.policy_revision) == (selection.model, 4)
        assert read_dataset().records == (record,)
        state.calls.append(key.operation_id)
        state.change_during_runner()
        state.grants.append(resolve_live_grant(key))
        return "synthetic reflection"

    fake_reflection = ModuleType("modules.character_engine.reflection")
    fake_reflection.run_private_reflection = fake_runner
    monkeypatch.setitem(sys.modules, fake_reflection.__name__, fake_reflection)
    monkeypatch.setattr(telegram_bot, "SupportLedger", snapshot)
    bot = telegram_bot.CharacterTextBot(
        connect=object(), bot_scope="fixture-bot",
        digest_key=b"fixture-digest", module_token=b"fixture-module-token",
        core_origin="https://fixture.invalid",
        modes=SimpleNamespace(current=lambda brand, character: state.mode),
        memory=SimpleNamespace(reflection_dataset=read),
    )
    bot._directory = SimpleNamespace(current=lambda sender: state.selected if sender == 101 else None)
    bot._history = SimpleNamespace(bind_inbound=bind)

    def send(text="/reflect", *, chat_type="private", sender=101):
        return bot.handle({"update_id": 1100, "message": {
            "message_id": 78, "date": stamp, "text": text,
            "chat": {"id": sender, "type": chat_type}, "from": {"id": sender, "is_bot": False},
        }}, memory_grant=transport_grant)

    return state, send


def test_private_reflect_pins_current_evidence_and_routes_reply_once(reflection_bot):
    state, send = reflection_bot
    assert send() == Reply(101, 78, "synthetic reflection")
    assert send() is None
    assert len(state.calls) == 1
    assert len(state.loads) == 2  # initial evidence and a re-read through the same grant


def test_simple_mode_never_reads_or_dispatches_reflection(reflection_bot):
    state, send = reflection_bot
    state.mode = Mode()
    reply = send()
    assert reply is not None and "розширеному режимі" in reply.text
    assert not state.loads and not state.calls and not state.bound


@pytest.mark.parametrize("event", [
    {"text": "/reflect other-chat"}, {"chat_type": "group"}, {"sender": 102},
])
def test_reflection_requires_exact_authorized_private_command(reflection_bot, event):
    state, send = reflection_bot
    assert send(**event) is None
    assert not state.loads and not state.calls and not state.bound


@pytest.mark.parametrize("changed", ["mode", "directory", "policy"])
def test_stale_reflection_grant_withholds_inflight_result(reflection_bot, changed):
    state, send = reflection_bot

    def revoke():
        if changed == "mode":
            state.mode = replace(state.mode, epoch=state.mode.epoch + 2)
        elif changed == "directory":
            state.selected = replace(state.selected, context="other-chat")
        else:
            state.revision += 1

    state.change_during_runner = revoke
    assert send() is None
    assert len(state.calls) == 1 and state.grants == [None]

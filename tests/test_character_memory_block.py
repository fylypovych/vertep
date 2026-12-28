"""Character card "Memory" block backend (owner decision 18.12): acquired memory, chunk items, auto canon."""
from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from core import knowledge_context
from tests.test_character_knowledge_506 import _mod_call, knowledge_env  # noqa: F401
from tests.test_characters_module import api, complete_profile  # noqa: F401
from tests.module_postgres import module_postgres  # noqa: F401

BRAND = "brand-a"
Q = f"?brand_id={BRAND}"
MOD = {"role": "moderator", "brands": BRAND, "user": "mod-a"}


def _hero(env, name="hero-a"):
    status, _ = _mod_call(env, "POST", f"/characters{Q}", body=complete_profile(name, "Герой"))
    assert status == 201


def _acquire(rows):
    from modules.characters import characters_logic as cl
    for item_id, body, stamp in rows:
        cl.execute(
            "INSERT INTO character_conversation_memory (character_id,owner_brand_id,conversation_digest,item_id,body,occurred_at) "
            "VALUES ('hero-a',%s,%s,%s,%s,%s::timestamptz)", (BRAND, "a" * 64, item_id, body, stamp))


def _source(env, rights="owned"):
    status, src = _mod_call(env, "POST", f"/characters/hero-a/knowledge/sources{Q}", **MOD, body={
        "title": "Книга", "source_type": "text", "origin": "synthetic://x", "rights_status": rights,
        "license_info": "own", "data_base64": base64.b64encode("текст".encode()).decode()})
    assert status == 201, src
    return src["source_id"]


def test_acquired_list_forget_and_canon(knowledge_env):
    env = knowledge_env
    _hero(env)
    a, b, c = "1" * 64, "2" * 64, "3" * 64
    _acquire([(a, "старе", "2026-01-01T00:00:00Z"), (b, "нове " * 30, "2026-02-01T00:00:00Z"),
              (c, "відкликане", "2026-03-01T00:00:00Z")])
    base = "/characters/hero-a/memory/acquired"
    assert _mod_call(env, "POST", f"{base}/{c}/forget{Q}", **MOD)[1] == {"forgotten": True}
    assert _mod_call(env, "POST", f"{base}/{c}/forget{Q}", **MOD)[0] == 404

    status, rows = _mod_call(env, "GET", f"{base}{Q}", **MOD)
    assert status == 200 and [r["item_id"] for r in rows] == [b, a]
    assert set(rows[0]) == {"item_id", "body", "occurred_at"} and rows[0]["occurred_at"].startswith("2026-02-01")
    # other brand / moderator of another brand cannot see or touch it
    assert _mod_call(env, "GET", f"{base}?brand_id=other", role="moderator", brands="other")[0] == 403
    assert _mod_call(env, "POST", f"{base}/{a}/forget{Q}", role="moderator", brands="other")[0] == 403
    assert _mod_call(env, "GET", f"{base}{Q}", role="moderator", brands="other")[0] == 403

    status, item = _mod_call(env, "POST", f"{base}/{b}/canon{Q}", **MOD, body={})
    assert status == 201 and item["layer"] == "canon" and item["status"] == "draft"
    assert item["title"] == ("нове " * 30)[:80].strip() and item["provenance"]["acquired_item_id"] == b
    status, item = _mod_call(env, "POST", f"{base}/{a}/canon{Q}", **MOD, body={"title": "Мій заголовок"})
    assert item["title"] == "Мій заголовок"
    assert _mod_call(env, "POST", f"{base}/{c}/canon{Q}", **MOD, body={})[0] == 404
    # acquired record stays after the transfer
    assert len(_mod_call(env, "GET", f"{base}{Q}", **MOD)[1]) == 2
    # the draft canon can be approved by the brand moderator
    status, approved = _mod_call(env, "POST", f"/characters/hero-a/knowledge/items/{item['item_id']}/approve{Q}", **MOD, body={})
    assert status == 200 and approved["status"] == "approved"


def test_publish_items_is_opt_in_and_idempotent(knowledge_env):
    env = knowledge_env
    _hero(env)
    source_id = _source(env)
    path = f"/characters/hero-a/knowledge/sources/{source_id}/chunks{Q}"
    chunks = [{"content": "Перший.", "page_number": 1, "section_title": "Розділ"}, {"content": "Другий."}]
    status, out = _mod_call(env, "POST", path, **MOD, body={"chunks": chunks})
    assert status == 201 and out["items_created"] == 0
    items = f"/characters/hero-a/knowledge/items{Q}&layer=knowledge"
    assert _mod_call(env, "GET", items, **MOD)[1] == []
    for _ in range(2):  # re-delivery must not duplicate
        out = _mod_call(env, "POST", path, **MOD, body={"chunks": chunks, "publish_items": True})[1]
        assert out["items_created"] == 2
    got = _mod_call(env, "GET", items, **MOD)[1]
    assert sorted(i["title"] for i in got) == ["Книга — фрагмент 2", "Розділ"]
    assert all(i["status"] == "approved" and i["source_id"] == source_id for i in got)
    # an injection-flagged delivery publishes nothing
    out = _mod_call(env, "POST", path, **MOD, body={"chunks": [{"content": "x", "injection_flagged": True}],
                                                    "publish_items": True})[1]
    assert out["items_created"] == 0 and _mod_call(env, "GET", items, **MOD)[1] == []


def test_source_uploaded_as_canon_makes_drafts_and_keeps_decisions(knowledge_env):
    env = knowledge_env
    _hero(env)
    sources = f"/characters/hero-a/knowledge/sources{Q}"
    book = {"title": "Книга", "content": "Канонічна книга", "rights_status": "licensed"}
    source = _mod_call(env, "POST", sources, **MOD, body=book)[1]
    chunks = {"chunks": [{"content": "Перший."}, {"content": "Другий."}, {"content": "Третій."}], "publish_items": True}
    path = f"/characters/hero-a/knowledge/sources/{source['source_id']}/chunks{Q}"
    items = f"/characters/hero-a/knowledge/items{Q}&layer="

    # "licensed" alone stays reference knowledge; the same file uploaded again as canon moves there.
    assert _mod_call(env, "POST", path, **MOD, body=chunks)[1]["items_created"] == 3
    assert _mod_call(env, "GET", items + "canon", **MOD)[1] == []
    again = _mod_call(env, "POST", sources, **MOD, body={**book, "metadata": {"canon": True}})[1]
    assert again["source_id"] == source["source_id"]
    assert _mod_call(env, "POST", path, **MOD, body=chunks)[1]["items_created"] == 3
    assert _mod_call(env, "GET", items + "knowledge", **MOD)[1] == []
    canon = _mod_call(env, "GET", items + "canon", **MOD)[1]
    assert [i["content"] for i in canon] == ["Перший.", "Другий.", "Третій."]
    assert {i["status"] for i in canon} == {"draft"}

    base = "/characters/hero-a/knowledge/items/"
    assert _mod_call(env, "POST", f"{base}{canon[0]['item_id']}/approve{Q}", **MOD, body={})[1]["status"] == "approved"
    assert _mod_call(env, "POST", f"{base}{canon[1]['item_id']}/reject{Q}", **MOD, body={"reason": "ні"})[0] == 200
    assert _mod_call(env, "POST", path, **MOD, body=chunks)[1]["items_created"] == 1  # only the undecided one
    canon = _mod_call(env, "GET", items + "canon", **MOD)[1]
    assert {i["content"]: i["status"] for i in canon} == {"Перший.": "approved", "Другий.": "blocked", "Третій.": "draft"}


def test_auto_approve_only_from_core_and_idempotent(knowledge_env):
    env = knowledge_env
    _hero(env)
    body = {"layer": "canon", "title": "Ролик", "content": "Тема", "job_id": "job-1", "auto_approve": "published_job"}
    path = f"/characters/hero-a/knowledge/items{Q}"
    status, item = _mod_call(env, "POST", path, **MOD, body=body)
    assert status == 201 and item["status"] == "draft"
    status, item = _mod_call(env, "POST", path, caller="core", role="", brands="", body={**body, "job_id": "job-2"})
    assert status == 201 and item["status"] == "approved" and item["approved_by"] == "auto:published_job"
    again = _mod_call(env, "POST", path, caller="core", role="", brands="", body={**body, "job_id": "job-2"})[1]
    assert again["item_id"] == item["item_id"]
    canon = _mod_call(env, "GET", f"/characters/hero-a/knowledge/items{Q}&layer=canon", **MOD)[1]
    assert sorted(i["job_id"] for i in canon) == ["job-1", "job-2"]


def _job(**extra):
    base = dict(job_id="j1", character_id="hero-a", brand_id="b1", topic="Самогон з персиків",
                script={"title": "Персикова", "description": "Опис", "voiceover": "x" * 3000})
    return SimpleNamespace(**{**base, **extra})


def test_record_published_canon_payload_and_failures():
    with patch.object(knowledge_context, "call_module", return_value=(201, {})) as call:
        knowledge_context.record_published_canon(_job())
    args, kwargs = call.call_args
    assert args[:3] == ("characters", "POST", "/characters/hero-a/knowledge/items")
    assert kwargs["params"] == {"brand_id": "b1"}
    sent = kwargs["json_body"]
    assert (sent["layer"], sent["job_id"], sent["auto_approve"], sent["title"]) == ("canon", "j1", "published_job", "Персикова")
    assert sent["content"].startswith("Тема: Самогон з персиків") and len(sent["content"]) <= 1500
    with patch.object(knowledge_context, "call_module") as call:
        knowledge_context.record_published_canon(_job(character_id=None))
    call.assert_not_called()
    for error in (httpx.ConnectError("down"), ValueError("route"), RuntimeError("boom")):
        with patch.object(knowledge_context, "call_module", side_effect=error):
            knowledge_context.record_published_canon(_job())  # must not raise

from datetime import datetime, timedelta, timezone
from threading import RLock
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import security
from core.api import auth, production_board as board
from core.models import Job, JobStatus


URL = "/api/production/task-board"


def job(name, topic, brand, status=JobStatus.NEW, task=None):
    return Job(job_id=name, topic=topic, character_id="character", priority=1, status=status,
               created_at="2026-01-01T10:00:00+00:00", brand_id=brand, active_task_id=task)


@pytest.fixture
def harness(monkeypatch):
    app = FastAPI()
    app.add_middleware(auth.AdminAuthMiddleware)
    app.include_router(board.router)
    monkeypatch.setattr(auth, "is_configured", lambda: True)
    monkeypatch.setattr(auth, "configured_user", lambda: ("owner", {}))
    monkeypatch.setattr(auth, "_authenticate_user", lambda name, password: (
        {"owner": "admin", "alice": "moderator", "bob": "moderator"}.get(name)
        if password == "fixture-only" else None))
    monkeypatch.setattr(security, "_load_all_users",
                        lambda: {"alice": {"brands": ["brand-a"]}, "bob": {"brands": ["brand-b"]}})
    monkeypatch.setattr(board, "registered_nodes", lambda: [])
    fake = SimpleNamespace(jobs={}, lock=RLock(), workers=[])
    fake.load_workers = lambda: fake.workers
    monkeypatch.setattr(board, "store", fake)
    return TestClient(app), fake


def read(client, user="owner", **params):
    return client.get(URL, auth=(user, "fixture-only"), params=params)


def lanes(response):
    return {row["id"]: row for row in response.json()["lanes"]}


def test_enum_maps_exactly_and_terminals_do_not_treat_ready_as_published():
    assert len(board.STATUS_LANE) == sum(map(len, board.LANE_STATES.values())) == 36
    assert set(board.STATUS_LANE) == {s.value for s in JobStatus}
    assert [len(row) for row in board.LANE_STATES.values()] == [12, 8, 10, 2, 4]
    assert board.STATUS_LANE["READY"] == "planned"
    assert board.STATUS_LANE["STORYBOARD_REJECTED"] == "decision"
    assert board.STATUS_LANE["CANCELLED"] == "terminal"


def test_real_middleware_authorizes_before_totals_search_filter_and_worker_join(harness):
    client, store = harness
    a = job("A", "Спільний заголовок", "brand-a", JobStatus.SCRIPT_GENERATING, "a-task")
    b = job("B", "Прихований матеріал", "brand-b", JobStatus.SCRIPT_GENERATING, "b-task")
    store.jobs = {"A": a, "B": b}
    now = datetime.now(timezone.utc).isoformat()
    store.workers = [
        {"node_name": "work-a", "status": "BUSY", "current_job": "A", "current_task": "a-task", "last_seen": now},
        {"node_name": "work-b", "status": "BUSY", "current_job": "B", "current_task": "b-task", "last_seen": now},
        {"node_name": "wrong-job", "status": "BUSY", "current_job": "B", "current_task": "a-task", "last_seen": now},
    ]
    assert client.get(URL).status_code == 401
    assert read(client, "alice", brand_id="brand-b").status_code == 403
    reply = read(client, "alice", status="SCRIPT_GENERATING")
    assert reply.headers["Cache-Control"] == "private, no-store"
    assert reply.json()["brand_ids"] == ["brand-a"]
    assert lanes(reply)["active"]["total"] == 1
    assert lanes(reply)["active"]["cards"][0]["worker"] == {"node_name": "work-a"}
    assert "work-b" not in reply.text and "wrong-job" not in reply.text and "Прихований" not in reply.text
    assert lanes(read(client, "alice", q="Прихований"))["active"]["total"] == 0
    assert lanes(read(client, "bob", q="прихованИЙ"))["active"]["total"] == 1
    assert lanes(read(client))["active"]["total"] == 2


def test_stale_mismatched_completed_and_ambiguous_workers_never_report_progress(harness):
    client, store = harness
    moment = datetime.now(timezone.utc)
    a = job("A", "Завдання", "brand-a", JobStatus.ASSET_GENERATION, "a-task")
    a.active_task_ids["one"] = "completed"
    a.completed_task_ids = ["completed"]
    store.jobs = {"A": a}
    def worker(name, task="a-task", timestamp=moment):
        return {"node_name": name, "status": "BUSY", "current_job": "A", "current_task": task,
                "last_seen": timestamp.isoformat()}
    store.workers = [worker("stale", timestamp=moment - timedelta(hours=1)),
                     worker("mismatch", "not-current"), worker("done", "completed")]
    card = lanes(read(client, "alice"))["active"]["cards"][0]
    assert card["worker"] is None
    assert "progress" not in card and "task_id" not in card
    store.workers.extend([worker("first"), worker("second")])
    assert lanes(read(client, "alice"))["active"]["cards"][0]["worker"] is None


def test_stable_page_tie_break_and_unknown_not_counted_in_five_lanes(harness):
    client, store = harness
    unknown = job("future", "Новий тип", "brand-a").model_copy(update={"status": "FUTURE_STATE"})
    store.jobs = {value.job_id: value for value in [job("A", "один", "brand-a"), unknown,
                                                    job("C", "два", "brand-a"), job("D", "три", "brand-a")]}
    first = read(client, "alice", limit=1)
    assert lanes(first)["planned"]["total"] == 3
    assert [card["job_id"] for card in lanes(first)["planned"]["cards"]] == ["D"]
    assert [card["job_id"] for card in lanes(read(client, "alice", limit=1, offset=1))["planned"]["cards"]] == ["C"]
    assert first.json()["unknown"]["total"] == 1
    assert first.json()["unknown"]["cards"][0]["status"] == "FUTURE_STATE"
    assert sum(value["total"] for value in lanes(first).values()) == 3
    assert [route.methods for route in board.router.routes] == [{"GET"}]

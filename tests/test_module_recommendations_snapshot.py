"""#553 AC5: the recommendations snapshot survives between API requests (a new ModuleSources each)."""

import threading
import time
from types import SimpleNamespace

from core.module.sources import ModuleSources, parse_source


def test_snapshot_is_shared_by_new_instances_and_reset_by_a_new_pin(tmp_path, monkeypatch):
    lifecycle = SimpleNamespace(root=tmp_path, records=lambda: {})
    calls = []
    monkeypatch.setattr(ModuleSources, "recommendations", lambda self, records=None: calls.append(1) or [{"module_id": "notes"}])
    first = ModuleSources(lifecycle).recommendations_snapshot(refresh=True)
    assert first["recommendations"] == [{"module_id": "notes"}] and not first["refreshing"]
    cached = ModuleSources(lifecycle).recommendations_snapshot()  # another request: served from the cache
    assert cached["recommendations"] == [{"module_id": "notes"}] and not cached["stale"] and len(calls) == 1
    ModuleSources(lifecycle)._save_pin("notes", parse_source("https://registry.example/index.json"), "0.0.0.1", "demo")
    ModuleSources(lifecycle).recommendations_snapshot()  # out of date: a background refresh starts
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(calls) == 2

def test_completed_install_and_rollback_invalidate_pending_old_snapshot(tmp_path, monkeypatch):
    version = "0.0.4.18"
    old_started = threading.Event()
    finish_old = threading.Event()
    lifecycle = SimpleNamespace(
        root=tmp_path, records=lambda: {"monitoring": {"version": version, "state": "ACTIVE"}},
    )
    sources = ModuleSources(lifecycle)
    hold = False

    def recommendations(self, records=None):
        installed = records["monitoring"]["version"]
        if hold and installed == "0.0.4.18":
            old_started.set()
            assert finish_old.wait(5)
        return [{"module_id": "monitoring", "current": installed,
                 "available": "0.0.4.19" if installed == "0.0.4.18" else None}]

    monkeypatch.setattr(ModuleSources, "recommendations", recommendations)
    assert sources.recommendations_snapshot(refresh=True)["recommendations"][0]["available"] == "0.0.4.19"
    hold = True
    sources._snapshot_state()["checked_at"] = None
    sources.recommendations_snapshot()
    try:
        assert old_started.wait(5)
        version = "0.0.4.19"
        during = sources.recommendations_snapshot()
        assert during["recommendations"] == [] and during["stale"] and during["refreshing"]
    finally:
        finish_old.set()

    deadline = time.monotonic() + 5
    while sources._snapshot_state()["refreshing"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sources._snapshot_state()["checked_at"] is None  # discarded obsolete in-flight scan
    fresh = sources.recommendations_snapshot(refresh=True)
    assert fresh["recommendations"] == [{"module_id": "monitoring", "current": "0.0.4.19", "available": None}]
    assert not fresh["stale"] and not fresh["refreshing"]

    hold = False
    version = "0.0.4.18"  # genuine rollback, despite the plan's prior DONE
    restored = sources.recommendations_snapshot(refresh=True)
    assert restored["recommendations"][0]["available"] == "0.0.4.19"


def test_a_cut_download_is_a_source_error_and_not_a_crash_of_the_scan(monkeypatch):
    import http.client

    import pytest

    from core.module import sources

    class Cut:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            raise http.client.IncompleteRead(b"half")

    monkeypatch.setattr(sources.urllib.request, "urlopen", lambda *args, **kwargs: Cut())
    with pytest.raises(sources.SourceError, match="closed the connection"):
        sources.SourceResolver().fetch("https://api.github.com/repos/acme/notes/releases")


def test_stalled_scan_finishes_with_reason_and_discards_late_offer(tmp_path, monkeypatch):
    from core.module import sources as source_module

    lifecycle = SimpleNamespace(root=tmp_path, records=lambda: {"storyboard": {"version": "0.0.4.20", "state": "ACTIVE"}})
    sources = ModuleSources(lifecycle)
    monkeypatch.setattr(ModuleSources, "pin", lambda self, module_id: {"source": {"type": "github", "location": "fylypovych/vertep"}})
    started, finish, done = threading.Event(), threading.Event(), threading.Event()

    def blocked_scan(self, records=None):
        started.set()
        assert finish.wait(5)
        done.set()
        return [{"module_id": "storyboard", "available": "0.0.4.21"}]

    monkeypatch.setattr(ModuleSources, "recommendations", blocked_scan)
    try:
        initial = sources.recommendations_snapshot(refresh=True, background=True)
        assert initial["refreshing"] and started.wait(5)
        sources._snapshot_state()["started_at"] -= source_module.RECOMMENDATION_SCAN_SECONDS + 3
        expired = sources.recommendations_snapshot()
        assert not expired["refreshing"] and not expired["stale"]
        item, = expired["recommendations"]
        assert item["module_id"] == "storyboard" and not item["recommended"]
        assert "ліміт часу" in item["reasons"][0]
    finally:
        finish.set()
        assert done.wait(5)
    assert sources.recommendations_snapshot()["recommendations"] == expired["recommendations"]


def test_shared_source_failure_is_not_repeated_for_every_installed_module(tmp_path, monkeypatch):
    from core.module.sources import SourceResolver

    ids = ("character_engine", "storyboard")
    records = {module_id: {"version": "0.0.0.1", "state": "ACTIVE"} for module_id in ids}
    lifecycle = SimpleNamespace(root=tmp_path, records=lambda: records)
    monkeypatch.setattr(ModuleSources, "pin", lambda self, module_id: {"source": {"type": "github", "location": "fylypovych/vertep"}})
    calls = []

    def fetch(url):
        calls.append(url)
        raise TimeoutError("simulated unreachable source")

    snapshot = ModuleSources(lifecycle, SourceResolver(fetch)).recommendations_snapshot(refresh=True)
    assert calls == ["https://api.github.com/repos/fylypovych/vertep/releases?per_page=100"]
    assert not snapshot["refreshing"] and not snapshot["stale"]
    assert [row["module_id"] for row in snapshot["recommendations"]] == list(ids)
    assert all(row["risk"] == "unknown" and "unreachable source" in row["reasons"][0]
               for row in snapshot["recommendations"])


def test_slow_package_does_not_hide_other_verified_offers(tmp_path, monkeypatch):
    from core.module import sources as source_module

    records = {name: {"version": "0.0.0.1", "state": "ACTIVE", "package": {}}
               for name in ("early", "storyboard")}
    lifecycle = SimpleNamespace(root=tmp_path, records=lambda: records,
                                _manifest=lambda record: SimpleNamespace(kind="app"),
                                verify=lambda package: None)
    sources = ModuleSources(lifecycle)
    monkeypatch.setattr(sources, "pin", lambda module_id: {"source": {"type": "github", "location": "acme/notes"}})
    monkeypatch.setattr(source_module, "RECOMMENDATION_SCAN_SECONDS", 0.1)
    monkeypatch.setattr(source_module, "access_profile", lambda manifest: "minimal")
    monkeypatch.setattr(sources.resolver, "releases", lambda *args, **kwargs: [{"version": "0.0.0.2", "stable": True}])
    finish = threading.Event()

    def fetch(module_id, target, **kwargs):
        if module_id == "early":
            assert finish.wait(5)
        return target, b"{}", {"module_id": module_id}

    monkeypatch.setattr(sources, "_fetch_release", fetch)
    monkeypatch.setattr(source_module, "assess", lambda package, *args, **kwargs: {
        "module_id": package["module_id"], "checks": [], "ok": True, "profile": "minimal", "warnings": []})
    try:
        by_module = {item["module_id"]: item for item in sources.recommendations()}
        assert not by_module["early"]["recommended"]
        assert by_module["storyboard"]["recommended"] and by_module["storyboard"]["available"] == "0.0.0.2"
    finally:
        finish.set()

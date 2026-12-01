"""Legacy OAuth API compatibility and absence of global credentials in Settings."""
import json
import time

from tests.test_media_browser_e2e import core, browser, expect
from tests.test_publisher_oauth_state import oauth
from core.first_run import ensure_secret_store, _write_encrypted_secrets


def test_publisher_test_reconnect_scope_error_and_secret_redaction(core, browser, oauth, tmp_path):
    page = browser["page"]
    page.goto(core["url"] + "/settings?tab=publishing")
    panel = page.get_by_test_id("settings-publishing")
    expect(panel.get_by_test_id("publishing-public-url")).to_be_visible()
    expect(panel.get_by_test_id("publishing-credentials")).to_have_count(0)
    expect(panel.get_by_test_id("publisher-reconnect-youtube")).to_have_count(0)
    states = []

    def reconnect():
        response = core["api"].post("/api/settings/publisher/youtube/reconnect", json={})
        data = response.json()
        assert response.status_code == 200
        states.append(data)
        return data
    data = reconnect()
    assert data["reconnected"] and data["ready"]
    assert ensure_secret_store()["youtube_access_token"]
    oauth["scope"] = "unrelated.scope"
    data = reconnect()
    assert data["reconnected"] and not data["ready"] and data["missing_scopes"]
    oauth["fail"] = True
    stored = ensure_secret_store()
    stored["publisher_oauth"]["YOUTUBE_ACCESS_TOKEN"]["expires_at"] = time.time() - 1
    _write_encrypted_secrets(stored)
    data = reconnect()
    assert not data["reconnected"] and not data["ready"]
    visible = page.content() + json.dumps(states)
    for value in ["synthetic-access-", "synthetic-refresh", "synthetic-client-secret"]:
        assert value not in visible
    assert oauth["calls"]
    page.screenshot(path=str(tmp_path / "publisher-oauth.png"), full_page=True)
    (tmp_path / "publisher-oauth-evidence.json").write_text(json.dumps({"api": states, "oauth_calls": oauth["calls"]}))

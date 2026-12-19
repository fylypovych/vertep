from copy import deepcopy

import pytest

from core import photo_post_meta as meta


APP_ID = "900123"
APP_TOKEN = "meta-test-app-token"
CHANNEL_TOKEN = "meta-test-channel-token"
PAGE = "123456"
INSTAGRAM = "987654"
NOW = 1_800_000_000
_REAL_GRAPH_GET = meta._graph_get


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    for prefix in ("PHOTO_POST_META_FACEBOOK", "PHOTO_POST_META_INSTAGRAM", "PHOTO_POST_META"):
        monkeypatch.delenv(f"{prefix}_APP_ID", raising=False)
        monkeypatch.delenv(f"{prefix}_APP_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("PHOTO_POST_META_APP_ID", APP_ID)
    monkeypatch.setenv("PHOTO_POST_META_APP_ACCESS_TOKEN", APP_TOKEN)
    monkeypatch.setattr(meta, "_now", lambda: NOW)
    monkeypatch.setattr(meta, "_graph_get", lambda *args, **kwargs: pytest.fail("unexpected network transport"))


def grants(platform):
    scopes = {
        "facebook": [("pages_read_engagement", PAGE), ("pages_manage_posts", PAGE)],
        "instagram": [("pages_read_engagement", PAGE), ("instagram_content_publish", INSTAGRAM), ("instagram_basic", INSTAGRAM)],
    }[platform]
    return {
        "data": {
            "app_id": APP_ID, "type": "PAGE", "profile_id": PAGE, "is_valid": True, "expires_at": NOW + 60,
            "data_access_expires_at": NOW + 60,
            "scopes": [scope for scope, _ in scopes],
            "granular_scopes": [{"scope": scope, "target_ids": [target]} for scope, target in scopes],
        }
    }


@pytest.mark.parametrize(("platform", "target"), [("facebook", PAGE), ("instagram", INSTAGRAM)])
def test_exact_target_verification_only_reads_same_app_meta_debug_token(platform, target):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return grants(platform)

    assert meta.meta_photo_verifier_configured(platform)
    assert meta.verify_photo_channel(platform, target, CHANNEL_TOKEN, get=get)
    assert calls == [("https://graph.facebook.com/v21.0/debug_token", {
        "params": {"input_token": CHANNEL_TOKEN},
        "headers": {"Authorization": f"Bearer {APP_TOKEN}", "Accept": "application/json"},
        "timeout": 5,
    })]


@pytest.mark.parametrize("changes", [
    {"is_valid": False}, {"is_valid": 1}, {"app_id": "111"}, {"type": "USER"}, {"profile_id": INSTAGRAM},
    {"expires_at": NOW}, {"expires_at": NOW - 1}, {"expires_at": 0}, {"expires_at": None}, {"expires_at": str(NOW + 60)},
    {"data_access_expires_at": NOW - 1}, {"data_access_expires_at": True}, {"scopes": ["pages_read_engagement"]},
    {"scopes": ["pages_manage_posts"]}, {"granular_scopes": None},
    {"granular_scopes": [{"scope": "pages_manage_posts"}]},
    {"granular_scopes": [{"scope": "pages_manage_posts", "target_ids": [INSTAGRAM]}]},
    {"granular_scopes": [{"scope": "pages_manage_posts", "target_ids": [PAGE]},
                         {"scope": "pages_read_engagement", "target_ids": [INSTAGRAM]}]},
    {"granular_scopes": [{"scope": "pages_manage_posts", "target_ids": [PAGE]},
                         {"scope": "pages_manage_posts", "target_ids": [INSTAGRAM]}]},
])
def test_does_not_infer_facebook_permission_from_presence_of_token_or_global_scope(changes):
    payload = grants("facebook")
    payload["data"].update(changes)
    assert not meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN, get=lambda *a, **k: payload)


@pytest.mark.parametrize("target", [PAGE, "999"])
def test_instagram_page_grant_is_not_an_instagram_account_grant(target):
    assert not meta.verify_photo_channel("instagram", target, CHANNEL_TOKEN,
                                         get=lambda *a, **k: grants("instagram"))


def test_instagram_publishing_scope_scoped_only_to_a_page_is_not_ready():
    payload = deepcopy(grants("instagram"))
    payload["data"]["granular_scopes"][1]["target_ids"] = [PAGE]
    assert not meta.verify_photo_channel("instagram", INSTAGRAM, CHANNEL_TOKEN, get=lambda *a, **k: payload)


def test_partial_per_platform_settings_never_fall_back_to_shared_config(monkeypatch):
    monkeypatch.setenv("PHOTO_POST_META_FACEBOOK_APP_ID", "7788")
    assert not meta.meta_photo_verifier_configured("facebook")
    assert meta.meta_photo_verifier_configured("instagram")
    assert not meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN)
    monkeypatch.setenv("PHOTO_POST_META_FACEBOOK_APP_ACCESS_TOKEN", "another-meta-app-token")
    payload = grants("facebook")
    payload["data"]["app_id"] = "7788"

    def get(url, *, headers, **options):
        assert headers["Authorization"] == "Bearer another-meta-app-token"
        return payload

    assert meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN, get=get)


def test_bad_unconfigured_or_nonexact_requests_never_touch_transport(monkeypatch):
    for platform, target, token in (
        ("threads", PAGE, CHANNEL_TOKEN),
        ("facebook", "１２３", CHANNEL_TOKEN),
        ("facebook", "../../", CHANNEL_TOKEN),
        ("facebook", PAGE, ""),
        ("facebook", PAGE, "secret\r\nInjected: true"),
        ("facebook", PAGE, APP_TOKEN),
    ):
        assert not meta.verify_photo_channel(platform, target, token)
    monkeypatch.delenv("PHOTO_POST_META_APP_ACCESS_TOKEN")
    assert not meta.meta_photo_verifier_configured()
    assert not meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN)


@pytest.mark.parametrize("body", [None, False, [], {"error": {}}, {"data": []}])
def test_bad_response_is_not_an_authorization(body):
    assert not meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN, get=lambda *a, **k: body)


def test_transport_errors_are_not_logged_or_treated_as_ready(caplog):
    def get(*args, **kwargs):
        raise RuntimeError(f"transport echoed both secrets: {APP_TOKEN} {CHANNEL_TOKEN}")

    assert not meta.verify_photo_channel("facebook", PAGE, CHANNEL_TOKEN, get=get)
    assert APP_TOKEN not in caplog.text
    assert CHANNEL_TOKEN not in caplog.text


def test_default_transport_pins_get_disables_proxy_and_refuses_redirects(monkeypatch, configured):
    from io import BytesIO
    from urllib.request import ProxyHandler

    class Response(BytesIO):
        status = 200

    class Opener:
        def open(self, request, *, timeout):
            assert request.get_method() == "GET"
            assert request.full_url == "https://graph.facebook.com/v21.0/debug_token?input_token=test%2Fa%26b"
            assert request.get_header("Authorization") == "Bearer sample-app-access"
            assert timeout == 5
            return Response(b'{"data": {}}')

    def make_opener(proxy, redirect):
        assert isinstance(proxy, ProxyHandler) and proxy.proxies == {}
        assert redirect.redirect_request(None, None, 308, "", None, "https://unrelated.test/") is None
        return Opener()

    # Import the real implementation temporarily without restoring any network.
    monkeypatch.setattr(meta, "build_opener", make_opener)
    assert _REAL_GRAPH_GET(
        "https://graph.facebook.com/v21.0/debug_token", params={"input_token": "test/a&b"},
        headers={"Authorization": "Bearer sample-app-access"}, timeout=5,
    ) == {"data": {}}


def test_verifier_accepts_core_only_token_file_but_not_ambiguous_sources(monkeypatch, tmp_path):
    from core import photo_post_meta

    monkeypatch.setenv("PHOTO_POST_META_FACEBOOK_APP_ID", "789")
    monkeypatch.delenv("PHOTO_POST_META_FACEBOOK_APP_ACCESS_TOKEN", raising=False)
    secret = tmp_path / "app-token"
    secret.write_text("fixture-app-token\n")
    monkeypatch.setenv("PHOTO_POST_META_FACEBOOK_APP_ACCESS_TOKEN_FILE", str(secret))
    assert photo_post_meta.meta_photo_verifier_configured("facebook")
    monkeypatch.setenv("PHOTO_POST_META_FACEBOOK_APP_ACCESS_TOKEN", "also-configured")
    assert not photo_post_meta.meta_photo_verifier_configured("facebook")

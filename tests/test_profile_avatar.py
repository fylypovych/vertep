import json
from io import BytesIO

from PIL import Image

from test_session_revocation_556 import _api, _login, _session_cookies, env


def _png(color):
    data = BytesIO()
    Image.new("RGB", (192, 180), color).save(data, "PNG")
    return data.getvalue()


def _client(app, username, password):
    cookies, headers = _session_cookies(_login(app, username, password))
    return _api(app, cookies, headers)


def test_persisted_admin_and_moderator_own_avatars(env):
    from core.first_run import password_hash

    app = env["app"]
    installation = env["config"] / "installation.json"
    config = json.loads(installation.read_text())
    config["administrator"] = {"username": "root", "password_hash": password_hash("root-password-1234"),
                               "display_name": "Root fixture"}
    installation.write_text(json.dumps(config))
    admin = _client(app, "root", "root-password-1234")
    assert admin.post("/api/settings/users", json={
        "user": "person", "role": "moderator", "brands": ["brand-a"], "password": "own-password-1234",
    }).status_code == 200
    user = _client(app, "person", "own-password-1234")
    path = "/api/session/profile/avatar"
    assert user.get(path).status_code == 404
    assert admin.put(path, content=_png("red"), headers={"Content-Type": "image/png"}).status_code == 204
    assert user.put(path, content=_png("blue"), headers={"Content-Type": "image/png"}).status_code == 204
    first = user.get(path)
    assert first.headers["cache-control"] == "private, no-store"
    with Image.open(BytesIO(first.content)) as normalized:
        assert normalized.size == (160, 150)
        assert normalized.getpixel((0, 0)) == (0, 0, 255, 255)
    assert user.put(path, content=_png("green"), headers={"Content-Type": "image/png"}).status_code == 204
    assert user.put(path, content=b"not an image", headers={"Content-Type": "image/png"}).status_code == 422
    reloaded = _client(app, "person", "own-password-1234").get(path)
    with Image.open(BytesIO(reloaded.content)) as normalized:
        assert normalized.getpixel((0, 0)) == (0, 128, 0, 255)
    with Image.open(BytesIO(admin.get(path).content)) as normalized:
        assert normalized.getpixel((0, 0)) == (255, 0, 0, 255)
    assert admin.get("/api/session").json()["display_name"] == "Root fixture"

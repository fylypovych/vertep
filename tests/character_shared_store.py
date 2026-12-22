"""Test bridge from module HTTP client to CORE's ASGI app in in-process tests."""
from core import shared_storage
from core.module import character_files as files


def bind_shared_store(api, monkeypatch, tmp_path, *, token=None, module=None):
    from modules.characters import characters_logic as cl
    from types import SimpleNamespace
    root = tmp_path / "share"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(shared_storage, "SHARE_ROOT", root)
    original = cl._core

    def request(method, path, body=None):
        if not path.startswith("/api/modules/self/character-files/"):
            return original(method, path, body)
        with monkeypatch.context() as scoped:
            if module is not None:
                caller = SimpleNamespace(module_id="characters", manifest=SimpleNamespace(permissions=["characters.files"]))
                scoped.setattr(files.gateway, "_caller_module", lambda *_: caller)
                scoped.setattr(files.gateway, "call_module", lambda *_a, **_kw: (200, module.get_character(_a[2].split("/")[-1])))
            response = api.request(method, path, json=body, headers={"x-vertep-module-token": token or "test-module-token"})
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(cl, "_core", request)
    return root

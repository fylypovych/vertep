"""A selected character is not an entitlement to fetch a profile or context."""

from __future__ import annotations

import builtins
from pathlib import Path
import socket
import urllib.request

import pytest

from modules.character_engine.characters_gateway import CharactersGateway, CharactersUnavailable


@pytest.mark.parametrize(("character_id", "brand_id"), [
    ("synthetic-character-1", "synthetic-brand-1"),
    ("synthetic-character-1", "synthetic-brand-2"),
    ("synthetic-character-1", ""),
    ("", "synthetic-brand-1"),
])
def test_lookup_returns_only_unavailable_without_network_or_local_read(monkeypatch, character_id, brand_id):
    def forbidden(*args, **kwargs):
        pytest.fail("a request without verified Characters scope must not perform I/O")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(socket, "getaddrinfo", forbidden)
        patch.setattr(urllib.request, "urlopen", forbidden)
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(Path, "open", forbidden)
        with pytest.raises(CharactersUnavailable) as failure:
            CharactersGateway().read_context(character_id=character_id, brand_id=brand_id)

    assert failure.value.code == str(failure.value) == "characters_scope_unavailable"
    assert failure.value.__cause__ is None


def test_adapter_neither_accepts_supplied_identity_headers_nor_offers_publication():
    gateway = CharactersGateway()
    with pytest.raises(TypeError):
        gateway.read_context(character_id="synthetic", brand_id="synthetic", headers={})
    assert not hasattr(gateway, "write_context")
    with pytest.raises(TypeError):
        gateway.read_profile(character_id="synthetic", brand_id="synthetic")
    with pytest.raises(CharactersUnavailable):
        gateway.read_profile(character_id="synthetic", brand_id="synthetic", grant="unverified")

"""SMB access to /vertep_share (#573 AC5, owner decisions 04.12.2026).

SMB only; people sign in with their Web UI login and password. Administrators see permitted non-system share roots; a moderator sees only
registered ``library/`` folders of its brands (#651). CORE renders the files the samba container reads
from ``config/samba`` (mounted read-only there):

* ``settings.json`` - ``{"enabled": bool}``;
* ``smbpasswd`` - Samba passdb import file with the NT hash of each password;
* ``usermap`` - maps the Web UI login to the container's unix account;
* ``views`` - ``<unix> <path in the user's view> <path in /vertep_share>`` per line,
  ``<unix> . -`` for the administrator allowlist.

The NT hash exists only because SMB needs it. It is captured when the password is
known in clear (sign-in, change, set by an administrator), lives in a 0600 file
outside /vertep_share, and is dropped together with the account.
"""
from __future__ import annotations

import json
import os
import struct
import threading
import time
from pathlib import Path

SHARE_NAME = "vertep_share"
_FIRST_UID = 20000
_lock = threading.Lock()


def samba_root() -> Path:
    from .first_run import config_root
    return config_root() / "samba"


# shortcut: pure-Python MD4 because OpenSSL 3 ships it only in the legacy provider.
def _md4(data: bytes) -> bytes:
    def rotl(x, n):
        return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF
    message = data + b"\x80" + b"\x00" * ((55 - len(data)) % 64) + struct.pack("<Q", len(data) * 8)
    a, b, c, d = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    for offset in range(0, len(message), 64):
        x = struct.unpack("<16I", message[offset:offset + 64])
        aa, bb, cc, dd = a, b, c, d
        f = lambda x_, y, z: (x_ & y) | (~x_ & z)  # noqa: E731
        g = lambda x_, y, z: (x_ & y) | (x_ & z) | (y & z)  # noqa: E731
        h = lambda x_, y, z: x_ ^ y ^ z  # noqa: E731
        for i in range(16):
            k, s = i, (3, 7, 11, 19)[i % 4]
            a, b, c, d = d, rotl((a + f(b, c, d) + x[k]) & 0xFFFFFFFF, s), b, c
        for i in range(16):
            k, s = (i % 4) * 4 + i // 4, (3, 5, 9, 13)[i % 4]
            a, b, c, d = d, rotl((a + g(b, c, d) + x[k] + 0x5A827999) & 0xFFFFFFFF, s), b, c
        for i in range(16):
            k = (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15)[i]
            s = (3, 9, 11, 15)[i % 4]
            a, b, c, d = d, rotl((a + h(b, c, d) + x[k] + 0x6ED9EBA1) & 0xFFFFFFFF, s), b, c
        a, b, c, d = [(v + w) & 0xFFFFFFFF for v, w in zip((a, b, c, d), (aa, bb, cc, dd))]
    return struct.pack("<4I", a, b, c, d)


def nt_hash(password: str) -> str:
    return _md4(password.encode("utf-16-le")).hex().upper()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def _accounts() -> dict:
    try:
        data = json.loads((samba_root() / "accounts.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _render(accounts: dict) -> None:
    root = samba_root()
    _write(root / "accounts.json", json.dumps(accounts, ensure_ascii=False, indent=2))
    _write(root / "smbpasswd", "".join(
        # [UX]: normal account whose password never expires; LCT 0 would force a change.
        f"{item['unix']}:{item['uid']}:{'X' * 32}:{item['nt']}:[UX         ]:LCT-{item.get('changed', 1):08X}:\n"
        for item in accounts.values()))
    # Samba username map: ``unix = "Web UI login"`` lets logins with @ or capitals sign in.
    _write(root / "usermap", "".join(f'{item["unix"]} = "{login}"\n' for login, item in accounts.items()))
    _write(root / "views", "".join(_view_lines(login, item) for login, item in accounts.items()))


def _load_brand_folders() -> dict:
    try:
        data = json.loads((samba_root() / "brand-folders.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _folder_owners(folders: dict) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for brand, names in folders.items():
        if isinstance(names, list):
            for name in names:
                if isinstance(name, str):
                    owners.setdefault(name, set()).add(brand)
    return owners


def _brand_folders() -> dict:
    """Return only unambiguous ownership for read/authorization callers.

    Older releases could allocate the same suffixed folder twice. Preserve
    those records for administrator reconciliation, but expose the folder to
    neither moderator and never choose it for a new export (#643 AC6).
    """
    raw = _load_brand_folders()
    owners = _folder_owners(raw)
    return {brand: [name for name in names
                    if isinstance(name, str) and owners.get(name) == {brand}]
            for brand, names in raw.items() if isinstance(names, list)}


def _view_lines(login: str, item: dict) -> str:
    role = item.get("role", "moderator")
    if role == "admin":
        return f"{item['unix']} . -\n"
    from .security import user_brands
    folders = _brand_folders()
    brands = item.get("brands")
    if brands is None:  # Existing accounts predate explicit scope snapshots.
        brands = user_brands(login, role)
    lines = [f"{item['unix']} library -\n"]
    for brand in sorted(brands or ()):
        # Only folders the registry gave to this brand_id: a look-alike name of another
        # brand never lands in this view.
        lines += [f"{item['unix']} library/{name} library/{name}\n" for name in sorted(folders.get(brand, []))]
    return "".join(lines)


def claim_brand_folder(brand_id: str, name: str) -> str:
    """Give ``library/<name>`` to ``brand_id`` and return the folder name to use.

    A name another brand already owns gets a ``-<brand_id>`` suffix, so two brands
    with look-alike names never share a folder (and a moderator's view).
    """
    with _lock:
        # Keep the raw registry for allocation: ambiguous historical folders
        # must remain reserved, even though no moderator may see them.
        folders = _load_brand_folders()
        owners = _folder_owners(folders)
        candidate = name
        suffix = f"{name}-{brand_id}"
        number = 1
        while owners.get(candidate, {brand_id}) != {brand_id}:
            candidate = suffix if number == 1 else f"{suffix}-{number}"
            number += 1
        name = candidate
        if name in folders.get(brand_id, []):
            return name
        folders.setdefault(brand_id, []).append(name)
        _write(samba_root() / "brand-folders.json", json.dumps(folders, ensure_ascii=False, indent=2))
        accounts = _accounts()
        if accounts:
            _render(accounts)
        return name


def storage_brand_folder(brand_id: str) -> str:
    """Keep one stable directory for new job exports and module references.

    Prefer a previously registered name, so existing SMB rights stay intact.
    New brands use their stable ID rather than a mutable display name.
    """
    names = _brand_folders().get(brand_id, [])
    name = names[0] if names else claim_brand_folder(brand_id, brand_id)
    from core.file_store import parts
    if len(parts(name)) != 1:
        raise ValueError("Invalid registered brand folder")
    return name


def refresh_views() -> None:
    """Refresh only access views; startup never rewrites stored credentials."""
    with _lock:
        accounts = _accounts()
        path = samba_root() / "views"
        if accounts or path.exists():
            lines = []
            for login, item in accounts.items():
                if not isinstance(item, dict) or not item.get("unix"):
                    continue
                lines.append(_view_lines(login, item))
            _write(path, "".join(lines))


def remember_password(user: str, password: str, role: str = "admin") -> None:
    """Keep the SMB credential of ``user`` in step with its Web UI password."""
    if not user or not password or role not in {"admin", "moderator"}:
        return
    with _lock:
        accounts = _accounts()
        item = accounts.get(user)
        if item is None:
            uid = max([entry["uid"] for entry in accounts.values()] + [_FIRST_UID - 1]) + 1
            item = {"unix": f"vts{uid}", "uid": uid}
        digest = nt_hash(password)
        if item.get("nt") == digest and item.get("role") == role:
            return
        changed = int(time.time()) if item.get("nt") != digest else item.get("changed", int(time.time()))
        accounts[user] = {**item, "nt": digest, "changed": changed, "role": role}
        _render(accounts)


def update_role(user: str, role: str, *, brands: list[str] | None = None) -> None:
    with _lock:
        accounts = _accounts()
        if user not in accounts:
            return
        if role not in {"admin", "moderator"}:
            accounts.pop(user)
        else:
            accounts[user]["role"] = role
            if role == "moderator" and brands is not None:
                accounts[user]["brands"] = sorted(set(brands))
            else:
                accounts[user].pop("brands", None)
        _render(accounts)


def forget_user(user: str) -> None:
    with _lock:
        accounts = _accounts()
        if accounts.pop(user, None) is not None:
            _render(accounts)


def share_settings() -> dict:
    try:
        stored = json.loads((samba_root() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    return {"enabled": bool(stored.get("enabled", False)), "share": SHARE_NAME,
            "users": sorted(_accounts())}


def save_share_settings(payload: dict) -> dict:
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("Поле enabled має бути true або false")
    with _lock:
        _write(samba_root() / "settings.json", json.dumps({"enabled": enabled}))
    return share_settings()

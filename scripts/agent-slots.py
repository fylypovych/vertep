#!/usr/bin/env python3
"""Autonomous A/B recovery of the Update Agent (#514, VAR #509).

Two verified local slots hold the agent (``scripts/update-agent.py`` and the ``core``
package it imports): ``<root>/agent/slots/a`` and ``.../b``; ``<root>/agent/active``
names the active one. Bootstrap installs a new agent into the inactive slot and
switches; the switch is accepted only when the new slot passes its local readiness
check, otherwise the previous slot stays active. The Watchdog runs ``check``: a slot
that fails its own integrity or readiness check is replaced by the previous verified
slot. Everything is local: neither CORE nor its package cache is needed, and CORE
being unreachable is never a reason to reject a working slot.

  install --root R --source DIR --version V   copy into the inactive slot and verify it
  switch  --root R                            activate the inactive slot if it is ready
  check   --root R                            Watchdog: keep a ready slot active
  run     --root R -- AGENT-ARGS              run the agent from the active slot
  status  --root R
Stdlib only: it runs with the host's python3.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

SLOTS = ("a", "b")
PAYLOAD = ("scripts/update-agent.py", "core")
READY_TIMEOUT = float(os.getenv("VERTEP_AGENT_READY_TIMEOUT", "60"))
OWNERSHIP = "config/agent-slot-ownership.json"


def _base(root: Path) -> Path:
    return root / "agent"


def _safe_parents(root: Path, path: Path) -> None:
    if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(root)):
        raise RuntimeError("Unsafe symlink in agent storage path")


def _atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RuntimeError("Unsafe symlink in agent metadata")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        try:
            os.chmod(temporary, 0o600)
            json.dump(data, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            temporary.unlink(missing_ok=True)


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _installation(root: Path) -> dict:
    try:
        path = root / "config/removal-ownership.json"
        _safe_parents(root, path)
        if path.is_symlink():
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) and value.get("root") == str(root) else {}
    except (OSError, ValueError):
        return {}


def _ownership(root: Path) -> dict:
    identity = _installation(root).get("installation_id")
    path = root / OWNERSHIP
    _safe_parents(root, path)
    try:
        if path.is_symlink() or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
            raise ValueError("untrusted receipt")
        value = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(value, dict) and value.get("schema") == 1 and value.get("root") == str(root)
                and value.get("installation_id") == identity and isinstance(value.get("files"), dict)):
            return value
    except (OSError, ValueError):
        pass
    return {"schema": 1, "root": str(root), "installation_id": identity, "files": {}}


@contextmanager
def _ownership_lock(root: Path):
    # The receipt is written independently of Docker inventory and has its
    # own short lock so watchdog and slot installer cannot lose each other's entries.
    import fcntl
    path = root / "config/agent-slot-ownership.lock"
    _safe_parents(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _retain_unknown(path: Path) -> None:
    """Preserve unknown/modified content rather than overwriting it on replacement."""
    if not path.exists() and not path.is_symlink():
        return
    target = path.with_name(f".{path.name}.retained-{time.time_ns()}")
    path.replace(target)
    print(f"Agent storage: retained unverified content at {target}", file=sys.stderr)


def state(root: Path) -> dict:
    empty = {"active": None, "previous": None, "events": []}
    path = _base(root) / "active.json"
    try:
        _safe_parents(root, path)
        if path.is_symlink():
            return empty
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or any(value.get(key) not in (*SLOTS, None)
                                               for key in ("active", "previous", "staged")):
            return empty
        installation = _installation(root)
        identity = installation.get("installation_id")
        if ((value.get("installation_id") is not None and value.get("installation_id") != identity)
                or (installation.get("agent_slots_reset") and value.get("installation_id") != identity)):
            return empty
        expected = _ownership(root)["files"].get("agent/active.json")
        if expected is not None and expected != _fingerprint(path):
            return empty
        return value
    except (OSError, ValueError):
        return empty


def _save_state(root: Path, value: dict, event: str) -> dict:
    with _ownership_lock(root):
        ownership = _ownership(root)
        path = _base(root) / "active.json"
        _safe_parents(root, path)
        if (path.exists() or path.is_symlink()) and (
                path.is_symlink() or not path.is_file()
                or ownership["files"].get("agent/active.json") != _fingerprint(path)):
            _retain_unknown(path)
        value.setdefault("events", []).append({"at": time.time(), "event": event})
        value["events"] = value["events"][-50:]
        value["installation_id"] = ownership["installation_id"]
        _atomic(path, value)
        ownership["files"]["agent/active.json"] = _fingerprint(path)
        _atomic(root / OWNERSHIP, ownership)
    return value


def _register_slot(root: Path, slot: str) -> None:
    folder = _base(root) / "slots" / slot
    prefix = f"agent/slots/{slot}/"
    with _ownership_lock(root):
        value = _ownership(root)
        value["files"] = {name: fingerprint for name, fingerprint in value["files"].items()
                          if not name.startswith(prefix)}
        value["files"].update({prefix + name: fingerprint for name, fingerprint in _files(folder).items()})
        value["files"][prefix + "slot.json"] = _fingerprint(folder / "slot.json")
        _atomic(root / OWNERSHIP, value)


def _retire_slot(root: Path, folder: Path) -> None:
    """Replacement may remove only the previous positively identified payload."""
    if not folder.exists() and not folder.is_symlink():
        return
    prefix = folder.relative_to(root).as_posix() + "/"
    known = {name[len(prefix):]: expected for name, expected in _ownership(root)["files"].items()
             if name.startswith(prefix)}
    if not folder.is_dir() or folder.is_symlink() or not known:
        _retain_unknown(folder)
        return
    try:
        mounts = [Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4]))
                  for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError, IndexError) as error:
        raise RuntimeError("Cannot verify slot mount boundaries") from error
    if any(mount.is_relative_to(folder) for mount in mounts):
        raise RuntimeError("Mounted agent slot requires operator review")
    paths = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*")}
    expected_dirs = {parent.as_posix() for name in known for parent in Path(name).parents
                     if parent != Path(".")}
    # Extra files, empty foreign directories, links and modified payload are
    # carried intact into a distinct retained location, never deleted by name.
    files = {name for name, path in paths.items() if not path.is_dir() or path.is_symlink()}
    directories = set(paths) - files
    if (files != set(known) or not directories <= expected_dirs
            or any(paths[name].is_symlink() or not paths[name].is_file()
                   or _fingerprint(paths[name]) != known[name] for name in files)):
        _retain_unknown(folder)
        return
    for name in sorted(files):
        paths[name].unlink()
    for name in sorted(directories, key=lambda value: len(Path(value).parts), reverse=True):
        paths[name].rmdir()
    folder.rmdir()


def _files(folder: Path) -> dict[str, str]:
    result = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts and path.name != "slot.json":
            result[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def verify(root: Path, slot: str) -> dict:
    """Integrity of a slot: every file matches its recorded hash, nothing missing or added."""
    if slot not in SLOTS:
        return {"ok": False, "reason": "invalid slot name"}
    folder = _base(root) / "slots" / slot
    try:
        _safe_parents(root, folder / "slot.json")
        if (folder / "slot.json").is_symlink():
            return {"ok": False, "reason": "unsafe slot metadata"}
        meta = json.loads((folder / "slot.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "reason": "slot is not installed"}
    if _files(folder) != meta.get("files"):
        return {"ok": False, "reason": "slot files do not match their hashes", "version": meta.get("version")}
    return {"ok": True, "version": meta.get("version")}


def ready(root: Path, slot: str) -> dict:
    """Local readiness only: integrity + the agent's own self-test. CORE is not contacted."""
    integrity = verify(root, slot)
    if not integrity["ok"]:
        return integrity
    folder = _base(root) / "slots" / slot
    try:
        result = subprocess.run([sys.executable, "-I", "-B", str(folder / "scripts" / "update-agent.py"), "--self-test",
                                 "--root", str(root), "--state-dir", str(root / "config" / "update")],
                                capture_output=True, text=True, timeout=READY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "self-test timed out", "version": integrity["version"]}
    if result.returncode != 0:
        return {"ok": False, "reason": (result.stderr or result.stdout).strip()[-500:] or "self-test failed",
                "version": integrity["version"]}
    return {"ok": True, "version": integrity["version"]}


def install(root: Path, source: Path, version: str) -> dict:
    current = state(root)
    target = next(slot for slot in SLOTS if slot != current.get("active"))
    folder = _base(root) / "slots" / target
    _safe_parents(root, folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target}.staging-", dir=folder.parent))
    try:
        for item in PAYLOAD:
            origin = source / item
            if origin.is_dir():
                shutil.copytree(origin, staging / item, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif origin.is_file():
                (staging / item).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(origin, staging / item)
            else:
                raise SystemExit(f"Agent payload is missing {item}")
        _atomic(staging / "slot.json", {"version": version, "installed_at": time.time(), "files": _files(staging)})
        _retire_slot(root, folder)
        staging.replace(folder)
    finally:
        # Only the unique staging directory created above; never a pre-existing slot.
        if staging.is_dir():
            shutil.rmtree(staging)
    result = verify(root, target)
    if not result["ok"]:
        raise SystemExit(f"Installed slot {target} failed verification: {result['reason']}")
    _register_slot(root, target)
    _save_state(root, {**current, "staged": target}, f"installed {version} into slot {target}")
    return {"slot": target, "version": version}


def switch(root: Path) -> dict:
    current = state(root)
    target = current.get("staged") or next(slot for slot in SLOTS if slot != current.get("active"))
    check = ready(root, target)
    if not check["ok"]:
        _save_state(root, {**current, "staged": None}, f"slot {target} not ready, kept {current.get('active')}: {check['reason']}")
        return {"switched": False, "active": current.get("active"), "reason": check["reason"]}
    previous = current.get("active")
    _save_state(root, {**current, "active": target, "previous": previous, "staged": None},
                f"switched to slot {target} ({check['version']})")
    return {"switched": True, "active": target, "previous": previous, "version": check["version"]}


def watchdog_check(root: Path) -> dict:
    """Keep a ready slot active; a broken new slot gives way to the previous verified one."""
    current = state(root)
    active = current.get("active")
    if active is None:
        return {"ok": True, "active": None, "reason": "agent slots are not initialized"}
    check = ready(root, active)
    if check["ok"]:
        return {"ok": True, "active": active, "version": check["version"]}
    previous = current.get("previous") or next(slot for slot in SLOTS if slot != active)
    fallback = ready(root, previous)
    if not fallback["ok"]:
        _save_state(root, current, f"slot {active} failed ({check['reason']}); no ready slot to return to")
        return {"ok": False, "active": active, "reason": check["reason"]}
    _save_state(root, {**current, "active": previous, "previous": active},
                f"slot {active} failed ({check['reason']}); returned to slot {previous}")
    return {"ok": True, "active": previous, "reverted_from": active, "reason": check["reason"]}


def run(root: Path, agent_args: list[str]) -> int:
    """Run the agent from the active slot; without slots, from the runtime and seed slot a."""
    current = state(root)
    active = current.get("active")
    if active is None:
        if (root / "scripts" / "update-agent.py").is_file() and (root / "core").is_dir():
            version = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").exists() else "unknown"
            install(root, root, version)
            switch(root)
            active = state(root).get("active")
    # A runtime update (bootstrap or agent) brought a new agent: stage it in the other slot
    # before this run, so the first check after an update already uses it (an old agent
    # could misread the installation). It becomes active only after its own readiness
    # check; otherwise the working slot stays.
    _stage_runtime_agent(root)
    active = state(root).get("active") or active
    script = (_base(root) / "slots" / active / "scripts" / "update-agent.py") if active else root / "scripts" / "update-agent.py"
    # The slot holds only the agent code; the version and .env are those of the installation.
    code = subprocess.call([sys.executable, "-B", str(script), *agent_args], env={**os.environ, "VERTEP_ROOT": str(root)})
    # The run itself may have installed a newer runtime: stage its agent for the next run.
    _stage_runtime_agent(root)
    return code


def _stage_runtime_agent(root: Path) -> None:
    runtime_version = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").exists() else None
    active_version = verify(root, state(root).get("active") or "a").get("version")
    if runtime_version and active_version and runtime_version != active_version:
        install(root, root, runtime_version)
        switch(root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "switch", "check", "run", "status"):
        command = sub.add_parser(name)
        command.add_argument("--root", type=Path, required=True)
        if name == "install":
            command.add_argument("--source", type=Path, required=True)
            command.add_argument("--version", required=True)
        if name == "run":
            command.add_argument("agent_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command == "run":
        agent_args = [item for item in args.agent_args if item != "--"]
        raise SystemExit(run(root, agent_args))
    result = {"install": lambda: install(root, args.source.resolve(), args.version), "switch": lambda: switch(root),
              "check": lambda: watchdog_check(root),
              "status": lambda: {**state(root), "slots": {slot: verify(root, slot) for slot in SLOTS}}}[args.command]()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "check" and not result.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

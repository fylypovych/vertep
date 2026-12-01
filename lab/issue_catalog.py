"""Live catalog of open ``i``/``ir``/``var`` Issues from GitHub (#561).

GitHub is the only source: every read asks GitHub through the LAB token, nothing
is cached, so a new or closed Issue appears or disappears without a code change.
Without a token or with GitHub unreachable the answer is «GitHub недоступний»
and an empty list — never stale or invented data.

A real-test scenario is bound to an Issue by a marker in the Issue text, such as
the line ``rt::S01``; an Issue without a marker has no scenarios.
"""

from __future__ import annotations

import re

from .governance import GovernanceError, GitHubApiTransport, default_transport

KINDS = ("i", "ir", "var")
UNAVAILABLE = "GitHub недоступний"
# ri/rt are historical aliases of ir (AGENTS.md §4.2).
_TITLE = re.compile(r"^\s*(i|ir|ri|rt|var)\.(\d+\.\d+\.\d+\.\d+)(?:\s+(GPU|NOGPU)\b)?", re.IGNORECASE)
_MARKER = re.compile(r"\brt::(S\d+)\b")


def parse_issue(item: dict) -> dict | None:
    """One GitHub Issue as a catalog row, or None when it is not an i/ir/var Issue."""
    if not isinstance(item, dict) or "pull_request" in item:
        return None
    title = str(item.get("title") or "")
    match = _TITLE.match(title)
    if not match:
        return None
    kind = match.group(1).lower()
    kind = "ir" if kind in {"ri", "rt"} else kind
    scenarios = list(dict.fromkeys(_MARKER.findall(str(item.get("body") or ""))))
    return {"number": int(item["number"]), "kind": kind,
            "identifier": f"{kind}.{match.group(2)}", "title": title,
            "gpu": (match.group(3) or "").upper() if kind == "ir" else "",
            "scenarios": [f"rt::{scenario}" for scenario in scenarios],
            "url": str(item.get("html_url") or "")}


def fetch(transport=None, kinds=None) -> dict:
    """``{"available", "reason", "issues"}``; an unavailable GitHub yields no rows."""
    transport = transport if transport is not None else default_transport()
    wanted = set(kinds or KINDS)
    if not isinstance(transport, GitHubApiTransport):
        return {"available": False, "reason": f"{UNAVAILABLE}: токен або репозиторій LAB не налаштовано",
                "issues": []}
    issues: list[dict] = []
    try:
        for page in range(1, 51):
            data = transport._request("GET", f"/issues?state=open&per_page=100&page={page}")
            if not isinstance(data, list):
                raise GovernanceError("unexpected answer")
            issues.extend(row for row in map(parse_issue, data) if row and row["kind"] in wanted)
            if len(data) < 100:
                break
    except GovernanceError as error:
        return {"available": False, "reason": f"{UNAVAILABLE}: {error}", "issues": []}
    return {"available": True, "reason": "", "issues": sorted(issues, key=lambda row: row["number"])}


def open_issue(number: int, kind: str = "ir") -> tuple[dict | None, str]:
    """The live open Issue ``number`` of ``kind`` as ``(issue, "")`` or ``(None, reason)``."""
    live = fetch(kinds=[kind])
    for row in live["issues"]:
        if row["number"] == number:
            return {key: row[key] for key in ("number", "identifier", "title", "url")}, ""
    return None, live["reason"] or f"#{number} не є відкритим {kind} Issue"

"""Offline release workflow integration: no real git, gh, repository or tag mutation."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


@pytest.mark.skipif(not shutil.which("jq"), reason="workflow dependency jq")
@pytest.mark.parametrize("old_tag", [False, True])
def test_component_draft_recovers_after_interrupted_upload(tmp_path, old_tag):
    tool = tmp_path / "tool"
    tool.write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

path = Path(os.environ["MOCK_REMOTE"])
state = json.loads(path.read_text())
sha = os.environ["CANDIDATE"]
args = sys.argv[1:]
tool = Path(sys.argv[0]).name
state["calls"].append([tool, *args])
path.write_text(json.dumps(state))

def finish():
    path.write_text(json.dumps(state))

if tool == "git":
    if args[0] == "ls-remote":
        if state["tag"]:
            print(state["tag"], "refs/tags/lab.0.0.4.44")
    elif args[0] == "tag":
        assert state["draft"] and len(state["assets"]) == 2
    elif args[0] == "push":
        assert "--force" not in args and state["tag"] is None
        state["tag"] = sha
        finish()
    else:
        raise AssertionError(args)
elif args[1] == "--paginate":
    print(json.dumps([{"id": 17, "draft": state["draft"], "tag_name": "lab.0.0.4.44",
                       "target_commitish": sha}] if state["draft"] else []))
elif args[1:3] == ["-X", "POST"] and args[3].endswith("/releases"):
    assert not state["draft"]
    state["draft"] = True
    finish()
    print(17)
elif args[1:3] == ["-X", "POST"] and "/assets?" in args[3]:
    name = parse_qs(urlsplit(args[3]).query)["name"][0]
    if state["interrupt"] and name == "package.json":
        state["interrupt"] = False
        finish()
        sys.exit(1)
    state["assets"][name] = max(state["assets"].values(), default=0) + 1
    finish()
elif args[1:3] == ["-X", "DELETE"]:
    asset_id = int(args[3].split("/")[-1])
    state["assets"] = {name: n for name, n in state["assets"].items() if n != asset_id}
    finish()
elif args[1:3] == ["-X", "PATCH"]:
    assert state["tag"] == sha and len(state["assets"]) == 2
    state["published"] = True
    state["draft"] = False
    finish()
elif "--jq" in args:
    print(*state["assets"], sep="\n")
else:
    print(json.dumps({"draft": state["draft"], "assets": [
        {"id": n, "name": name, "state": "uploaded"} for name, n in state["assets"].items()
    ]}))
''', encoding="utf-8")
    tool.chmod(0o755)
    for name in ("git", "gh"):
        (tmp_path / name).symlink_to(tool)
    state_path = tmp_path / "remote.json"
    state_path.write_text(json.dumps({"tag": SHA if old_tag else None, "draft": False,
                                     "assets": {}, "calls": [], "interrupt": True}))
    a, b = tmp_path / "manifest.json", tmp_path / "package.json"
    a.write_text("{}")
    b.write_text("{}")
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "MOCK_REMOTE": str(state_path),
           "GITHUB_REPOSITORY": "mock/only", "CANDIDATE": SHA}
    command = ["bash", str(ROOT / "scripts/publish-component-draft.sh"), "lab.0.0.4.44", SHA, str(a), str(b)]
    assert subprocess.run(command, env=env, capture_output=True).returncode != 0
    interrupted = json.loads(state_path.read_text())
    assert interrupted["draft"] and interrupted["tag"] == (SHA if old_tag else None)
    subprocess.run(command, env=env, check=True, capture_output=True, text=True)
    state = json.loads(state_path.read_text())
    assert state["published"] and state["tag"] == SHA
    assert sum(call[:2] == ["git", "push"] for call in state["calls"]) == (0 if old_tag else 1)
    assert sum(call[:5] == ["gh", "api", "-X", "POST", "repos/mock/only/releases"]
               for call in state["calls"]) == 1


@pytest.mark.skipif(not shutil.which("jq"), reason="workflow dependency jq")
def test_component_draft_does_not_mutate_on_failed_tag_lookup(tmp_path):
    mock_git = tmp_path / "git"
    mock_git.write_text('#!/bin/sh\n[ "$1" = ls-remote ] || touch "$UNEXPECTED"\nexit 128\n')
    mock_git.chmod(0o755)
    mock_gh = tmp_path / "gh"
    mock_gh.write_text('#!/bin/sh\ntouch "$UNEXPECTED"\nexit 1\n')
    mock_gh.chmod(0o755)
    marker = tmp_path / "unexpected-call"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "mock/only",
           "UNEXPECTED": str(marker)}
    artifact = tmp_path / "manifest.json"
    artifact.write_text("{}")
    run = subprocess.run(["bash", str(ROOT / "scripts/publish-component-draft.sh"), "lab.0.0.4.44",
                          SHA, str(artifact)], env=env, capture_output=True)
    assert run.returncode == 128
    assert not marker.exists()

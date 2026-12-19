import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path


if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)\.(\d+)$")
UKRAINIAN_RE = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")
SECRET_PATTERNS = [
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
]
FORBIDDEN_NAMES = {".env", "id_rsa", "id_ed25519"}
FORBIDDEN_SUFFIXES = {".p12", ".pfx"}
# A .pem file may be committed only when it is verifiably public material, such as the
# release verification key (`installer/update-public.pem`) or a keyring entry.
PUBLIC_PEM_MARKERS = ("-----BEGIN PUBLIC KEY-----", "-----BEGIN CERTIFICATE-----")


def run(root: Path, command: list[str], *, capture: bool = True) -> str:
    result = subprocess.run(
        command, cwd=root, check=True, text=True, encoding="utf-8",
        errors="replace", capture_output=capture
    )
    return result.stdout.strip() if capture else ""


def git(root: Path, *args: str) -> str:
    return run(root, ["git", *args])


def next_version(versions_source: list[str]) -> str:
    versions = []
    for value in versions_source:
        match = VERSION_RE.fullmatch(value.strip())
        if not match:
            continue
        parts = tuple(int(part) for part in match.groups())
        if any(part > 99 for part in parts[1:]):
            continue
        versions.append(parts)
    parts = list(max(versions, default=(0, 0, 0, 0)))
    parts[3] += 1
    for index in (3, 2, 1):
        if parts[index] == 100:
            parts[index] = 0
            parts[index - 1] += 1
    return ".".join(str(part) for part in parts)


def history_version(subjects: list[str]) -> str:
    """Number every reachable commit once, including merged history."""
    normalized = "0.0.0.0"
    for subject in reversed(subjects):
        # Every commit consumes a number, even when its published subject
        # repeats an earlier version or contains no version at all.
        normalized = next_version([normalized])
        match = re.match(r"^(v?\d+\.\d+\.\d+\.\d+)(?:\s|$)", subject.strip())
        if match:
            parsed = VERSION_RE.fullmatch(match.group(1))
            parts = tuple(int(part) for part in parsed.groups())
            if all(part <= 99 for part in parts[1:]):
                normalized = max(normalized, match.group(1).lstrip("v"),
                                 key=lambda value: tuple(map(int, value.split("."))))
    return normalized


def known_versions(root: Path) -> list[str]:
    """Return every release number recorded by repository metadata."""
    versions = git(root, "tag", "--list").splitlines()
    try:
        remote = git(root, "ls-remote", "--tags", "origin")
        versions.extend(
            ref.split("/")[-1]
            for ref in remote.splitlines()
            if ref
        )
    except subprocess.CalledProcessError:
        pass
    subjects = git(root, "log", "--format=%s").splitlines()
    if subjects:
        versions.append(history_version(subjects))
    versions.extend(
        match.group(1)
        for subject in subjects
        if (match := re.match(r"^(v?\d+\.\d+\.\d+\.\d+)(?:\s|$)", subject.strip()))
    )
    version_path = root / "VERSION"
    if version_path.exists():
        versions.append(version_path.read_text(encoding="utf-8").strip())
    changelog_path = root / "CHANGELOG.md"
    if changelog_path.exists():
        versions.extend(
            re.findall(
                r"(?m)^## (?:ПРАВИЛЬНА НАЗВА: )?(\d+\.\d+\.\d+\.\d+)(?:\s+-|$)",
                changelog_path.read_text(encoding="utf-8"),
            )
        )
    release_dir = root / "releases"
    if release_dir.exists():
        versions.extend(path.stem for path in release_dir.glob("*.md"))
    return versions


def unreleased_notes(changelog: str) -> list[str]:
    match = re.search(r"(?ms)^## Unreleased\s*\n(.*?)(?=^## |\Z)", changelog)
    if not match:
        return []
    return [line.strip() for line in match.group(1).splitlines()
            if line.strip().startswith("- ")]


def version_notes(changelog: str, version: str) -> list[str]:
    pattern = rf"(?ms)^## (?:ПРАВИЛЬНА НАЗВА: )?{re.escape(version)}(?:\s+-)?\s*\n(.*?)(?=^## |\Z)"
    match = re.search(pattern, changelog)
    if not match:
        return []
    return [line.strip() for line in match.group(1).splitlines()
            if line.strip().startswith("- ")]


def release_changelog(changelog: str, version: str, notes: list[str]) -> str:
    release = f"## ПРАВИЛЬНА НАЗВА: {version}\n" + "\n".join(notes) + "\n\n"
    pattern = re.compile(r"(?ms)^## Unreleased\s*\n.*?(?=^## |\Z)")
    if pattern.search(changelog):
        return pattern.sub("## Unreleased\n\n" + release, changelog, count=1)
    heading = "# Changelog\n\n"
    body = changelog[len(heading):] if changelog.startswith(heading) else changelog
    return heading + "## Unreleased\n\n" + release + body.lstrip()


def changed_files(root: Path) -> list[tuple[str, str]]:
    rows = []
    for line in git(root, "diff", "--cached", "--name-status").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            rows.append((parts[0], parts[-1]))
    return rows


def scan_staged_secrets(root: Path) -> None:
    problems = []
    for _, relative in changed_files(root):
        path = Path(relative)
        if path.name in FORBIDDEN_NAMES or path.suffix.lower() in FORBIDDEN_SUFFIXES:
            problems.append(f"заборонене ім’я файла із секретом: {relative}")
            continue
        try:
            content = git(root, "show", f":{relative}")
        except subprocess.CalledProcessError:
            continue
        if path.suffix.lower() == ".pem" and not (
                any(marker in content for marker in PUBLIC_PEM_MARKERS)
                and not any(pattern.search(content) for pattern in SECRET_PATTERNS)):
            problems.append(f"заборонене ім’я файла із секретом: {relative}")
            continue
        if any(pattern.search(content) for pattern in SECRET_PATTERNS):
            problems.append(f"можливий секрет у файлі: {relative}")
    if problems:
        raise RuntimeError("Реліз заблоковано:\n" + "\n".join(problems))


def require_ukrainian(value: str, label: str) -> None:
    if not UKRAINIAN_RE.search(value):
        raise RuntimeError(f"{label} має бути українською мовою")


def check_release(root: Path) -> str:
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(version):
        raise RuntimeError("Файл VERSION містить некоректний номер версії")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Для публікації релізу відстежувані файли мають бути закомічені")
    subject = git(root, "log", "-1", "--pretty=%s")
    if subject.strip() != version:
        raise RuntimeError(f"Назва основного коміту має бути «{version}»")
    if git(root, "rev-parse", "--is-shallow-repository") == "true":
        raise RuntimeError("Для перевірки версії потрібна повна Git-історія (fetch-depth: 0)")
    floor = history_version(git(root, "log", "--format=%s").splitlines())
    if tuple(map(int, version.split("."))) < tuple(map(int, floor.split("."))):
        raise RuntimeError(f"VERSION {version} не враховує всі коміти main; мінімум {floor}")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = version_notes(changelog, version)
    if not notes:
        raise RuntimeError(f"У CHANGELOG.md немає опису версії {version}")
    require_ukrainian("\n".join(notes), "Опис змін у CHANGELOG.md")
    release_path = root / "releases" / f"{version}.md"
    if not release_path.exists():
        raise RuntimeError(f"Відсутній файл {release_path.relative_to(root)}")
    release_text = release_path.read_text(encoding="utf-8")
    release_lines = release_text.splitlines()
    if not release_lines or release_lines[0].strip() != f"# Vertep {version}":
        raise RuntimeError("Файл нотаток релізу містить неправильну версію")
    require_ukrainian(release_text, "Нотатки релізу")
    return version


def prepare_release(root: Path, *, skip_tests: bool) -> str:
    if git(root, "branch", "--show-current") != "main":
        raise RuntimeError("Номер релізу готують тільки в main після погодженої інтеграції")
    if git(root, "rev-parse", "--is-shallow-repository") == "true":
        raise RuntimeError("Для визначення номера релізу потрібна повна Git-історія")
    try:
        git(root, "fetch", "--tags", "origin")
    except subprocess.CalledProcessError:
        pass
    version = next_version(known_versions(root))
    changelog_path = root / "CHANGELOG.md"
    changelog = changelog_path.read_text(encoding="utf-8")
    notes = unreleased_notes(changelog)
    if not notes:
        raise RuntimeError("Додайте український опис змін до секції Unreleased у CHANGELOG.md")
    require_ukrainian("\n".join(notes), "Опис змін у CHANGELOG.md")
    if not skip_tests:
        run(root, [sys.executable, "-m", "compileall", "-q", "core", "adapters",
                   "worker", "scripts", "installer", "tests", "lab"], capture=False)
        # Owner decision 17.12.2026: only the tests the uncommitted change affects.
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "pytest-affected.py"), "--ignore=tests/test_browser_e2e.py"],
            cwd=root, text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=True
        )
        print(result.stdout, end="")
    (root / "VERSION").write_text(version + "\n", encoding="utf-8")
    changelog_path.write_text(release_changelog(changelog, version, notes), encoding="utf-8")
    release_dir = root / "releases"
    release_dir.mkdir(exist_ok=True)
    release_path = release_dir / f"{version}.md"
    release_path.write_text(
        f"# Vertep {version}\n\n" + "\n".join(notes) + "\n",
        encoding="utf-8",
    )
    # One version is one commit (AGENTS.md §2.5): every file of the release must be
    # in it, including files this release creates. Staging only tracked changes would
    # silently ship a version whose manifest, compose, CI and tests reference files
    # that do not exist in `main`. Everything Git would actually track is therefore
    # staged; local runtime artifacts are kept out by `.gitignore`, and the staged
    # content is still scanned for secrets before the commit exists.
    git(root, "add", "-A")
    if not git(root, "diff", "--cached", "--name-only"):
        raise RuntimeError("Немає жодного файлу для коміту релізу")
    scan_staged_secrets(root)
    git(root, "commit", "-m", version)
    check_release(root)
    local_sha = git(root, "rev-parse", "HEAD")
    git(root, "push", "origin", "main")
    git(root, "fetch", "origin", "main")
    remote_sha = git(root, "rev-parse", "origin/main")
    if local_sha != remote_sha:
        raise RuntimeError(f"Commit {local_sha} не потрапив у origin/main (remote: {remote_sha})")
    print(f"Пуш виконано. Commit {local_sha} присутній у origin/main.")
    return version


def gh_run(root: Path, args: list[str]) -> str:
    result = subprocess.run(
        ["gh", *args],
        cwd=root,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def gh_run_json(root: Path, args: list[str]) -> dict:
    raw = gh_run(root, args)
    if not raw:
        return {}
    return json.loads(raw)


def verify_release(root: Path, version: str, expected_sha: str) -> None:
    repo = gh_run(root, ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    tag_ref = f"repos/{repo}/git/ref/tags/{version}"
    tag_data = gh_run_json(root, ["api", tag_ref])
    tag_sha = tag_data.get("object", {}).get("sha")
    tag_type = tag_data.get("object", {}).get("type")
    if not tag_sha:
        raise RuntimeError(f"Тег {version} не знайдено")
    resolved_sha = tag_sha
    if tag_type == "tag":
        tag_object = gh_run_json(root, ["api", f"repos/{repo}/git/tags/{tag_sha}"])
        resolved_sha = tag_object.get("object", {}).get("sha")
        if not resolved_sha:
            raise RuntimeError(f"Не вдалося розібрати annotated tag {version}")
    if resolved_sha != expected_sha:
        raise RuntimeError(
            f"Тег {version} вказує на {resolved_sha}, очікувалось {expected_sha}"
        )
    release_data = gh_run_json(root, ["release", "view", version, "--json", "tagName,targetCommitish,assets"])
    assets = [item.get("name", "") for item in release_data.get("assets", [])]
    required = [
        f"vertep-runtime-{version}.tar.gz",
        f"manifest-{version}.json",
        f"update-manifest-{version}.json",
        f"sbom-{version}.cdx.json",
        f"SHA256SUMS-{version}",
    ]
    missing = [name for name in required if name not in assets]
    if missing:
        raise RuntimeError("Release не містить обов'язкових артефактів: " + ", ".join(missing))


REQUIRED_GATE_WORKFLOWS = ("CI", "Browser E2E")
PENDING_GATE_STATUSES = {"queued", "in_progress", "pending", "waiting"}


def gate_runs(root: Path, sha: str) -> list[dict]:
    """Return workflow runs reported for *sha*."""
    result = gh_run_json(root, [
        "run", "list", "--commit", sha, "--limit", "100",
        "--json", "workflowName,status,conclusion,headSha",
    ])
    return result if isinstance(result, list) else []


def gate_state(runs: list[dict], sha: str) -> dict[str, dict]:
    """Reduce workflow runs to the newest state of every required gate."""
    state: dict[str, dict] = {}
    for name in REQUIRED_GATE_WORKFLOWS:
        matching = [run for run in runs if run.get("workflowName") == name]
        run = matching[0] if matching else None
        if run is None or run.get("headSha") != sha:
            state[name] = {"status": "not found", "conclusion": None}
        else:
            state[name] = {
                "status": run.get("status", ""),
                "conclusion": run.get("conclusion"),
            }
    return state


def wait_for_gates(
    root: Path,
    sha: str,
    *,
    timeout: int,
    interval: int = 30,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> dict[str, dict]:
    """Block until CI and Browser E2E terminate successfully for *sha*."""
    deadline = monotonic() + timeout
    while True:
        state = gate_state(gate_runs(root, sha), sha)
        pending = [
            name for name, value in state.items()
            if value["status"] == "not found" or value["status"] in PENDING_GATE_STATUSES
        ]
        if not pending:
            break
        if monotonic() >= deadline:
            raise RuntimeError(
                "Release gate не завершився за відведений час для SHA "
                f"{sha[:12]}: " + ", ".join(
                    f"{name} ({state[name]['status']})" for name in pending
                )
            )
        sleep(min(interval, max(0.0, deadline - monotonic())))
    failed = [
        f"{name} ({value['conclusion']})"
        for name, value in state.items()
        if value["conclusion"] != "success"
    ]
    if failed:
        raise RuntimeError("Release gate не пройдено: " + ", ".join(failed))
    return state


def orchestrate_release(
    root: Path,
    *,
    skip_tests: bool,
    timeout: int,
    gate_timeout: int,
    trigger,
) -> str:
    status = git(root, "status", "--porcelain", "--untracked-files=no")
    if status:
        version = prepare_release(root, skip_tests=skip_tests)
    else:
        version = check_release(root)
    local_sha = git(root, "rev-parse", "HEAD")
    if gate_timeout > 0:
        wait_for_gates(root, local_sha, timeout=gate_timeout)
    run_id = trigger.run(root, workflow="Vertep Release", sha=local_sha)
    deadline = time.time() + timeout
    result: dict = {}
    while time.time() < deadline:
        result = trigger.wait(root, run_id=run_id, timeout=min(30, max(1, deadline - time.time())))
        if result.get("conclusion") in {"success", "failure", "cancelled"}:
            break
        time.sleep(5)
    conclusion = result.get("conclusion", "timeout")
    if conclusion == "timeout":
        raise RuntimeError("Release workflow не завершився за відведений час")
    if conclusion == "failure":
        failed = trigger.failed_jobs(root, run_id=run_id)
        raise RuntimeError(f"Release workflow завершився з помилкою: {failed or conclusion}")
    if conclusion == "cancelled":
        raise RuntimeError("Release workflow було скасовано")
    trigger.verify(root, version=version, expected_sha=local_sha)
    return version


class GitHubActionsTrigger:
    """Trigger and monitor a GitHub Actions workflow run via the `gh` CLI."""

    @staticmethod
    def _dispatch_runs(root: Path, workflow: str) -> dict[str, str]:
        """Recent dispatch runs of ``workflow`` on main: run id -> head SHA."""
        result = gh_run_json(root, [
            "run", "list", "--workflow", workflow, "--branch", "main",
            "--event", "workflow_dispatch", "--limit", "30", "--json", "databaseId,headSha",
        ])
        if not isinstance(result, list):
            return {}
        return {str(item["databaseId"]): str(item.get("headSha") or "") for item in result}

    def run(self, root: Path, *, workflow: str, sha: str) -> str:
        # GitHub workflow_dispatch accepts branch/tag refs, not bare commit SHAs, so the
        # run is bound to ``sha`` through the ``expected_sha`` input: the workflow stops
        # if main is no longer at the commit whose gates were verified here.
        # The run created by this dispatch is the one that was not listed before it; taking
        # the newest run after a fixed sleep could pick up an unrelated, earlier run.
        known = set(self._dispatch_runs(root, workflow))
        gh_run(root, ["workflow", "run", workflow, "--ref", "main", "-f", f"expected_sha={sha}"])
        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(5)
            fresh = {run_id: head for run_id, head in self._dispatch_runs(root, workflow).items()
                     if run_id not in known}
            if fresh:
                run_id = max(fresh, key=int)
                if fresh[run_id] and fresh[run_id] != sha:
                    raise RuntimeError(
                        f"Release workflow запущено для {fresh[run_id]}, очікувався {sha}: "
                        "main змінився після перевірки gate")
                return run_id
        raise RuntimeError(
            f"Не вдалося отримати run_id для workflow «{workflow}»"
        )

    def wait(self, root: Path, *, run_id: str, timeout: int) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = gh_run_json(
                root, ["run", "view", run_id, "--json", "status,conclusion"]
            )
            if result.get("conclusion"):
                return result
            time.sleep(10)
        return {}

    def failed_jobs(self, root: Path, *, run_id: str) -> str:
        result = gh_run(
            root, ["run", "view", run_id, "--json", "jobs",
                   "-q", '.jobs[] | select(.conclusion == "failure") | .name'],
        )
        return result

    def verify(self, root: Path, *, version: str, expected_sha: str) -> None:
        verify_release(root, version=version, expected_sha=expected_sha)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Підготувати єдиний нумерований коміт релізу Vertep"
    )
    parser.add_argument("--skip-tests", action="store_true",
                        help="пропустити перевірку (не рекомендовано)")
    parser.add_argument("--release", action="store_true",
                        help="виконати повний реліз: пуш + GitHub Actions + верифікація")
    parser.add_argument("--timeout", type=int, default=10800,
                        help="таймаут очікування workflow у секундах (за замовчуванням 10800)")
    parser.add_argument("--gate-timeout", type=int, default=5400,
                        help="таймаут очікування CI та Browser E2E перед релізом у секундах; 0 — не чекати")
    parser.add_argument("--show-next", action="store_true",
                        help="показати наступний номер без змін")
    parser.add_argument("--check", action="store_true",
                        help="перевірити готовий релізний коміт")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        if args.show_next:
            print(next_version(known_versions(root)))
            return
        if args.check:
            print(check_release(root))
            return
        if args.release:
            trigger = GitHubActionsTrigger()
            version = orchestrate_release(
                root, skip_tests=args.skip_tests, timeout=args.timeout,
                gate_timeout=args.gate_timeout, trigger=trigger
            )
            print(f"Реліз {version} успішно створено та пройдено всі перевірки.")
            return
        version = prepare_release(root, skip_tests=args.skip_tests)
    except (RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
    print(f"Підготовлено коміт релізу {version} та відправлено його у main.")


if __name__ == "__main__":
    main()

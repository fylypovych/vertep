"""The agent rules stay navigable: every link and every section number leads somewhere."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = [ROOT / "AGENTS.md", ROOT / "AGENTS-GPU.md", ROOT / "AGENTS-NOGPU.md",
         *sorted((ROOT / "docs/agent-rules").glob("*.md"))]
HISTORY = ("docs/archive/", "docs/acceptance/", "docs/architecture/contracts-review-367.md")


def _sections() -> set[str]:
    return {number for path in RULES
            for number in re.findall(r"^#+ (\d+(?:\.\d+)*)", path.read_text(encoding="utf-8"), re.M)}


def _missing(text: str, sections: set[str]) -> list[str]:
    text = re.sub(r"#\d+ §[\d.]+", "", text)  # "#491 §8.1" is a section of an Issue
    return [number for number in re.findall(r"§(\d+(?:\.\d+)*)", text) if number not in sections]


def test_links_between_the_rule_files_exist():
    broken = [f"{path.name}: {target}" for path in RULES
              for target in re.findall(r"\]\(([^)#]+)", path.read_text(encoding="utf-8"))
              if not target.startswith("http") and not (path.parent / target).exists()]
    assert not broken, broken


def test_section_numbers_in_the_rules_exist():
    sections = _sections()
    broken = {path.name: found for path in RULES if (found := _missing(path.read_text(encoding="utf-8"), sections))}
    assert not broken, broken


def test_code_and_docs_refer_to_existing_sections():
    sections, broken = _sections(), []
    files = [path for folder in ("core", "worker", "lab", "scripts", "tests", "docs")
             for pattern in ("*.py", "*.md") for path in (ROOT / folder).rglob(pattern)]
    for path in files:
        name = path.relative_to(ROOT).as_posix()
        if name.startswith(HISTORY) or path in RULES or path == Path(__file__):
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if reference := re.search(r"AGENTS\.md`*(?:\]\([^)]*\))? (§.*)", line):
                broken += [f"{name}: §{number}" for number in _missing(reference[1], sections)]
    assert not broken, broken


def test_every_rule_file_is_listed_for_the_reader():
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    index = (ROOT / "docs/README.md").read_text(encoding="utf-8")
    for path in RULES[1:]:
        assert f"{path.name})" in agents, f"AGENTS.md does not say when to read {path.name}"
        assert f"{path.name})" in index, f"docs/README.md does not list {path.name}"

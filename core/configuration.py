import json
import os
import re
from pathlib import Path

from pydantic import BaseModel, Field

SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


class DefaultCharacterError(ValueError):
    """No usable default character is configured (i.0.0.4.75)."""


def default_character_id(*preferred: str) -> str:
    """Resolve the configured ID against Characters."""
    for name in (*preferred, "DEFAULT_CHARACTER"):
        value = os.getenv(name, "").strip()
        if not value:
            continue
        if SAFE_ID.fullmatch(value):
            try:
                if _module_character(value) is not None:
                    return value
            except ValueError as error:
                raise DefaultCharacterError(str(error)) from error
        raise DefaultCharacterError(f"Configured default character {name}={value!r} does not exist")
    raise DefaultCharacterError(
        "No default character is configured (DEFAULT_CHARACTER); choose a character explicitly")


import secrets
import string


def generate_character_id() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(12))


class CharacterConfig(BaseModel):
    id: str | None = Field(default=None, pattern=SAFE_ID.pattern)
    name: str = Field(min_length=1, max_length=120)
    language: str = Field(default="uk", min_length=2, max_length=12)
    enabled: bool = True
    workflow: str | None = None
    system_prompt: str = ""
    voice: dict = Field(default_factory=dict)
    visual: dict = Field(default_factory=dict)
    generation: dict = Field(default_factory=dict)
    publishing: dict = Field(default_factory=dict)

    def model_post_init(self, __context) -> None:
        if self.id is None:
            object.__setattr__(self, 'id', generate_character_id())


class BrandConfig(BaseModel):
    id: str = Field(pattern=SAFE_ID.pattern)
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    metadata: dict = Field(default_factory=dict)
    publishing: dict = Field(default_factory=dict)
    # #502 AC3: brand publication policy (channels may override it).
    publication_policy: str = Field(default="approval_required", pattern="^(automatic|approval_required)$")


def read_json(path: Path, default: dict | None = None) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else (default or {})
    except (OSError, ValueError):
        return default or {}


# AGENTS.md §3.2: a character is ready only with its complete configuration.
REQUIRED_CHARACTER_FILES = ("character.json", "system_prompt.txt", "voice.json",
                            "visual.json", "generation.json", "publishing.json")


class IncompleteCharacterError(ValueError):
    """A character directory lacks required configuration files (i.0.0.4.76)."""


def missing_character_files(root: Path, character_id: str) -> list[str]:
    directory = Path(root) / character_id
    return [name for name in REQUIRED_CHARACTER_FILES if not (directory / name).is_file()]


def load_character(root: Path | None, character_id: str, *, require_complete: bool = False) -> CharacterConfig:
    """The root argument is retained for existing callers and never used for runtime reads."""
    return _module_character(character_id)


def read_import_profile(root: Path, character_id: str, *, require_complete: bool = True) -> CharacterConfig:
    directory = root / character_id
    if require_complete:
        missing = missing_character_files(root, character_id)
        if missing:
            raise IncompleteCharacterError(
                f"Character {character_id!r} is incomplete: missing {', '.join(missing)}")
    base = read_json(directory / "character.json")
    base.update({
        "system_prompt": (directory / "system_prompt.txt").read_text(encoding="utf-8") if (directory / "system_prompt.txt").exists() else "",
        "voice": read_json(directory / "voice.json"),
        "visual": read_json(directory / "visual.json"),
        "generation": read_json(directory / "generation.json"),
        "publishing": read_json(directory / "publishing.json"),
    })
    return CharacterConfig.model_validate(base)


def _module_character(character_id: str) -> CharacterConfig:
    """Require the full profile from a READY Characters module."""
    from urllib.parse import quote

    import httpx

    from .module.gateway import call_module
    try:
        answer = call_module("characters", "GET", f"/characters/{quote(str(character_id), safe='')}")
    except (httpx.HTTPError, ValueError) as error:
        raise ValueError("Characters module is unavailable") from error
    if answer is None:
        raise ValueError("Characters module is unavailable")
    status, profile = answer
    if status == 404:
        raise ValueError(f"Character {character_id!r} does not exist")
    if status == 422:
        raise IncompleteCharacterError(f"Character {character_id!r} is incomplete")
    if status != 200 or not isinstance(profile, dict) or profile.get("id") != character_id:
        raise ValueError(f"Characters module cannot provide {character_id!r} (HTTP {status})")
    return CharacterConfig.model_validate(profile)


def save_character(root: Path, config: CharacterConfig) -> None:
    directory = root / config.id
    directory.mkdir(parents=True, exist_ok=True)
    base = config.model_dump(include={"id", "name", "language", "enabled", "workflow"}, exclude_none=True)
    (directory / "character.json").write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "system_prompt.txt").write_text(config.system_prompt, encoding="utf-8")
    for name in ("voice", "visual", "generation", "publishing"):
        (directory / f"{name}.json").write_text(json.dumps(getattr(config, name), ensure_ascii=False, indent=2), encoding="utf-8")


def job_profile_path(job) -> Path:
    """Keep the generation profile outside publicly served job artifacts."""
    import hashlib
    from .first_run import config_root

    key = json.dumps([job.job_id, job.created_at, job.brand_id, job.character_id]).encode()
    return config_root() / "job-profiles" / (hashlib.sha256(key).hexdigest() + ".json")


class GenerationInputsUnavailable(RuntimeError):
    """The module could not provide a consistent snapshot."""


def generation_inputs(brand_id: str, character_id: str, profile: CharacterConfig):
    from .brand_store import get_brand
    from .character_references import capture_references

    brand = get_brand(brand_id) or {}
    if "metadata" in brand:  # the panel picture is not a generation input
        brand["metadata"] = {key: value for key, value in (brand["metadata"] or {}).items() if key != "logo"}
    try:
        references = capture_references(character_id)
    except ValueError as error:
        raise GenerationInputsUnavailable from error
    snapshot = {"character": profile.model_dump(exclude={"publishing"}),
                "brand": {key: brand[key] for key in ("id", "name", "metadata") if key in brand},
                "references": [item for item, _ in references]}
    return snapshot, references


def save_job_profile(job, inputs) -> None:
    from tempfile import NamedTemporaryFile

    snapshot, references = inputs
    path = job_profile_path(job)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            if references:
                folder = path.with_suffix(".refs")
                folder.mkdir(mode=0o700, exist_ok=True)
                for index, (_, data) in enumerate(references):
                    (folder / str(index)).write_bytes(data)
            output.write(json.dumps(snapshot).encode())
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def job_character(job) -> CharacterConfig:
    """Use the accepted profile throughout generation, including after a restart."""
    if all(hasattr(job, key) for key in ("job_id", "created_at", "brand_id")):
        path = job_profile_path(job)
        if path.is_file():
            return CharacterConfig.model_validate(json.loads(path.read_bytes())["character"])
    return load_character(None, job.character_id)


def job_brand(job) -> dict:
    """Generation metadata only. Publication always checks live channel policy."""
    from .brand_store import get_brand

    if all(hasattr(job, key) for key in ("job_id", "created_at", "brand_id", "character_id")):
        path = job_profile_path(job)
        if path.is_file():
            return json.loads(path.read_bytes())["brand"]
    return get_brand(job.brand_id) or {}

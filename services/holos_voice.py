"""HolosTTS: natural Ukrainian voices on the CPU, loaded on first use."""
from __future__ import annotations

import io
import os
import re
import textwrap
import time
import wave
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import NamedTuple

ENGINE = "holos"
STRESS = "\u0301"
_WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
_SENTENCE = re.compile(r"(?<=[.!?…:;])\s+")
_LONGEST_PART = 150  # letters; the model limits the sound of one call, slow speech included
_PAUSE = 0.15
TIME_LIMIT = 120  # seconds, waiting for the previous line included; the same as the other engines
_lock = Lock()  # one synthesis at a time: each already uses every core


class HolosVoice(NamedTuple):
    name: str
    gender: str
    preset: str


def _voices(gender: str, label: str, numbers: str) -> dict[str, HolosVoice]:
    return {f"holos-{number}": HolosVoice(f"{label} {number}", gender, f"Speaker_{number}")
            for number in numbers.split()}


# Every anonymous preset, the most different first. Gender was told by pitch (up to 160 Hz is male).
VOICES = {
    **_voices("male", "Чоловічий", "24 69 16 0 1 84 11 21 56 35 34 53 36 29 18 42"),
    **_voices("female", "Жіночий", "30 37 59 43 78 12 3 67 26 17"),
}


def _model_dir() -> Path:
    return Path(os.environ.get("HOLOS_MODEL_DIR", "/opt/holos"))


def available() -> dict[str, HolosVoice]:
    return VOICES if (_model_dir() / "holos_onnx.json").is_file() else {}


@lru_cache(maxsize=1)
def _model():
    from holos_onnx import HolosTTS
    return HolosTTS(_model_dir())


@lru_cache(maxsize=1)
def _dictionary():
    import marisa_trie
    # The package itself is not imported: it needs Stanza, whose Ukrainian model is
    # trained on non-commercial data. Only its MIT dictionary is used.
    root = Path(find_spec("ukrainian_word_stress").submodule_search_locations[0])
    trie = marisa_trie.BytesTrie()
    trie.load(str(root / "data" / "stress.trie"))
    return trie


def _dictionary_stress(word: str) -> list[int] | None:
    """Stress positions of a word the dictionary knows in exactly one way."""
    trie = _dictionary()
    for form in (word, word.lower(), word.title()):
        if form in trie:
            records = [record.partition(b"\xfe")[0] for record in trie[form][0].split(b"\xff") if record]
            return sorted(records[0]) if len(set(records)) == 1 and records[0] else None
    return None


def stressed(text: str) -> str:
    import ukrainian_accentor

    def mark(match: re.Match) -> str:
        word = match[0]
        positions = _dictionary_stress(word)
        if positions is None:
            return ukrainian_accentor.process(word, mode="stress")
        for position in reversed(positions):
            word = word[:position] + STRESS + word[position:]
        return word
    return _WORD.sub(mark, text)


def _parts(text: str) -> list[str]:
    return [part for sentence in _SENTENCE.split(text.strip())
            for part in textwrap.wrap(sentence, _LONGEST_PART) if _WORD.search(part)]


def synthesize(text: str, voice_id: str, speed: float) -> bytes:
    import numpy as np
    from ipa_uk import ipa
    deadline = time.monotonic() + TIME_LIMIT
    if not _lock.acquire(timeout=TIME_LIMIT):
        raise TimeoutError("HolosTTS is busy")
    try:
        model = _model()
        pause = np.zeros(round(_PAUSE * model.sample_rate), dtype=np.float32)
        sound: list = []
        for part in _parts(text):
            if time.monotonic() > deadline:
                raise TimeoutError("the text takes too long")
            sound += [np.ravel(model.generate(ipa(stressed(part)), voice=VOICES[voice_id].preset, speed=speed)), pause]
    finally:
        _lock.release()
    if not sound:
        raise ValueError("no words to pronounce")
    samples = (np.clip(np.concatenate(sound), -1, 1) * 32767).astype("<i2")
    result = io.BytesIO()
    with wave.open(result, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(model.sample_rate)
        target.writeframes(samples.tobytes())
    return result.getvalue()

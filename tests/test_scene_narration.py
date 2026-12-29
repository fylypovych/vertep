"""The video gets every scene voice in its place, and a silent video is never silent about it."""
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import pipeline
from core.api.job_helpers import dispatch
from core.artifacts import register_artifact
from core.models import JobStatus, SceneRecord
from core.repository import FileRepository

pytestmark = pytest.mark.usefixtures("video_revision_profile")
RATE = 8000


def _job(tmp_path, voices: dict[int, float]):
    root = tmp_path / "jobs"
    store = pipeline.JobStore(root=str(root), repository=FileRepository(root))
    job = store.create(topic="Т", character_id="test_char", priority=5, source="web",
                       task_type="image", brand_id="brand01")
    job.script = {"scenes": [{"prompt": "p", "voiceover": f"репліка {n}", "duration": 2} for n in (1, 2, 3)]}
    job.scenes = [SceneRecord(scene_id=f"scene-{n:03d}", index=n, prompt="p", voiceover=f"репліка {n}", duration=2)
                  for n in (1, 2, 3)]
    for index, seconds in voices.items():
        path = root / job.job_id / "audio" / f"voice-scene-{index:03d}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as target:
            target.setnchannels(1), target.setsampwidth(2), target.setframerate(RATE)
            target.writeframes(bytes([index, 0]) * round(seconds * RATE))
        register_artifact(job, root, path, "audio", scene_id=f"scene-{index:03d}")
    return store, job


def test_every_line_starts_with_its_scene_and_a_short_scene_grows(tmp_path):
    store, job = _job(tmp_path, {1: 1, 2: 3, 3: 1})
    plan = pipeline.assembly_plan(store, job, [])
    assert plan["durations"] == [2, 3.3, 2]
    with wave.open(str(plan["audio"]), "rb") as track:
        samples = track.readframes(track.getnframes())[::2]
    assert len(samples) == 7300 * 8
    assert [samples[at * 8] for at in (0, 999, 1000, 2000, 4999, 5000, 5300, 6299, 6300)] == [1, 1, 0, 2, 2, 0, 3, 3, 0]
    assert "00:00:02,000 --> 00:00:05,300" in plan["subtitles"].read_text(encoding="utf-8")


def test_a_scene_without_a_voice_stays_silent_and_no_voice_changes_nothing(tmp_path):
    store, job = _job(tmp_path, {2: 1})
    with wave.open(str(pipeline.assembly_plan(store, job, [])["audio"]), "rb") as track:
        samples = track.readframes(track.getnframes())[::2]
    assert samples[15999] == 0 and samples[16000] == 2
    store, job = _job(tmp_path / "silent", {})
    plan = pipeline.assembly_plan(store, job, [])
    assert plan["audio"] is None and plan["durations"] == [2, 2, 2]


@pytest.mark.parametrize("voices, enabled, narrated", [({}, True, True), ({}, False, False), ({1: 1}, True, False)])
def test_regeneration_voices_a_silent_video_once_the_character_has_a_voice(
        tmp_path, monkeypatch, voices, enabled, narrated):
    store, job = _job(tmp_path, voices)
    job.status = JobStatus.ASSETS_READY
    started = Mock()
    monkeypatch.setattr(dispatch, "_character_voice_enabled", lambda *_a, **_k: enabled)
    monkeypatch.setattr(dispatch, "_has_voice_worker", lambda _store: True)
    monkeypatch.setattr(dispatch, "_dispatch_tts", started)
    assert pipeline._narrate_before_reassembly(store, job) is narrated
    assert started.called is narrated
    assert job.status == (JobStatus.TTS_GENERATING if narrated else JobStatus.ASSETS_READY)


@pytest.mark.parametrize("kinds, warned", [((), True), (("audio",), False)])
def test_telegram_says_that_the_video_has_no_narration(monkeypatch, kinds, warned):
    telegram = Mock()
    monkeypatch.setattr(pipeline, "TelegramAdapter", lambda: telegram)
    monkeypatch.setattr(pipeline, "_admin_chat_ids", lambda: [])
    monkeypatch.setattr("core.storyboard_telegram.send_video_for_approval", lambda *_a: True)
    pipeline._send_video_approval_to_telegram(SimpleNamespace(
        job_id="j", source="telegram:42:1", active_video_version=1, scenes=[SimpleNamespace(voiceover="репліка")],
        artifacts=[SimpleNamespace(kind=kind) for kind in kinds]))
    assert ("без озвучки" in telegram.send_message.call_args.args[1]) is warned


def test_a_voice_header_cannot_stretch_the_track(tmp_path):
    store, job = _job(tmp_path, {1: 1})
    path = store.root / job.job_id / job.artifacts[0].path
    sound = bytearray(path.read_bytes())
    honest = bytes(sound)
    sound[40:44] = (2**31 - 2).to_bytes(4, "little")  # claims 37 hours of sound
    path.write_bytes(sound)
    assert pipeline.assembly_plan(store, job, [])["durations"] == [2, 2, 2]
    sound = bytearray(honest)
    sound[24:28] = (1).to_bytes(4, "little")  # one sample a second
    path.write_bytes(sound)
    with pytest.raises(ValueError, match="Unsupported scene voice format"):
        pipeline.assembly_plan(store, job, [])

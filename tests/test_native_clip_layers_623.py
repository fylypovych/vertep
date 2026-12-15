"""Native video keeps its clocks and visual/audio layers at real FFmpeg output."""
import array
import json
import shutil
import subprocess

import pytest

from adapters.providers.video_engines.native import NativeVertepEngine


def _ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *map(str, args)],
                          check=True, capture_output=True, timeout=30).stdout


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="Native media regression requires real FFmpeg and ffprobe")
@pytest.mark.parametrize("with_music", [False, True])
def test_native_clip_clock_and_layers(tmp_path, monkeypatch, with_music):
    monkeypatch.setattr("adapters.ffmpeg.FFmpegAdapter.PRESETS", {"tiny": (160, 120, 25)})
    clips = []
    for index, color in enumerate(("blue", "green")):
        path = tmp_path / f"clip{index}.mp4"
        _ffmpeg("-f", "lavfi", "-i", f"color={color}:size=160x120:rate=25:duration=2",
                "-c:v", "libx264", "-threads", "1", path)
        clips.append(path)
    voice = tmp_path / "voice.wav"
    music = tmp_path / "music.wav"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", voice)
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=0.5", music)
    logo = tmp_path / "logo.ppm"
    logo.write_bytes(b"P6\n4 4\n255\n" + bytes((255, 0, 0)) * 16)
    output = NativeVertepEngine().render(
        tmp_path / "final.mp4", task_type="video", clips=clips, preset="tiny",
        audio=voice, music=music if with_music else None, watermark=logo,
    )
    streams = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(output)],
        check=True, capture_output=True, timeout=15).stdout)["streams"]
    durations = {stream["codec_type"]: float(stream["duration"]) for stream in streams}
    assert durations == pytest.approx({"video": 4.0, "audio": 4.0}, abs=0.08)
    # At t=3 (the second clip), the overlay is red and unaffected pixels retain the clip color.
    frame = _ffmpeg("-ss", "3", "-i", output, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-threads", "1", "-")
    logo_pixel = (70 * 160 + 110) * 3
    r, g, b = frame[logo_pixel:logo_pixel + 3]
    assert r > 150 and g < 60 and b < 60
    assert frame[1] > frame[0] + 70 and frame[1] > frame[2] + 70
    late_audio = _ffmpeg("-ss", "2.5", "-i", output, "-t", "0.25", "-vn",
                         "-ac", "1", "-f", "s16le", "-")
    samples = array.array("h", late_audio)
    assert samples
    assert (max(abs(sample) for sample in samples) > 100) is with_music

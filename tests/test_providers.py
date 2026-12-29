import pytest
"""Tests for the formalized Provider Layer (Phase 1)."""

from adapters.publisher import PUBLISHERS

from adapters.providers import (
    providers,
    get_providers,
    ProviderRegistry,
    DefaultAssemblyProvider,
    DefaultComputeProvider,
    DefaultImageProvider,
    DefaultLLMProvider,
    DefaultPublisherProvider,
    DefaultTTSProvider,
    DefaultVideoProvider,
    LLMProvider,
    ImageProvider,
    VideoProvider,
    TTSProvider,
    AssemblyProvider,
    ComputeProvider,
    PublisherProvider,
)


def test_registry_returns_default_implementations():
    reg = get_providers()
    assert isinstance(reg.llm(), LLMProvider)
    assert isinstance(reg.image(), ImageProvider)
    assert isinstance(reg.video(), VideoProvider)
    assert isinstance(reg.compute(), ComputeProvider)
    assert isinstance(reg.assembly(), AssemblyProvider)
    assert isinstance(reg.publisher(), PublisherProvider)
    tts = reg.tts("mock")
    assert isinstance(tts, TTSProvider)
    assert tts.provider == "mock"


def test_all_provider_types_are_abc_conformant():
    # Default implementations must be instances of their ABC interfaces.
    assert isinstance(DefaultLLMProvider(object()), LLMProvider)
    assert isinstance(DefaultComputeProvider(object()), ComputeProvider)
    assert isinstance(DefaultImageProvider(object()), ImageProvider)
    assert isinstance(DefaultVideoProvider(object()), VideoProvider)
    assert isinstance(DefaultAssemblyProvider(object()), AssemblyProvider)
    assert isinstance(DefaultPublisherProvider(), PublisherProvider)
    assert isinstance(DefaultTTSProvider(object()), TTSProvider)


def test_tts_factory_yields_independent_instances():
    reg = get_providers()
    first = reg.tts("none")
    second = reg.tts("mock")
    # Each call returns a new provider bound to its own backend.
    assert first.provider == "none"
    assert second.provider == "mock"


def test_tts_provider_default_mock(tmp_path):
    output = tmp_path / "voice.wav"
    tts = get_providers().tts("mock")
    result = tts.synthesize("Привіт", output, 0.2, {"voice": "mock"})
    assert result["status"] == "READY"
    assert output.stat().st_size > 100


def test_assembly_provider_delegates_to_ffmpeg(tmp_path):
    image = tmp_path / "src.ppm"
    image.write_bytes(b"P6\n4 4\n255\n" + bytes((10, 20, 30)) * 16)
    output = get_providers().assembly().assemble(
        tmp_path / "out.mp4", images=[image], durations=[0.2], aspect_ratio="9:16"
    )
    assert output.stat().st_size > 100
    assert b"ftyp" in output.read_bytes()[:32]
    probe = get_providers().assembly().probe(output)
    assert isinstance(probe, dict)


def test_publisher_provider_wraps_publishers(monkeypatch):
    monkeypatch.setenv("PUBLISHER_MOCK", "false")
    pub = get_providers().publisher()
    assert set(pub.available_channels()) == set(PUBLISHERS.keys())
    assert pub.configured("youtube") is False
    result = pub.publish("youtube", "", {"topic": "x"})
    assert result["status"] == "NOT_CONFIGURED"


def test_provider_registry_replace_swaps_implementation():
    reg = ProviderRegistry()

    class Fake:
        def generate_script(self, topic, system_prompt="", character=None):
            return {"title": topic, "scenes": []}

    fake = Fake()
    reg.register("llm", fake)
    assert reg.llm() is fake

    other = Fake()
    reg.replace("llm", other)
    assert reg.llm() is other

def test_still_scene_is_fed_once_so_zoompan_makes_exactly_its_duration(tmp_path, monkeypatch):
    """A looped still made zoompan emit d frames per input frame: a 20 s scene ran ~3 h."""
    import subprocess
    from pathlib import Path
    from adapters.ffmpeg import FFmpegAdapter
    commands = []
    monkeypatch.setattr(FFmpegAdapter, "_executable", lambda self: "ffmpeg")
    def run(command, **kw):
        commands.append(command)
        Path(command[-1]).write_bytes(b"x" * 200)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(FFmpegAdapter, "probe", lambda self, path: {})
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    FFmpegAdapter().assemble(tmp_path / "out.mp4", images=[image, image], durations=[5.0, 20.0])
    command = commands[-1]
    assert "-loop" not in command
    graph = command[command.index("-filter_complex") + 1]
    assert ":d=125:" in graph and ":d=500:" in graph  # duration x 25 fps


def test_cancel_stops_only_the_ffmpeg_of_the_cancelled_native_assembly(tmp_path, monkeypatch):
    """Cancelling a job left the native FFmpeg render running for minutes and kept the node busy."""
    import os
    import worker.service as service
    proc = tmp_path / "proc"
    for pid, command in {"101": b"/usr/bin/ffmpeg\0-y\0/w/final/.video-v1.abcdef12.part.mp4",
                         "102": b"/usr/bin/ffmpeg\0-y\0/w/final/.video-v1.99999999.part.mp4",
                         "103": b"python3\0.video-v1.abcdef12.part.mp4", "self": b"x"}.items():
        (proc / pid).mkdir(parents=True)
        (proc / pid / "cmdline").write_bytes(command)
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    assert service._stop_native_assembly("abcdef1234567890", proc_root=proc) == 1
    assert killed == [101]


def test_request_limit_defaults_to_256_mb_and_is_saved_by_the_administrator(tmp_path, monkeypatch):
    """A finished video (base64 in the result) above ~22 MB hit the old 30 MB limit: 413 forever."""
    import core.request_limit as limit
    monkeypatch.setattr(limit, "config_root", lambda: tmp_path)
    monkeypatch.delenv("MAX_REQUEST_BYTES", raising=False)
    monkeypatch.setattr(limit, "_cached", None)
    assert limit.max_request_bytes() == 256 * 1024 * 1024
    assert limit.save_request_limit(64)["max_request_mb"] == 64
    monkeypatch.setattr(limit, "_cached", None)
    assert limit.max_request_bytes() == 64 * 1024 * 1024  # read back from the saved file
    for bad in (0, 257, "64", True, 1.5):
        with pytest.raises(ValueError):
            limit.save_request_limit(bad)


def test_file_limits_are_saved_and_always_fit_the_request(tmp_path, monkeypatch):
    import core.request_limit as limit
    monkeypatch.setattr(limit, "config_root", lambda: tmp_path)
    monkeypatch.delenv("MAX_REQUEST_BYTES", raising=False)
    monkeypatch.setattr(limit, "_cached", None)
    assert (limit.max_file_bytes(), limit.max_knowledge_bytes()) == (100 * limit.MB, 25 * limit.MB)
    limit.save_request_limit(256, {"max_file_mb": 250, "max_knowledge_mb": 50})
    assert (limit.max_file_bytes(), limit.max_knowledge_bytes()) == (250 * limit.MB, 50 * limit.MB)
    for files in ({"max_file_mb": 251}, {"max_knowledge_mb": 51}, {"max_knowledge_mb": None}, {"max_file_mb": True}):
        with pytest.raises(ValueError):
            limit.save_request_limit(256, files)
    with pytest.raises(ValueError, match="не вміститься"):
        limit.save_request_limit(64, {"max_knowledge_mb": 50})  # base64 of 50 MB needs 67 MB
    assert limit.save_request_limit(41)["max_file_mb"] == 40  # an old client: saved values are kept, but fit
    assert limit.max_knowledge_bytes() == 30 * limit.MB
    assert limit.save_request_limit(256)["max_file_mb"] == 250

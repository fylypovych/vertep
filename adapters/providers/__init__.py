"""Provider Layer — formalized interfaces for all external backends.

Usage::

    from adapters.providers import providers

    tts = providers.tts(provider_name="mock")
    tts.synthesize("text", output_path, 3.0)

    assembly = providers.assembly()
    assembly.assemble(output, images=images, durations=durations)

    compute = providers.compute()
    data, filename, kind = compute.generate_output(workflow, topic, "image")
"""

from __future__ import annotations

import os
from typing import Any
from pathlib import Path

from .base import (
    AssemblyProvider,
    ComputeProvider,
    ImageProvider,
    LipSyncProvider,
    LLMProvider,
    PublisherProvider,
    STTProvider,
    TTSProvider,
    VideoEngine,
    VideoProvider,
)
from .lipsync_backends import MuseTalkProvider
from .stt_backends import FasterWhisperProvider
from .compute_backends import ComfyUIDistributedProvider
from .video_engines import MoneyPrinterEngine, NativeVertepEngine, UnsupportedVideoEngine


# ---------------------------------------------------------------------------
# Default implementations (thin wrappers around existing adapters)
# ---------------------------------------------------------------------------


class DefaultLLMProvider(LLMProvider):
    """Default LLM provider: staged ``ScriptAgent`` over the selected backend.

    The backend (Ollama / OpenAI-compatible) is resolved per call from
    ``VERTEP_LLM_PROVIDER`` through ``adapters.llm_clients``, so a provider
    switch delivered to the Worker applies to the next script task.  An
    unsupported or unusable backend raises ``LLMBackendError``.
    """

    def __init__(self, script_agent: Any = None) -> None:
        self._agent = script_agent

    def generate_script(
        self,
        topic: str,
        system_prompt: str = "",
        character: dict | None = None,
        *,
        revision: str | None = None,
        brief: str | None = None,
        timeout: float | None = None,
        post: Any = None,
        checkpoint: Any = None,
        target_duration: int | None = None,
    ) -> dict:
        from adapters.llm_clients import get_llm_client
        from core.script_agent import ScriptAgent

        client = get_llm_client(purpose="script", timeout=timeout, post=post)
        agent = ScriptAgent(lambda prompt: client.complete(prompt, format_json=True),
                            checkpoint=checkpoint)
        return agent.generate_script(topic, system_prompt, character,
                                     revision=revision, brief=brief,
                                     target_duration=target_duration)

    def complete(
        self,
        prompt: str,
        *,
        model: str | None = None,
        format_json: bool = False,
        stream: bool = False,
        purpose: str | None = None,
        timeout: float | None = None,
        post: Any = None,
        stream_fn: Any = None,
    ) -> str:
        from adapters.llm_clients import get_llm_client

        client = get_llm_client(
            purpose=purpose, model=model, timeout=timeout, post=post, stream_fn=stream_fn
        )
        return client.complete(prompt, format_json=format_json, stream=stream)


class DefaultImageProvider(ImageProvider):
    """Default image provider backed by ComfyUIAdapter."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    def generate(self, workflow_path: str, topic: str) -> tuple[bytes, str]:
        return self._adapter.generate(workflow_path, topic)


class DefaultVideoProvider(VideoProvider):
    """Default video provider backed by ComfyUIAdapter."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    def generate(self, workflow_path: str, topic: str) -> tuple[bytes, str]:
        data, filename, kind = self._adapter.generate_output(
            workflow_path, topic, "video"
        )
        if kind != "video":
            raise RuntimeError(f"Video provider returned unexpected kind: {kind}")
        return data, filename


class DefaultTTSProvider(TTSProvider):
    """Default TTS provider backed by TTSAdapter."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    @property
    def provider(self) -> str:
        return self._adapter.provider

    def configured(self) -> bool:
        return self._adapter.configured()

    def synthesize(
        self,
        text: str,
        output: Path,
        duration: float = 3.0,
        voice: dict | None = None,
    ) -> dict:
        return self._adapter.synthesize(text, output, duration, voice)


class DefaultAssemblyProvider(AssemblyProvider):
    """Default assembly provider backed by FFmpegAdapter."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    def assemble(
        self,
        output: Path,
        image: Path | None = None,
        images: list[Path] | None = None,
        durations: list[float] | None = None,
        audio: Path | None = None,
        music: Path | None = None,
        subtitles: Path | None = None,
        aspect_ratio: str = "16:9",
        preset: str | None = None,
        watermark: Path | None = None,
    ) -> Path:
        return self._adapter.assemble(
            output, image=image, images=images, durations=durations,
            audio=audio, music=music, subtitles=subtitles,
            aspect_ratio=aspect_ratio, preset=preset, watermark=watermark,
        )

    def assemble_clips(
        self,
        output: Path,
        clips: list[Path],
        audio: Path | None = None,
        subtitles: Path | None = None,
        aspect_ratio: str = "16:9",
        preset: str | None = None,
        *,
        music: Path | None = None,
        watermark: Path | None = None,
    ) -> Path:
        return self._adapter.assemble_clips(
            output, clips, audio=audio, subtitles=subtitles,
            aspect_ratio=aspect_ratio, preset=preset, music=music, watermark=watermark,
        )

    def concat_audio(self, sources: list[Path], output: Path) -> Path:
        return self._adapter.concat_audio(sources, output)

    def pre_cut(self, source: Path, duration: float, output: Path) -> Path:
        return self._adapter.pre_cut(source, duration, output)

    def apply_post_step(
        self,
        output: Path,
        video: Path,
        *,
        audio: Path | None = None,
        music: Path | None = None,
        subtitles: Path | None = None,
        aspect_ratio: str = "16:9",
        preset: str | None = None,
        watermark: Path | None = None,
    ) -> Path:
        return self._adapter.apply_post_step(
            output, video, audio=audio, music=music, subtitles=subtitles,
            aspect_ratio=aspect_ratio, preset=preset, watermark=watermark,
        )

    def probe(self, path: Path) -> dict:
        return self._adapter.probe(path)

    def content_duration(self, path: Path) -> float | None:
        measure = getattr(self._adapter, "content_duration", None)
        return measure(path) if callable(measure) else None

class DefaultComputeProvider(ComputeProvider):
    """Default compute provider backed by ComfyUIAdapter."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    def generate_output(
        self,
        workflow_path: str,
        topic: str,
        task_type: str = "image",
        references: list[tuple[str, bytes]] | None = None,
    ) -> tuple[bytes, str, str]:
        if references:
            return self._adapter.generate_output(
                workflow_path, topic, task_type, references=references
            )
        return self._adapter.generate_output(workflow_path, topic, task_type)

    def generate_self_test(self, workflow_path: str) -> tuple[bytes, str, str]:
        return self._adapter.generate_self_test(workflow_path)

    def cancel(self) -> bool:
        return self._adapter.cancel()

    def cancelled_work_finished(self) -> bool:
        return self._adapter.cancelled_work_finished()

    def missing_model(self, name: str) -> bool:
        return self._adapter.missing_checkpoint(name)


class DefaultPublisherProvider(PublisherProvider):
    """Default publisher provider backed by the PUBLISHERS registry."""

    def configured(self, channel: str) -> bool:
        from adapters.publisher import PUBLISHERS

        pub = PUBLISHERS.get(channel)
        return pub is not None and pub.configured()

    def publish(self, channel: str, video_path: str, metadata: dict) -> dict:
        from adapters.publisher import PUBLISHERS

        pub = PUBLISHERS.get(channel)
        if pub is None:
            return {
                "channel": channel,
                "status": "FAILED",
                "error": f"Unknown channel: {channel}",
            }
        return pub.publish(video_path, metadata)

    def available_channels(self) -> list[str]:
        from adapters.publisher import PUBLISHERS

        return list(PUBLISHERS.keys())

    def ready(self, channel: str) -> bool:
        from adapters.publisher import PUBLISHERS
        pub = PUBLISHERS.get(channel)
        if pub is None:
            return False
        return pub.ready()

    def readiness(self, channel: str, targets: list[str] | None = None) -> dict:
        from adapters.publisher import PUBLISHERS
        pub = PUBLISHERS.get(channel)
        if pub is None:
            return {"ready": False, "error": f"Unknown channel: {channel}"}
        if targets is not None and hasattr(pub, "targets_readiness"):
            return pub.targets_readiness(targets)
        return pub.readiness()

    def missing_scopes(self, channel: str) -> list[str]:
        from adapters.publisher import PUBLISHERS
        pub = PUBLISHERS.get(channel)
        if pub is None:
            return []
        return pub.missing_scopes()

    def reconnect(self, channel: str) -> bool:
        from adapters.publisher import PUBLISHERS
        pub = PUBLISHERS.get(channel)
        if pub is None:
            return False
        return pub.reconnect()


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class ProviderRegistry:
    """Central registry for provider implementations.

    Supports both pre-built instances and factory callables (for providers
    that require per-call configuration, e.g. TTS with different backends).
    """

    def __init__(self) -> None:
        self._providers: dict[str, Any] = {}

    def register(self, name: str, provider: Any) -> None:
        """Register a provider instance or factory callable."""
        self._providers[name] = provider

    # -- typed accessors ----------------------------------------------------

    def llm(self) -> LLMProvider:
        return self._providers["llm"]

    def image(self) -> ImageProvider:
        return self._providers["image"]

    def video(self) -> VideoProvider:
        return self._providers["video"]

    def tts(self, provider_name: str | None = None, **kwargs: Any) -> TTSProvider:
        entry = self._providers.get("tts")
        if entry is None:
            raise LookupError("TTS provider not registered")
        if callable(entry) and not isinstance(entry, type):
            return entry(provider_name, **kwargs)
        return entry  # type: ignore[return-value]

    def stt(self, provider_name: str | None = None, **kwargs: Any) -> STTProvider:
        entry = self._providers.get("stt")
        if entry is None:
            raise LookupError("STT provider not registered")
        if callable(entry) and not isinstance(entry, type):
            return entry(provider_name, **kwargs)
        return entry  # type: ignore[return-value]

    def lipsync(self, provider_name: str | None = None, **kwargs: Any) -> LipSyncProvider:
        entry = self._providers.get("lipsync")
        if entry is None:
            raise LookupError("Lip-sync provider not registered")
        if callable(entry) and not isinstance(entry, type):
            return entry(provider_name, **kwargs)
        return entry  # type: ignore[return-value]

    def assembly(self) -> AssemblyProvider:
        return self._providers["assembly"]

    def compute(self) -> ComputeProvider:
        return self._providers["compute"]

    def publisher(self) -> PublisherProvider:
        return self._providers["publisher"]

    def video_engine(self) -> VideoEngine:
        return self._providers["video_engine"]

    def replace(self, name: str, provider: Any) -> None:
        """Replace a registered provider (for testing / runtime swaps)."""
        self._providers[name] = provider


# ---------------------------------------------------------------------------
# Default wiring
# ---------------------------------------------------------------------------


def _create_default_registry() -> ProviderRegistry:
    """Build a registry with the default backend implementations."""
    registry = ProviderRegistry()

    from adapters.comfyui import ComfyUIAdapter
    from adapters.ffmpeg import FFmpegAdapter
    from adapters.tts import TTSAdapter

    # LLM — staged ScriptAgent over the configured backend (resolved per call).
    registry.register("llm", DefaultLLMProvider())

    comfyui = ComfyUIAdapter()
    registry.register("compute", _make_compute())
    registry.register("image", DefaultImageProvider(comfyui))
    registry.register("video", DefaultVideoProvider(comfyui))

    # TTS needs a factory because provider_name varies per character/job.
    registry.register("tts", _make_tts)
    registry.register("stt", _make_stt)
    registry.register("lipsync", _make_lipsync)

    registry.register("assembly", DefaultAssemblyProvider(FFmpegAdapter()))
    registry.register("video_engine", _make_video_engine())
    registry.register("publisher", DefaultPublisherProvider())

    return registry


def _make_compute() -> ComputeProvider:
    """Resolve the compute backend.

    Default is the VertepWorker provider (attached ComfyUIAdapter). The
    ComfyUI-Distributed cluster is used only on explicit opt-in
    (``VERTEP_COMPUTE_PROVIDER=comfyui-distributed``) when a proxy URL is
    configured; otherwise it falls back to the VertepWorker provider.
    """
    from adapters.comfyui import ComfyUIAdapter
    from adapters.providers.compute_backends import ComfyUIDistributedProvider

    provider_name = (
        os.getenv("VERTEP_COMPUTE_PROVIDER", "vertep-worker").lower().strip()
    )
    if provider_name == "comfyui-distributed":
        distributed = ComfyUIDistributedProvider()
        if distributed.configured():
            return distributed
        # Not configured → fall back to VertepWorker.
    return DefaultComputeProvider(ComfyUIAdapter())


def _make_video_engine() -> VideoEngine:
    """Resolve the video assembly engine.

    Default is the native Vertep FFmpeg pipeline (``NativeVertepEngine``). An external
    engine is selected explicitly through ``VERTEP_VIDEO_ENGINE`` and is then *not*
    substituted: a selected engine that has no endpoint yet is still the engine that was
    asked for, so the attempt is refused with a readiness reason instead of being quietly
    assembled by Native (Issue #122 §9.12 — «тихий fallback на Native заборонений»).
    Native remains the default only when no engine was selected at all.
    """
    engine_name = (
        os.getenv("VERTEP_VIDEO_ENGINE", "native").lower().strip()
    )
    if engine_name == "money-printer":
        return MoneyPrinterEngine()
    if engine_name not in {"", "native"}:
        # A persisted engine Vertep no longer ships (e.g. a removed "shortgpt") is
        # refused, not quietly assembled by Native (#456, Issue #122 §9.12).
        return UnsupportedVideoEngine(engine_name)
    return NativeVertepEngine()


def _make_tts(provider_name: str | None = None, **kwargs: Any) -> TTSProvider:
    """Resolve the TTS backend for a provider name.

    Live open-source engines (Piper / Kokoro) are returned directly; everything
    else falls back to the legacy ``TTSAdapter`` (mock / none / placeholder).
    When ``runtime_url`` or ``post`` is supplied by the Worker executor, the
    HTTP TTS runtime provider is returned so all Worker speech requests stay
    behind ``TTSProvider``.
    """
    from adapters.providers.tts_backends import HttpTTSProvider, KokoroProvider, PiperProvider
    from adapters.tts import TTSAdapter

    name = (provider_name or os.getenv("TTS_PROVIDER", "none")).lower().strip()
    if "runtime_url" in kwargs or "post" in kwargs:
        if name == "kokoro" and KokoroProvider().configured():
            return KokoroProvider()
        return HttpTTSProvider(
            url=kwargs.get("runtime_url"),
            provider_name=name,
            post=kwargs.get("post"),
        )
    if name == "piper":
        return PiperProvider()
    if name == "kokoro":
        return KokoroProvider()
    return DefaultTTSProvider(TTSAdapter(provider_name))


def _make_stt(provider_name: str | None = None, **kwargs: Any) -> STTProvider:
    """Resolve the local STT backend (#544)."""
    name = (provider_name or os.getenv("STT_PROVIDER", "faster-whisper")).lower().strip()
    if name in {"", "faster-whisper", "whisper"}:
        return FasterWhisperProvider(**kwargs)
    raise ValueError(f"Unsupported STT provider: {name}")


def _make_lipsync(provider_name: str | None = None, **kwargs: Any) -> LipSyncProvider:
    """Resolve the local GPU lip-sync backend (#551)."""
    name = (provider_name or os.getenv("LIPSYNC_PROVIDER", "musetalk")).lower().strip()
    if name in {"", "musetalk"}:
        return MuseTalkProvider(**kwargs)
    raise ValueError(f"Unsupported lip-sync provider: {name}")


def provider_matrix() -> dict[str, dict]:
    """Describe the currently active backend matrix (no network I/O).

    Used by the Web UI (Settings → Engines) and ``/api/status``. Each slot
    exposes:

    - ``backend`` — active backend name;
    - ``options`` — known alternative backends;
    - ``env`` — controlling environment variable;
    - ``configured`` — whether the active backend is considered configured.

    The publisher slot additionally exposes per-platform ``configured`` flags
    under ``platforms``. All checks are local (env / object state), no HTTP.
    """
    from adapters.providers.compute_backends import ComfyUIDistributedProvider
    from adapters.providers.tts_backends import KokoroProvider, PiperProvider
    from adapters.providers.video_engines import MoneyPrinterEngine

    matrix: dict[str, dict] = {}

    # LLM
    # i.0.0.4.79: the same readiness rule as the executor; an unknown backend is
    # shown as itself and not configured, never masked as a ready Ollama.
    from adapters.llm_clients import backend_readiness

    llm_name, llm_configured = backend_readiness()
    matrix["llm"] = {
        "backend": llm_name,
        "options": ["ollama", "openai"],
        "env": "VERTEP_LLM_PROVIDER",
        "configured": llm_configured,
    }

    # TTS — default backend from env (per-character provider may override).
    tts_name = os.getenv("TTS_PROVIDER", "none").lower().strip()
    if tts_name == "piper":
        tts_backend = "piper"
        # This is configuration, not readiness. The Worker verifies the
        # actual hybrid TTS runtime before acknowledging activation.
        tts_configured = PiperProvider().configured() or bool(os.getenv("TTS_URL", "").strip())
    elif tts_name == "kokoro":
        tts_backend, tts_configured = "kokoro", KokoroProvider().configured()
    else:
        tts_backend, tts_configured = tts_name, True
    matrix["tts"] = {
        "backend": tts_backend,
        "options": ["none", "mock", "piper", "kokoro", "espeak-ng"],
        "env": "TTS_PROVIDER",
        "configured": tts_configured,
    }

    # STT — optional local faster-whisper runtime (#544).
    stt_name = os.getenv("STT_PROVIDER", "faster-whisper").lower().strip() or "faster-whisper"
    matrix["stt"] = {
        "backend": stt_name,
        "options": ["faster-whisper"],
        "env": "STT_URL",
        "configured": FasterWhisperProvider().configured() if stt_name == "faster-whisper" else False,
    }

    # Lip-sync — optional local MuseTalk GPU runtime (#551).
    lipsync_name = os.getenv("LIPSYNC_PROVIDER", "musetalk").lower().strip() or "musetalk"
    matrix["lipsync"] = {
        "backend": lipsync_name,
        "options": ["musetalk"],
        "env": "MUSETALK_URL",
        "configured": MuseTalkProvider().configured() if lipsync_name == "musetalk" else False,
    }

    # Compute — GPU image/video share the same backend.
    compute_name = (
        os.getenv("VERTEP_COMPUTE_PROVIDER", "vertep-worker").lower().strip()
    )
    if compute_name == "comfyui-distributed":
        dist_configured = ComfyUIDistributedProvider().configured()
        compute_active = (
            "comfyui-distributed" if dist_configured else "vertep-worker"
        )
        compute_configured = dist_configured
    else:
        compute_active, compute_configured = "vertep-worker", True
    compute_slot = {
        "backend": compute_active,
        "options": ["vertep-worker", "comfyui-distributed"],
        "env": "VERTEP_COMPUTE_PROVIDER",
        "configured": compute_configured,
    }
    matrix["compute"] = compute_slot
    matrix["image"] = dict(compute_slot)
    matrix["video"] = dict(compute_slot)

    # Assembly — always the native FFmpeg pipeline.
    matrix["assembly"] = {
        "backend": "ffmpeg",
        "options": ["ffmpeg"],
        "env": "—",
        "configured": True,
    }

    # Video engine — final render driver (defaults to native).
    engine_name = (
        os.getenv("VERTEP_VIDEO_ENGINE", "native").lower().strip()
    )
    if engine_name == "money-printer":
        engine_configured = MoneyPrinterEngine().configured()
        engine_active = "money-printer"
    elif engine_name not in {"", "native"}:
        # Unsupported selection stays visible as selected and not configured (#456).
        engine_active, engine_configured = engine_name, False
    else:
        engine_active, engine_configured = "native", True
    matrix["video_engine"] = {
        # The selection is reported as the active backend even when it is not configured:
        # a display that answered "native" here would show the operator an engine that
        # was never applied while their own selection silently assembled the job
        # (Issue #122 §9.12, P8 «відображений вибір має відповідати реально застосованому»).
        "backend": engine_active,
        "selected": engine_active,
        "options": ["native", "money-printer"],
        "env": "VERTEP_VIDEO_ENGINE",
        "configured": engine_configured,
    }

    # Publisher — official platform adapters behind PublisherProvider.
    from adapters.publisher import PUBLISHERS
    publisher = DefaultPublisherProvider()
    publisher_options: dict[str, dict] = {}
    for channel in publisher.available_channels():
        pub = PUBLISHERS.get(channel)
        entry: dict[str, object] = {
            "configured": publisher.configured(channel),
            "ready": pub.ready() if pub else False,
            "required_scopes": getattr(pub, "required_scopes", []),
            "missing_scopes": pub.missing_scopes() if pub else [],
        }
        publisher_options[channel] = entry
    matrix["publisher"] = {
        "backend": "vertep-official",
        "configured": any(entry["configured"] for entry in publisher_options.values()),
        "options": list(publisher_options),
        "env": "PUBLISHER_MOCK / platform credentials",
        "platforms": publisher_options,
    }

    return matrix


# ---------------------------------------------------------------------------
# Module-level singleton (lazy)
# ---------------------------------------------------------------------------

_providers: ProviderRegistry | None = None


def get_providers() -> ProviderRegistry:
    """Return the global provider registry (created on first call)."""
    global _providers
    if _providers is None:
        _providers = _create_default_registry()
    return _providers


class _LazyProviders:
    """Proxy that defers registry creation until first attribute access."""

    def __getattr__(self, name: str) -> Any:
        return getattr(get_providers(), name)


providers: ProviderRegistry = _LazyProviders()  # type: ignore[assignment]


__all__ = [
    "providers",
    "get_providers",
    "provider_matrix",
    "ProviderRegistry",
    # ABCs
    "LLMProvider",
    "ImageProvider",
    "VideoProvider",
    "TTSProvider",
    "STTProvider",
    "LipSyncProvider",
    "AssemblyProvider",
    "ComputeProvider",
    "PublisherProvider",
    "VideoEngine",
    # Defaults
    "DefaultLLMProvider",
    "DefaultImageProvider",
    "DefaultVideoProvider",
    "DefaultTTSProvider",
    "FasterWhisperProvider",
    "MuseTalkProvider",
    "DefaultAssemblyProvider",
    "DefaultComputeProvider",
    "DefaultPublisherProvider",
    "ComfyUIDistributedProvider",
    "NativeVertepEngine",
    "MoneyPrinterEngine",
    "UnsupportedVideoEngine",
]

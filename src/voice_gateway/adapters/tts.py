"""Text-to-speech adapters — Kokoro, ElevenLabs (with Kokoro fallback) and null stub."""

from __future__ import annotations

import asyncio
import logging
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx

from voice_gateway.config import Settings
from voice_gateway.text import strip_markdown_for_tts

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TTSResult:
    path: Path
    mime_type: str
    duration_s: float
    backend: str


@runtime_checkable
class TTSAdapter(Protocol):
    async def synthesize(
        self,
        text: str,
        *,
        turn_id: str,
        out_path: Path,
        clip_id: str = "main",
    ) -> TTSResult: ...

    async def warmup(self) -> None: ...


def _write_silent_wav(path: Path, duration_s: float = 0.25, sample_rate: int = 24_000) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(sample_rate * duration_s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return duration_s


class NullTTSAdapter:
    """CI / dev stub — no Kokoro models required."""

    async def synthesize(
        self,
        text: str,
        *,
        turn_id: str,
        out_path: Path,
        clip_id: str = "main",
    ) -> TTSResult:
        clean = strip_markdown_for_tts(text)
        duration = min(0.5, 0.05 + len(clean) * 0.02)
        dur = await asyncio.to_thread(_write_silent_wav, out_path, duration)
        return TTSResult(path=out_path, mime_type="audio/wav", duration_s=dur, backend="null")

    async def warmup(self) -> None:
        return


class KokoroTTSAdapter:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._kokoro = None
        self._lock = asyncio.Lock()

    def _ensure_loaded(self) -> None:
        if self._kokoro is not None:
            return
        model = self._settings.kokoro_model_path
        voices = self._settings.kokoro_voices_path
        if not model.is_file():
            raise FileNotFoundError(f"Kokoro model not found: {model}")
        if not voices.is_file():
            raise FileNotFoundError(f"Kokoro voices not found: {voices}")

        from kokoro_onnx import Kokoro

        self._kokoro = Kokoro(str(model), str(voices))
        logger.info("Kokoro TTS loaded voice=%s", self._settings.kokoro_voice)

    def _synthesize_sync(self, text: str, out_path: Path) -> TTSResult:
        import soundfile as sf

        self._ensure_loaded()
        assert self._kokoro is not None

        clean = strip_markdown_for_tts(text)
        if not clean:
            dur = _write_silent_wav(out_path, 0.1)
            return TTSResult(path=out_path, mime_type="audio/wav", duration_s=dur, backend="kokoro")

        t0 = time.monotonic()
        samples, sample_rate = self._kokoro.create(
            clean,
            voice=self._settings.kokoro_voice,
            speed=self._settings.kokoro_speed,
            lang=self._settings.kokoro_lang,
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_path), samples, sample_rate)
        duration_s = len(samples) / float(sample_rate)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        logger.debug("kokoro synthesized %d chars in %dms", len(clean), elapsed_ms)
        return TTSResult(
            path=out_path,
            mime_type="audio/wav",
            duration_s=duration_s,
            backend="kokoro",
        )

    async def synthesize(
        self,
        text: str,
        *,
        turn_id: str,
        out_path: Path,
        clip_id: str = "main",
    ) -> TTSResult:
        async with self._lock:
            return await asyncio.to_thread(self._synthesize_sync, text, out_path)

    async def warmup(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._ensure_loaded)


_ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
_ELEVENLABS_SAMPLE_RATE = 24_000


def _write_pcm_wav(path: Path, pcm: bytes, sample_rate: int) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return len(pcm) / 2 / float(sample_rate)


class ElevenLabsTTSAdapter:
    """ElevenLabs speech in the configured voice, written as WAV.

    Any failure (HTTP error, exhausted quota, timeout, empty audio) falls back
    to the wrapped adapter, so a turn always gets audio. Logs carry the turn id
    and status, never the text.
    """

    def __init__(
        self,
        settings: Settings,
        fallback: TTSAdapter,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not settings.elevenlabs_api_key or not settings.elevenlabs_voice_id:
            raise ValueError(
                "TTS_BACKEND=elevenlabs needs ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID"
            )
        self._settings = settings
        self._fallback = fallback
        self._transport = transport

    async def _request(self, text: str) -> bytes:
        url = _ELEVENLABS_URL.format(voice_id=self._settings.elevenlabs_voice_id)
        async with httpx.AsyncClient(
            timeout=self._settings.elevenlabs_timeout_s, transport=self._transport
        ) as client:
            resp = await client.post(
                url,
                params={"output_format": f"pcm_{_ELEVENLABS_SAMPLE_RATE}"},
                headers={"xi-api-key": self._settings.elevenlabs_api_key or ""},
                json={"text": text, "model_id": self._settings.elevenlabs_model_id},
            )
        if resp.status_code != 200:
            raise RuntimeError(f"elevenlabs http {resp.status_code}")
        if len(resp.content) < 2:
            raise RuntimeError("elevenlabs returned no audio")
        return resp.content

    async def synthesize(
        self,
        text: str,
        *,
        turn_id: str,
        out_path: Path,
        clip_id: str = "main",
    ) -> TTSResult:
        clean = strip_markdown_for_tts(text)
        if not clean:
            dur = await asyncio.to_thread(_write_silent_wav, out_path, 0.1)
            return TTSResult(
                path=out_path, mime_type="audio/wav", duration_s=dur, backend="elevenlabs"
            )
        t0 = time.monotonic()
        try:
            pcm = await self._request(clean)
        except Exception as exc:  # noqa: BLE001 - any failure falls back to local speech
            reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            logger.warning(
                "elevenlabs tts failed turn=%s clip=%s: %s; using fallback",
                turn_id,
                clip_id,
                reason,
            )
            return await self._fallback.synthesize(
                text, turn_id=turn_id, out_path=out_path, clip_id=clip_id
            )
        duration_s = await asyncio.to_thread(_write_pcm_wav, out_path, pcm, _ELEVENLABS_SAMPLE_RATE)
        logger.info(
            "elevenlabs tts turn=%s clip=%s chars=%d ms=%d",
            turn_id,
            clip_id,
            len(clean),
            int((time.monotonic() - t0) * 1000),
        )
        return TTSResult(
            path=out_path, mime_type="audio/wav", duration_s=duration_s, backend="elevenlabs"
        )

    async def warmup(self) -> None:
        await self._fallback.warmup()


def build_tts_adapter(settings: Settings) -> TTSAdapter:
    backend = settings.tts_backend.lower()
    if backend == "null":
        return NullTTSAdapter()
    if backend == "kokoro":
        return KokoroTTSAdapter(settings)
    if backend == "elevenlabs":
        return ElevenLabsTTSAdapter(settings, KokoroTTSAdapter(settings))
    raise ValueError(f"unknown TTS_BACKEND: {settings.tts_backend}")

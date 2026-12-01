import pytest

from voice_gateway.adapters.tts import NullTTSAdapter
from voice_gateway.text import strip_markdown_for_tts


@pytest.mark.asyncio
async def test_null_tts_writes_wav(tmp_path):
    adapter = NullTTSAdapter()
    out = tmp_path / "main.wav"
    result = await adapter.synthesize("**Hello** world", turn_id="t1", out_path=out)
    assert result.path.is_file()
    assert result.backend == "null"
    assert result.mime_type == "audio/wav"


def test_strip_markdown():
    assert strip_markdown_for_tts("**Hi** [link](http://x.com)") == "Hi link"


# --- ElevenLabs -------------------------------------------------------------

import json  # noqa: E402
import logging  # noqa: E402
import wave  # noqa: E402

import httpx  # noqa: E402

from voice_gateway.adapters.tts import ElevenLabsTTSAdapter, build_tts_adapter  # noqa: E402
from voice_gateway.config import Settings  # noqa: E402

VOICE = "synthvoice000000000000"
SECRET = "sk_synthetic_key_for_tests"


class _RecordingFallback(NullTTSAdapter):
    def __init__(self):
        self.calls = []

    async def synthesize(self, text, *, turn_id, out_path, clip_id="main"):
        self.calls.append((text, turn_id, clip_id))
        return await super().synthesize(text, turn_id=turn_id, out_path=out_path, clip_id=clip_id)


def _settings(**overrides):
    values = {
        "TTS_BACKEND": "elevenlabs",
        "ELEVENLABS_API_KEY": SECRET,
        "ELEVENLABS_VOICE_ID": VOICE,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _adapter(handler, fallback=None, **overrides):
    fallback = fallback or _RecordingFallback()
    transport = httpx.MockTransport(handler)
    return ElevenLabsTTSAdapter(_settings(**overrides), fallback, transport=transport), fallback


@pytest.mark.asyncio
async def test_elevenlabs_writes_wav_in_the_configured_voice(tmp_path):
    seen = {}
    pcm = b"\x01\x00" * 24_000  # one second at 24 kHz, 16-bit mono

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("xi-api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=pcm)

    adapter, fallback = _adapter(handler)
    out = tmp_path / "main.wav"
    result = await adapter.synthesize("**Hello** there", turn_id="t1", out_path=out)

    assert result.backend == "elevenlabs" and result.mime_type == "audio/wav"
    assert result.duration_s == pytest.approx(1.0)
    assert f"/v1/text-to-speech/{VOICE}" in seen["url"] and "output_format=pcm_24000" in seen["url"]
    assert seen["key"] == SECRET
    assert seen["body"] == {"text": "Hello there", "model_id": "eleven_flash_v2_5"}
    with wave.open(str(out)) as wf:
        assert (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (24_000, 1, 2)
        assert wf.getnframes() == 24_000
    assert fallback.calls == []


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(401, json={"detail": {"status": "quota_exceeded"}}),
        lambda request: httpx.Response(200, content=b""),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=request)),
    ],
    ids=["http-error", "empty-audio", "timeout"],
)
@pytest.mark.asyncio
async def test_elevenlabs_failure_falls_back_to_local_speech(tmp_path, handler):
    adapter, fallback = _adapter(handler)
    out = tmp_path / "main.wav"
    result = await adapter.synthesize("Hello there", turn_id="t2", out_path=out, clip_id="main")
    assert fallback.calls == [("Hello there", "t2", "main")]
    assert result.backend == "null"
    assert out.is_file()


@pytest.mark.asyncio
async def test_elevenlabs_never_logs_the_spoken_text_or_key(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    adapter, _ = _adapter(lambda request: httpx.Response(500))
    await adapter.synthesize(
        "a private synthetic sentence", turn_id="t3", out_path=tmp_path / "a.wav"
    )
    adapter2, _ = _adapter(lambda request: httpx.Response(200, content=b"\x00\x00" * 10))
    await adapter2.synthesize(
        "another private synthetic sentence", turn_id="t4", out_path=tmp_path / "b.wav"
    )
    text = caplog.text
    assert "private synthetic sentence" not in text
    assert SECRET not in text
    assert "t3" in text and "t4" in text


@pytest.mark.asyncio
async def test_elevenlabs_empty_text_makes_no_request(tmp_path):
    def handler(request):
        raise AssertionError("no request expected")

    adapter, fallback = _adapter(handler)
    result = await adapter.synthesize("   ", turn_id="t5", out_path=tmp_path / "s.wav")
    assert result.path.is_file() and fallback.calls == []


@pytest.mark.parametrize("missing", ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"])
def test_elevenlabs_backend_requires_key_and_voice(missing):
    with pytest.raises(ValueError):
        build_tts_adapter(_settings(**{missing: ""}))


def test_build_tts_adapter_selects_elevenlabs_with_kokoro_fallback():
    adapter = build_tts_adapter(_settings())
    assert isinstance(adapter, ElevenLabsTTSAdapter)
    assert type(adapter._fallback).__name__ == "KokoroTTSAdapter"


def test_settings_repr_hides_the_key():
    assert SECRET not in repr(_settings())

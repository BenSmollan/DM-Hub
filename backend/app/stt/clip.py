"""One-shot transcription of a short clip (push-to-talk commands), with the configured provider."""
from __future__ import annotations

import asyncio
import io
import wave

import numpy as np

from ..config import env
from .base import SAMPLE_RATE, STTUnavailable


def to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


async def transcribe_clip(pcm: bytes, settings: dict, vocab: list[str]) -> tuple[str, str]:
    """Returns (text, provider)."""
    from . import effective_provider
    provider = effective_provider(settings)
    if provider == "deepgram":
        if not env.deepgram_api_key:
            raise STTUnavailable("DEEPGRAM_API_KEY is not set")
        import httpx
        params = [("model", settings["stt_model"]), ("smart_format", "true"), ("language", settings.get("stt_language", "en"))]
        params += [("keyterm", t) for t in vocab[:100]] if settings["stt_model"].startswith("nova-3") else []
        url = env.deepgram_url.replace("wss://", "https://").replace("ws://", "http://")
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(url, params=params, content=to_wav(pcm),
                             headers={"Authorization": f"Token {env.deepgram_api_key}", "Content-Type": "audio/wav"})
        r.raise_for_status()
        alt = r.json()["results"]["channels"][0]["alternatives"][0]
        return alt.get("transcript", "").strip(), "deepgram"
    if provider == "whisper":
        from .whisper_local import _load_model
        audio = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0

        def run():
            model = _load_model(settings["whisper_model"], settings["whisper_device"])
            segs, _ = model.transcribe(audio, language=settings.get("stt_language", "en"),
                                       initial_prompt=", ".join(vocab[:80]) or None, beam_size=1, vad_filter=True)
            return " ".join(s.text.strip() for s in segs).strip()
        return await asyncio.to_thread(run), "whisper"
    from .mock import SCRIPT
    return (SCRIPT.popleft()[1] if SCRIPT else ""), "mock"

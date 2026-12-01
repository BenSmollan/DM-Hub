from __future__ import annotations

from ..config import env
from .base import STTBackend, STTResult, STTUnavailable

PROVIDERS = {
    "auto": {"label": "Automatic (Deepgram with a key, otherwise free local Whisper)", "cloud": False, "destination": ""},
    "deepgram": {"label": "Deepgram Nova (cloud, diarization)", "cloud": True, "destination": "Deepgram (api.deepgram.com)"},
    "whisper": {"label": "faster-whisper (local, offline)", "cloud": False, "destination": "this laptop"},
    "mock": {"label": "Mock (scripted, for testing)", "cloud": False, "destination": "nowhere"},
}


def effective_provider(settings: dict) -> str:
    p = settings.get("stt_provider", "auto")
    if p == "auto":
        return "deepgram" if env.deepgram_api_key else "whisper"
    return p


def make_backend(settings: dict, vocab: list[str]) -> STTBackend:
    provider = effective_provider(settings)
    common = {"vocab": vocab, "language": settings.get("stt_language", "en")}
    if provider == "deepgram":
        from .deepgram import DeepgramSTT
        return DeepgramSTT(api_key=env.deepgram_api_key, url=env.deepgram_url, model=settings["stt_model"], **common)
    if provider == "whisper":
        from .whisper_local import WhisperSTT
        return WhisperSTT(model_size=settings["whisper_model"], device=settings["whisper_device"], **common)
    if provider == "mock":
        from .mock import MockSTT
        return MockSTT(**common)
    raise STTUnavailable(f"Unknown STT provider '{provider}'")


__all__ = ["STTBackend", "STTResult", "STTUnavailable", "make_backend", "effective_provider", "PROVIDERS"]

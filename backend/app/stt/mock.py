"""Scripted backend for tests and demos without a microphone or API key.

Each burst of speech (ended by `end_of_speech`) yields the next scripted line.
Script entries are (speaker_label, text). Interim text is emitted every
~second of audio so the UI's live preview can be exercised.
"""
from __future__ import annotations

from collections import deque

from .base import SAMPLE_RATE, STTBackend, STTResult

SCRIPT: deque[tuple[int | None, str]] = deque()  # shared queue; tests/dev endpoint push into it


class MockSTT(STTBackend):
    name = "mock"
    supports_diarization = True

    def __init__(self, **kw):
        super().__init__(**kw)
        self._samples = 0
        self._burst_start: float | None = None
        self._last_interim = 0

    async def open(self) -> None:
        pass

    async def send(self, pcm: bytes) -> None:
        if self._burst_start is None:
            self._burst_start = self._samples / SAMPLE_RATE
        self._samples += len(pcm) // 2
        if self._samples - self._last_interim >= SAMPLE_RATE:
            self._last_interim = self._samples
            self._emit(STTResult("…", False, self._burst_start, self._samples / SAMPLE_RATE))

    async def end_of_speech(self) -> None:
        if self._burst_start is None:
            return
        speaker, text = SCRIPT.popleft() if SCRIPT else (0, "(speech)")
        self._emit(STTResult(text, True, self._burst_start, self._samples / SAMPLE_RATE, speaker, 0.99))
        self._burst_start = None

    async def close(self) -> None:
        await self.end_of_speech()
        self._emit(None)

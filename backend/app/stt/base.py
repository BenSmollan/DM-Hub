"""Speech-to-text backend interface.

A backend instance is one streaming "epoch": opened when speech starts,
closed after a stretch of silence. The audio pipeline only sends it voiced
audio (silence is skipped to save money), and calls `end_of_speech()` when a
pause begins so backends can finalise quickly.

Timestamps in results are seconds of *audio sent to this backend*; the
pipeline maps them back to channel time.
"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator

SAMPLE_RATE = 16000  # all backends receive 16 kHz mono PCM16 little-endian


@dataclass
class STTResult:
    text: str
    is_final: bool
    start: float = 0.0
    end: float = 0.0
    speaker: int | None = None       # diarization label (per epoch), if supported
    confidence: float | None = None
    words: list | None = None        # [(text, start, end)] in stream seconds, if the engine gives them


class STTUnavailable(RuntimeError):
    """Configuration problem (e.g. missing key). Do not retry until settings change."""


class STTBackend(ABC):
    name: str = "base"
    supports_diarization: bool = False
    cloud: bool = False          # audio leaves the laptop
    destination: str = "this laptop"

    def __init__(self, *, vocab: list[str], language: str = "en", **opts):
        self.vocab = vocab
        self.language = language
        self.opts = opts
        self._queue: asyncio.Queue[STTResult | None] = asyncio.Queue()

    @abstractmethod
    async def open(self) -> None: ...

    @abstractmethod
    async def send(self, pcm: bytes) -> None: ...

    async def end_of_speech(self) -> None:
        """Hint that the speaker paused. Default: nothing."""

    @abstractmethod
    async def close(self) -> None:
        """Flush remaining results, then end the results() iterator."""

    async def results(self) -> AsyncIterator[STTResult]:
        while True:
            r = await self._queue.get()
            if r is None:
                return
            yield r

    def _emit(self, r: STTResult | None) -> None:
        self._queue.put_nowait(r)

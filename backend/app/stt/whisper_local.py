"""Local faster-whisper backend: fully offline, no diarization, no interim text.

Audio is buffered per utterance and transcribed when the pipeline signals a
pause (or the buffer passes MAX_UTTERANCE_S). The vocabulary is passed as
Whisper's `initial_prompt`, which biases spelling of names.
"""
from __future__ import annotations

import asyncio
import logging
from functools import lru_cache

import numpy as np

from .base import SAMPLE_RATE, STTBackend, STTResult, STTUnavailable

log = logging.getLogger(__name__)
MAX_UTTERANCE_S = 20


@lru_cache(maxsize=2)
def _load_model(size: str, device: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise STTUnavailable("faster-whisper is not installed (pip install -e '.[whisper]')") from e
    compute = "int8" if device in ("cpu", "auto") else "float16"
    return WhisperModel(size, device=device, compute_type=compute)


class WhisperSTT(STTBackend):
    name = "whisper"

    def __init__(self, *, model_size: str = "small.en", device: str = "auto", **kw):
        super().__init__(**kw)
        self.model_size, self.device = model_size, device
        self._buf = bytearray()
        self._buf_start = 0.0      # stream time of first buffered sample
        self._sent = 0             # samples received so far
        self._lock = asyncio.Lock()
        self._pending: set[asyncio.Task] = set()

    async def open(self) -> None:
        await asyncio.to_thread(_load_model, self.model_size, self.device)  # may download on first use

    async def send(self, pcm: bytes) -> None:
        if not self._buf:
            self._buf_start = self._sent / SAMPLE_RATE
        self._buf += pcm
        self._sent += len(pcm) // 2
        if len(self._buf) >= MAX_UTTERANCE_S * SAMPLE_RATE * 2:
            self._flush()

    async def end_of_speech(self) -> None:
        self._flush()

    def _flush(self) -> None:
        if len(self._buf) < SAMPLE_RATE * 2 * 0.3:  # < 0.3 s: ignore clicks
            self._buf.clear()
            return
        audio, start = bytes(self._buf), self._buf_start
        self._buf.clear()
        t = asyncio.create_task(self._transcribe(audio, start))
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    async def _transcribe(self, audio: bytes, start: float) -> None:
        async with self._lock:  # one decode at a time keeps CPU predictable and order stable
            pcm = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
            prompt = ", ".join(self.vocab[:80]) or None

            def run():
                model = _load_model(self.model_size, self.device)
                segs, _ = model.transcribe(pcm, language=self.language, initial_prompt=prompt,
                                           beam_size=1, vad_filter=False, condition_on_previous_text=False)
                return [(s.text.strip(), s.start, s.end, s.avg_logprob) for s in segs]

            try:
                segs = await asyncio.to_thread(run)
            except Exception as e:
                log.error("whisper failed: %s", e)
                return
            text = " ".join(s[0] for s in segs if s[0]).strip()
            if text:
                conf = float(np.exp(np.mean([s[3] for s in segs]))) if segs else None
                self._emit(STTResult(text, True, start, start + len(pcm) / SAMPLE_RATE, None, conf))

    async def close(self) -> None:
        self._flush()
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        self._emit(None)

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


PHANTOMS = ("thank you", "thanks for watching", "thank you for watching", "please subscribe", "subscribe",
            "see you in the next", "bye", "you", "so", "all right", "okay", "the end")


def _real_speech(seg) -> bool:
    """Whisper invents short phrases in near-silence ("Thank you.", "All right.", "So."). Drop a segment when
    Whisper itself doubts it: probably not speech, or short and unsure, or a known phantom phrase it isn't
    confident about. A confident short answer ("No.") from a player is kept."""
    import re
    text = re.sub(r"[^a-z0-9' ]", "", seg.text.lower()).strip()
    n = len(text.split())
    if seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.8:
        return False
    if n <= 3 and (seg.no_speech_prob > 0.35 or seg.avg_logprob < -0.75):
        return False
    if any(text == p or text.startswith(p + " ") and n <= 6 for p in PHANTOMS) and \
            (seg.no_speech_prob > 0.15 or seg.avg_logprob < -0.45):
        return False
    return bool(text)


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
                # Whisper's speech detector skips the gaps (where it would otherwise invent "Okay. Bye.") and
                # gives it clean pauses to cut sentences at, which is where speakers usually change
                segs, _ = model.transcribe(pcm, language=self.language, initial_prompt=prompt, word_timestamps=True,
                                           beam_size=1, vad_filter=True,
                                           vad_parameters={"min_silence_duration_ms": 300, "speech_pad_ms": 150},
                                           condition_on_previous_text=False)
                return [(s.text.strip(), s.start, s.end, s.avg_logprob,
                         [(w.word.strip(), w.start, w.end) for w in (s.words or []) if w.word.strip()])
                        for s in segs if _real_speech(s)]

            try:
                segs = await asyncio.to_thread(run)
            except Exception as e:
                log.error("whisper failed: %s", e)
                return
            # one line per sentence-ish segment (people at a table talk straight after each other, so one
            # stretch of speech often holds several speakers); very short bits join the next segment
            groups: list[list] = []
            for sg in segs:
                if not sg[0]:
                    continue
                if groups and groups[-1][-1][2] - groups[-1][0][1] < 1.0:
                    groups[-1].append(sg)
                else:
                    groups.append([sg])
            if not groups:                       # nothing said: still tell the app this stretch is done
                self._emit(STTResult("", True, start, start + len(pcm) / SAMPLE_RATE))
            for g in groups:
                text = " ".join(x[0] for x in g).strip()
                if not text:
                    continue
                conf = float(np.exp(np.mean([x[3] for x in g])))
                words = [(w, start + a, start + b) for x in g for (w, a, b) in x[4]]
                self._emit(STTResult(text, True, start + g[0][1], start + min(g[-1][2], len(pcm) / SAMPLE_RATE),
                                     None, conf, words or None))

    async def close(self) -> None:
        self._flush()
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        self._emit(None)

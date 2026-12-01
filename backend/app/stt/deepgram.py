"""Deepgram streaming STT (default cloud backend): interim results + diarization + keyterm boosting.

Billing is per second of audio streamed, and the pipeline never streams
silence; between bursts we send KeepAlive and the pipeline closes the
socket after `idle_close_s` of quiet.
"""
from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import urlencode

from websockets.asyncio.client import connect

from .base import SAMPLE_RATE, STTBackend, STTResult, STTUnavailable

log = logging.getLogger(__name__)

MAX_KEYTERMS = 100


class DeepgramSTT(STTBackend):
    name = "deepgram"
    supports_diarization = True
    cloud = True
    destination = "Deepgram (api.deepgram.com)"

    def __init__(self, *, api_key: str, url: str, model: str = "nova-3", **kw):
        super().__init__(**kw)
        self.api_key, self.url, self.model = api_key, url, model
        self.ws = None
        self._reader: asyncio.Task | None = None
        self._keepalive: asyncio.Task | None = None
        self._last_send = 0.0

    def build_url(self) -> str:
        params: list[tuple[str, str]] = [
            ("model", self.model), ("language", self.language), ("encoding", "linear16"),
            ("sample_rate", str(SAMPLE_RATE)), ("channels", "1"), ("diarize", "true"),
            ("interim_results", "true"), ("punctuate", "true"), ("smart_format", "true"),
            ("endpointing", "300"), ("utterance_end_ms", "1000"),
        ]
        terms = [t for t in self.vocab if t.strip()][:MAX_KEYTERMS]
        if self.model.startswith("nova-3"):
            params += [("keyterm", t) for t in terms]
        else:  # nova-2 and older use weighted keywords
            params += [("keywords", f"{t}:2") for t in terms]
        return f"{self.url}?{urlencode(params)}"

    async def open(self) -> None:
        if not self.api_key:
            raise STTUnavailable("DEEPGRAM_API_KEY is not set")
        self.ws = await connect(self.build_url(), additional_headers={"Authorization": f"Token {self.api_key}"},
                                open_timeout=8, max_size=2**22)
        self._reader = asyncio.create_task(self._read())
        self._keepalive = asyncio.create_task(self._keep_alive())

    async def send(self, pcm: bytes) -> None:
        await self.ws.send(pcm)
        self._last_send = asyncio.get_running_loop().time()

    async def end_of_speech(self) -> None:
        if self.ws:  # ask Deepgram to finalise what it has now instead of waiting
            await self.ws.send(json.dumps({"type": "Finalize"}))

    async def _keep_alive(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(4)
            if loop.time() - self._last_send > 4:
                await self.ws.send(json.dumps({"type": "KeepAlive"}))

    async def _read(self) -> None:
        try:
            async for msg in self.ws:
                if isinstance(msg, bytes):
                    continue
                for r in parse_results(json.loads(msg)):
                    self._emit(r)
        except Exception as e:  # connection dropped: pipeline sees iterator end and reconnects
            log.warning("deepgram read ended: %s", e)
        finally:
            self._emit(None)

    async def close(self) -> None:
        if self._keepalive:
            self._keepalive.cancel()
        if self.ws:
            try:
                await self.ws.send(json.dumps({"type": "CloseStream"}))
                if self._reader:
                    await asyncio.wait_for(asyncio.shield(self._reader), timeout=4)
            except Exception:
                pass
            await self.ws.close()
        elif not self._reader:
            self._emit(None)


def parse_results(msg: dict) -> list[STTResult]:
    """Turn one Deepgram message into results, splitting finals into per-speaker runs."""
    if msg.get("type") != "Results":
        return []
    alts = (msg.get("channel") or {}).get("alternatives") or []
    if not alts or not alts[0].get("transcript", "").strip():
        return []
    alt, is_final = alts[0], bool(msg.get("is_final"))
    words = alt.get("words") or []
    if not is_final or not words:
        start = float(msg.get("start", 0))
        return [STTResult(alt["transcript"], is_final, start, start + float(msg.get("duration", 0)),
                          words[0].get("speaker") if words else None, alt.get("confidence"))]
    runs: list[STTResult] = []
    for w in words:
        spk = w.get("speaker")
        token = w.get("punctuated_word") or w["word"]
        if runs and runs[-1].speaker == spk:
            r = runs[-1]
            r.text += " " + token
            r.end = float(w["end"])
            r.confidence = min(r.confidence or 1.0, float(w.get("confidence", 1.0)))
        else:
            runs.append(STTResult(token, True, float(w["start"]), float(w["end"]), spk, float(w.get("confidence", 1.0))))
    return runs

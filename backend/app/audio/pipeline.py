"""Audio channels → STT.

One AudioChannel per input (laptop/room mic, each phone). Responsibilities:
  * silence gating: only voiced audio (+ short pre-roll / hangover) is sent
  * lazy connect on speech; close after `idle_close_s` of silence (cost)
  * buffering while the provider is unreachable, with backoff reconnects
  * mapping provider timestamps back to channel time (TimeMap)
  * a rolling 2-minute ring of raw audio for voice ID
  * optional raw audio recording to disk (keep_audio)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import numpy as np

from ..stt import STTBackend, STTResult, STTUnavailable
from ..stt.base import SAMPLE_RATE

log = logging.getLogger(__name__)
RING_SECONDS = 120
PREROLL_S = 0.3


class TimeMap:
    """Maps 'seconds of audio sent to the provider' → channel sample index."""

    def __init__(self):
        self.segs: list[list[int]] = []  # [stream_sample0, chan_sample0, n]

    def add(self, stream_sample: int, chan_sample: int, n: int) -> None:
        if self.segs:
            s = self.segs[-1]
            if s[1] + s[2] == chan_sample and s[0] + s[2] == stream_sample:
                s[2] += n
                return
        self.segs.append([stream_sample, chan_sample, n])

    def to_channel(self, t: float) -> float:
        x = int(t * SAMPLE_RATE)
        seg = None
        for s in self.segs:
            if s[0] <= x:
                seg = s
            else:
                break
        if seg is None:
            return t
        return (seg[1] + min(x - seg[0], seg[2])) / SAMPLE_RATE


@dataclass
class ChannelInfo:
    id: str
    label: str
    kind: str                 # room | phone
    person_id: str | None = None


ResultHook = Callable[["AudioChannel", int, STTResult, float, float], Awaitable[None]]


class AudioChannel:
    def __init__(self, info: ChannelInfo, mgr: "AudioManager"):
        self.info, self.mgr = info, mgr
        self.samples = 0                     # total samples received
        self.ring: deque[tuple[int, np.ndarray]] = deque()
        self.walls: deque[tuple[int, float]] = deque()   # (sample, wall-clock time) per chunk
        self.voiced_walls: deque[float] = deque()          # when this mic heard speech (last 2 minutes)
        self.result_wall = 0.0                             # transcribed up to this wall-clock time
        self.level = 0.0
        self.noise = 0.003                   # running estimate of this mic's background level
        self.gate = 0.0                      # level counted as speech, for the status readout
        self.peak = 0.0                      # recent loudest level, for the status readout
        self.speech_s = 0.0                  # seconds sent to speech-to-text so far
        self.lines = 0                       # transcript lines produced from this mic
        self.in_speech = False
        self.last_voice = -10**9
        self.queue: deque = deque()          # ("audio", chan_sample, bytes) | ("eos",)
        self.queued_samples = 0
        self.dropped_s = 0.0
        self.stt: STTBackend | None = None
        self.epoch = 0
        self.timemap = TimeMap()
        self.stream_samples = 0
        self.unbilled_samples = 0
        self.status = "idle"                 # idle | connecting | live | retrying | unavailable | paused
        self.error = ""
        self.retry_at = 0.0
        self.backoff = 1.0
        self.connected_clients = 0
        self.last_audio_wall = 0.0
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()          # one drainer at a time (connects can be slow)
        self._runner = asyncio.create_task(self._run())
        self._reader: asyncio.Task | None = None
        self._file = None

    # -- ingest ----------------------------------------------------------
    def feed(self, chunk: bytes) -> None:
        s = self.mgr.settings()
        arr = np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype=np.int16)
        if not len(arr):
            return
        self.last_audio_wall = time.time()
        rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))
        self.level = max(rms, self.level * 0.6)
        start = self.samples
        self.samples += len(arr)
        self.ring.append((start, arr))
        self.walls.append((start, time.time() - len(arr) / SAMPLE_RATE))   # when this audio was spoken
        while self.ring and self.ring[0][0] < self.samples - RING_SECONDS * SAMPLE_RATE:
            self.ring.popleft()
        while self.walls and self.walls[0][0] < self.samples - RING_SECONDS * SAMPLE_RATE:
            self.walls.popleft()
        self._record(chunk)
        if self.mgr.paused:
            return
        # A mic in front of one person (phone, clip-on) can be much quieter than the shared room mic the
        # silence gate was set for: judge silence against that mic's own background noise instead.
        if rms < self.noise:
            self.noise = 0.7 * self.noise + 0.3 * rms
        else:
            self.noise = 0.995 * self.noise + 0.005 * rms
        gate = s["silence_threshold"]
        if self.info.kind in ("phone", "personal"):
            gate = min(gate, max(0.0035, self.noise * 3))
        self.gate = gate
        self.peak = max(rms, self.peak * 0.97)
        voiced = rms >= gate
        if voiced:
            self.voiced_walls.append(time.time())
            while self.voiced_walls and self.voiced_walls[0] < time.time() - 120:
                self.voiced_walls.popleft()
        if voiced:
            self.last_voice = self.samples
            if not self.in_speech:
                self.in_speech = True
                pre0 = max(0, start - int(PREROLL_S * SAMPLE_RATE))
                if pre0 < start:
                    self._enqueue(pre0, self.slice(pre0, start).tobytes())
        if self.in_speech:
            self._enqueue(start, chunk)
            if not voiced and (self.samples - self.last_voice) / SAMPLE_RATE > s["speech_hangover_s"]:
                self.in_speech = False
                self.queue.append(("eos",))
        self._trim_backlog(s["max_backlog_s"])
        self._wake.set()

    def _enqueue(self, chan_sample: int, data: bytes) -> None:
        self.queue.append(("audio", chan_sample, data))
        self.queued_samples += len(data) // 2

    def _trim_backlog(self, max_s: float) -> None:
        while self.queued_samples > max_s * SAMPLE_RATE and self.queue:
            item = self.queue.popleft()
            if item[0] == "audio":
                n = len(item[2]) // 2
                self.queued_samples -= n
                self.dropped_s += n / SAMPLE_RATE

    def heard_speech(self, w0: float, w1: float) -> bool:
        return any(w0 - 1.0 <= w <= w1 + 1.0 for w in self.voiced_walls)

    def wall_time(self, t: float) -> float:
        """Channel seconds -> wall-clock time, so lines from different mics can be compared."""
        x = int(t * SAMPLE_RATE)
        best = None
        for st, w in self.walls:
            if st <= x:
                best = (st, w)
            else:
                break
        if best is None:
            return self.walls[0][1] if self.walls else time.time()
        return best[1] + (x - best[0]) / SAMPLE_RATE

    def slice(self, a: int, b: int) -> np.ndarray:
        parts = [arr[max(0, a - st): max(0, b - st)] for st, arr in self.ring if st < b and st + len(arr) > a]
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)

    # -- recording -------------------------------------------------------
    def _record(self, chunk: bytes) -> None:
        if not self.mgr.settings()["keep_audio"] or self.mgr.audio_dir is None:
            if self._file:
                self._file.close()
                self._file = None
            return
        if self._file is None:
            d = self.mgr.audio_dir
            d.mkdir(parents=True, exist_ok=True)
            safe = self.info.id.replace(":", "_").replace("/", "_")
            self._file = open(d / f"{safe}.pcm", "ab")
            meta = d / f"{safe}.json"
            if not meta.exists():
                meta.write_text(json.dumps({"channel": self.info.id, "sample_rate": SAMPLE_RATE,
                                            "format": "s16le", "first_sample_wall": time.time(),
                                            "first_sample_index": self.samples}))
        self._file.write(chunk)

    # -- sender loop -----------------------------------------------------
    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            try:
                await self._drain()
            except Exception:  # never let one channel take the app down
                log.exception("channel %s drain failed", self.info.id)

    async def _drain(self) -> None:
        async with self._lock:
            await self._drain_locked()

    async def _drain_locked(self) -> None:
        while self.queue:
            if self.stt is None:
                if not await self._connect():
                    return
            item = self.queue[0]
            try:
                if item[0] == "audio":
                    await self.stt.send(item[2])
                    n = len(item[2]) // 2
                    self.speech_s += n / SAMPLE_RATE
                    self.timemap.add(self.stream_samples, item[1], n)
                    self.stream_samples += n
                    self.unbilled_samples += n
                    self.queued_samples -= n
                else:
                    await self.stt.end_of_speech()
                self.queue.popleft()
            except Exception as e:
                log.warning("send failed on %s: %s", self.info.id, e)
                await self._drop(f"connection lost: {e}")
                return

    async def _connect(self) -> bool:
        if self.status == "unavailable" or self.mgr.paused:
            return False
        if time.monotonic() < self.retry_at:
            return False
        self._set_status("connecting")
        try:
            backend = self.mgr.make_backend()
            await backend.open()
        except STTUnavailable as e:
            self.error = str(e)
            self._set_status("unavailable")
            return False
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.retry_at = time.monotonic() + self.backoff
            self.backoff = min(self.backoff * 2, 30)
            self._set_status("retrying")
            return False
        self.stt = backend
        self.epoch = self.mgr.next_epoch()
        self.timemap, self.stream_samples = TimeMap(), 0
        self.backoff, self.error = 1.0, ""
        self._reader = asyncio.create_task(self._read(backend, self.epoch, self.timemap))
        self._set_status("live")
        return True

    async def _read(self, backend: STTBackend, epoch: int, tmap: TimeMap) -> None:
        try:
            async for r in backend.results():
                t0, t1 = tmap.to_channel(r.start), tmap.to_channel(r.end)
                if r.is_final:
                    self.result_wall = max(self.result_wall, self.wall_time(t1))
                if r.words:
                    r.words = [(w, tmap.to_channel(a), tmap.to_channel(b)) for w, a, b in r.words]
                try:
                    await self.mgr.on_result(self, epoch, r, t0, t1)
                except Exception:
                    log.exception("result handler failed")
        finally:
            if self.stt is backend:  # stream ended without us closing it → reconnect on next speech
                self.stt = None
                self.error = "stream ended unexpectedly"
                self._set_status("retrying")
                self.retry_at = time.monotonic() + self.backoff
                self._wake.set()

    async def _drop(self, reason: str) -> None:
        backend, self.stt = self.stt, None
        self.error = reason
        self.retry_at = time.monotonic() + self.backoff
        self.backoff = min(self.backoff * 2, 30)
        self._set_status("retrying")
        if backend:
            try:
                await asyncio.wait_for(backend.close(), 3)
            except Exception:
                pass

    async def close_stt(self, status: str = "idle") -> None:
        async with self._lock:
            await self._close_locked(status)

    async def _close_locked(self, status: str) -> None:
        backend, self.stt = self.stt, None
        self._bill()
        if backend:
            # a local engine may still be transcribing what was just said: let it finish (cancelling here
            # silently lost the last lines after a burst of talk or when the mic disconnected)
            wait = 180 if getattr(backend, "name", "") == "whisper" else 6
            try:
                await asyncio.wait_for(backend.close(), wait)
            except Exception:
                pass
            if self._reader:
                try:
                    await asyncio.wait_for(self._reader, 5)
                except Exception:
                    pass
        self._set_status(status)

    def _bill(self) -> None:
        if self.unbilled_samples:
            self.mgr.bill(self.unbilled_samples / SAMPLE_RATE)
            self.unbilled_samples = 0

    async def tick(self) -> None:
        s = self.mgr.settings()
        self._bill()
        if self.status == "retrying" and self.queue and time.monotonic() >= self.retry_at:
            self._wake.set()
        silent_for = (self.samples - self.last_voice) / SAMPLE_RATE
        no_audio_for = time.time() - self.last_audio_wall
        if self.stt and not self.queue and not self.in_speech and \
                (silent_for > s["idle_close_s"] or no_audio_for > s["idle_close_s"]):
            await self.close_stt()
        if time.time() - self.last_audio_wall > 1:
            self.level = 0.0

    async def shutdown(self) -> None:
        """The mic disconnected: send what's queued, then let the engine finish before closing it."""
        if self.in_speech:
            self.queue.append(("eos",))
            self.in_speech = False
        await self._drain()
        await self.close_stt()
        await self.close_stt()
        self._runner.cancel()
        if self._file:
            self._file.close()
            self._file = None

    def _set_status(self, st: str) -> None:
        self.status = st
        self.mgr.status_changed()

    def describe(self) -> dict:
        return {"id": self.info.id, "label": self.info.label, "kind": self.info.kind, "person_id": self.info.person_id,
                "status": "paused" if self.mgr.paused else self.status, "error": self.error,
                "level": round(self.level, 4), "backlog_s": round(self.queued_samples / SAMPLE_RATE, 1),
                "dropped_s": round(self.dropped_s, 1), "clients": self.connected_clients, "epoch": self.epoch,
                "gate": round(self.gate, 4), "peak": round(self.peak, 4), "speech_s": round(self.speech_s, 1),
                "lines": self.lines}


class AudioManager:
    def __init__(self, *, settings: Callable[[], dict], make_backend: Callable[[], STTBackend],
                 on_result: ResultHook, on_status: Callable[[], None], on_bill: Callable[[float], None]):
        self.settings = settings
        self.make_backend = make_backend
        self.on_result = on_result
        self._on_status = on_status
        self._on_bill = on_bill
        self.channels: dict[str, AudioChannel] = {}
        self.paused = False
        self.pause_reason = ""
        self.audio_dir: Path | None = None
        self._epoch = int(time.time())  # unique across restarts so diarization maps never collide
        self._ticker: asyncio.Task | None = None

    def start(self) -> None:
        self._ticker = asyncio.create_task(self._tick_loop())

    def next_epoch(self) -> int:
        self._epoch += 1
        return self._epoch

    def channel(self, info: ChannelInfo) -> AudioChannel:
        ch = self.channels.get(info.id)
        if ch is None:
            ch = self.channels[info.id] = AudioChannel(info, self)
            self.status_changed()
        else:
            ch.info.label, ch.info.person_id = info.label, info.person_id
        return ch

    async def remove(self, channel_id: str) -> None:
        ch = self.channels.pop(channel_id, None)
        if ch:
            await ch.shutdown()
            self.status_changed()

    async def set_paused(self, paused: bool, reason: str = "") -> None:
        self.paused, self.pause_reason = paused, reason if paused else ""
        for ch in self.channels.values():
            if paused:
                ch.queue.clear()
                ch.queued_samples = 0
                ch.in_speech = False
                await ch.close_stt("idle")
            elif ch.status == "unavailable":
                ch.status = "idle"
        self.status_changed()

    async def reset_backends(self) -> None:
        """Provider settings changed: close streams; the next speech reconnects with new settings."""
        for ch in self.channels.values():
            await ch.close_stt()
            ch.status, ch.error, ch.retry_at, ch.backoff = "idle", "", 0.0, 1.0
        self.status_changed()

    def bill(self, seconds: float) -> None:
        self._on_bill(seconds)

    def status_changed(self) -> None:
        self._on_status()

    def describe(self) -> list[dict]:
        return [c.describe() for c in self.channels.values()]

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            for ch in list(self.channels.values()):
                try:
                    await ch.tick()
                except Exception:
                    log.exception("tick failed")
            self.status_changed()

    async def shutdown(self) -> None:
        if self._ticker:
            self._ticker.cancel()
        for ch in list(self.channels.values()):
            await ch.shutdown()

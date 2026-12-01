"""Audio pipeline with the scripted mock backend: gating, finals, idle close, offline buffering."""
import asyncio

import numpy as np

from app.audio.pipeline import AudioManager, ChannelInfo, TimeMap
from app.config import RUNTIME_DEFAULTS
from app.stt import STTUnavailable
from app.stt.base import SAMPLE_RATE
from app.stt.mock import SCRIPT, MockSTT

CHUNK = SAMPLE_RATE // 10  # 100 ms


def tone(n=CHUNK, amp=0.2):
    t = np.arange(n) / SAMPLE_RATE
    return (np.sin(2 * np.pi * 220 * t) * amp * 32767).astype(np.int16).tobytes()


def silence(n=CHUNK):
    return np.zeros(n, dtype=np.int16).tobytes()


def make_mgr(settings=None, backend_factory=None):
    st = {**RUNTIME_DEFAULTS, "stt_provider": "mock", "idle_close_s": 1, "speech_hangover_s": 0.3, **(settings or {})}
    results, billed = [], []

    async def on_result(ch, epoch, r, t0, t1):
        results.append((ch.info.id, epoch, r, t0, t1))
    mgr = AudioManager(settings=lambda: st, make_backend=backend_factory or (lambda: MockSTT(vocab=[])),
                       on_result=on_result, on_status=lambda: None, on_bill=billed.append)
    return mgr, results, billed


async def speak(ch, seconds, quiet_after=0.6):
    for _ in range(int(seconds * 10)):
        ch.feed(tone())
        await asyncio.sleep(0)
    for _ in range(int(quiet_after * 10)):
        ch.feed(silence())
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)


def test_timemap_skips_silence():
    tm = TimeMap()
    tm.add(0, 0, 16000)            # 1 s of speech at channel t=0
    tm.add(16000, 80000, 16000)    # next 1 s of speech starts at channel t=5 s
    assert tm.to_channel(0.5) == 0.5
    assert tm.to_channel(1.5) == 5.5


async def test_silence_is_never_sent():
    created = []

    def factory():
        created.append(MockSTT(vocab=[]))
        return created[-1]
    mgr, results, _ = make_mgr(backend_factory=factory)
    ch = mgr.channel(ChannelInfo("room:a", "Laptop", "room"))
    for _ in range(30):
        ch.feed(silence())
    await asyncio.sleep(0.05)
    assert created == [] and ch.status == "idle"


async def test_speech_produces_finals_with_channel_times():
    SCRIPT.clear()
    SCRIPT.extend([(0, "Roll initiative."), (1, "I got a seventeen.")])
    mgr, results, billed = make_mgr()
    ch = mgr.channel(ChannelInfo("room:a", "Laptop", "room"))
    for _ in range(20):            # 2 s of silence first
        ch.feed(silence())
    await speak(ch, 1.0)
    await speak(ch, 0.5)
    await asyncio.sleep(0.1)
    finals = [r for r in results if r[2].is_final]
    assert [f[2].text for f in finals] == ["Roll initiative.", "I got a seventeen."]
    _, epoch, r, t0, t1 = finals[0]
    assert 1.6 <= t0 <= 2.0 and t1 > t0      # starts near 2 s (pre-roll), not at 0
    assert ch.status == "live"
    await asyncio.sleep(1.2)
    await ch.tick()                           # idle → closes the stream (saves money)
    assert ch.status == "idle" and ch.stt is None
    assert sum(billed) > 0


async def test_buffers_while_offline_then_catches_up():
    SCRIPT.clear()
    SCRIPT.extend([(0, "first"), (0, "second")])
    state = {"fail": True}

    class Flaky(MockSTT):
        async def open(self):
            if state["fail"]:
                raise ConnectionError("network down")
    mgr, results, _ = make_mgr(backend_factory=lambda: Flaky(vocab=[]))
    ch = mgr.channel(ChannelInfo("room:a", "Laptop", "room"))
    await speak(ch, 0.5)
    await speak(ch, 0.5)
    assert ch.status == "retrying" and ch.queued_samples > 0 and not results
    state["fail"] = False
    ch.retry_at = 0
    await ch.tick()
    await asyncio.sleep(0.1)
    assert [r[2].text for r in results if r[2].is_final] == ["first", "second"]
    assert ch.queued_samples == 0


async def test_unavailable_provider_degrades_quietly():
    class NoKey(MockSTT):
        async def open(self):
            raise STTUnavailable("DEEPGRAM_API_KEY is not set")
    mgr, results, _ = make_mgr(backend_factory=lambda: NoKey(vocab=[]))
    ch = mgr.channel(ChannelInfo("room:a", "Laptop", "room"))
    await speak(ch, 0.5)
    assert ch.status == "unavailable" and "DEEPGRAM" in ch.error


async def test_pause_drops_audio():
    mgr, results, _ = make_mgr()
    ch = mgr.channel(ChannelInfo("room:a", "Laptop", "room"))
    await mgr.set_paused(True)
    await speak(ch, 0.5)
    assert ch.stt is None and not results and ch.queued_samples == 0

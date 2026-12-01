import asyncio
import json
from urllib.parse import parse_qs, urlparse

import pytest
from websockets.asyncio.server import serve

from app.stt.deepgram import DeepgramSTT, parse_results

FINAL = {
    "type": "Results", "is_final": True, "start": 0.0, "duration": 3.0,
    "channel": {"alternatives": [{"transcript": "i attack the goblin it takes eight", "confidence": 0.97, "words": [
        {"word": "i", "punctuated_word": "I", "start": 0.1, "end": 0.2, "confidence": 0.99, "speaker": 0},
        {"word": "attack", "punctuated_word": "attack", "start": 0.2, "end": 0.6, "confidence": 0.98, "speaker": 0},
        {"word": "the", "punctuated_word": "the", "start": 0.6, "end": 0.7, "confidence": 0.99, "speaker": 0},
        {"word": "goblin", "punctuated_word": "goblin.", "start": 0.7, "end": 1.1, "confidence": 0.9, "speaker": 0},
        {"word": "it", "punctuated_word": "It", "start": 1.5, "end": 1.6, "confidence": 0.99, "speaker": 1},
        {"word": "takes", "punctuated_word": "takes", "start": 1.6, "end": 1.9, "confidence": 0.99, "speaker": 1},
        {"word": "eight", "punctuated_word": "eight.", "start": 1.9, "end": 2.3, "confidence": 0.95, "speaker": 1},
    ]}]},
}


def test_parse_splits_speakers():
    rs = parse_results(FINAL)
    assert [(r.speaker, r.text) for r in rs] == [(0, "I attack the goblin."), (1, "It takes eight.")]
    assert rs[0].confidence == 0.9 and rs[1].start == 1.5


def test_parse_ignores_noise():
    assert parse_results({"type": "Metadata"}) == []
    assert parse_results({"type": "Results", "channel": {"alternatives": [{"transcript": ""}]}}) == []


def test_keyterms_in_url():
    dg = DeepgramSTT(api_key="k", url="wss://x/v1/listen", model="nova-3", vocab=["Strahd", "Vespera Thorne"])
    q = parse_qs(urlparse(dg.build_url()).query)
    assert q["keyterm"] == ["Strahd", "Vespera Thorne"] and q["diarize"] == ["true"]
    dg2 = DeepgramSTT(api_key="k", url="wss://x", model="nova-2", vocab=["Strahd"])
    assert parse_qs(urlparse(dg2.build_url()).query)["keywords"] == ["Strahd:2"]


async def test_deepgram_against_fake_server():
    """Full streaming round-trip against a local server that speaks Deepgram's protocol."""
    seen = {"audio": 0, "control": [], "auth": None}

    async def handler(ws):
        seen["auth"] = ws.request.headers.get("Authorization")
        async for msg in ws:
            if isinstance(msg, bytes):
                seen["audio"] += len(msg)
                continue
            m = json.loads(msg)
            seen["control"].append(m["type"])
            if m["type"] == "Finalize":
                await ws.send(json.dumps(FINAL))
            if m["type"] == "CloseStream":
                await ws.close()

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        dg = DeepgramSTT(api_key="secret", url=f"ws://127.0.0.1:{port}/v1/listen", vocab=[])
        await dg.open()
        await dg.send(b"\x00\x01" * 1600)
        await dg.end_of_speech()
        got = []

        async def collect():
            async for r in dg.results():
                got.append(r)
        task = asyncio.create_task(collect())
        await asyncio.sleep(0.2)
        await dg.close()
        await asyncio.wait_for(task, 3)
    assert seen["auth"] == "Token secret" and seen["audio"] == 3200
    assert seen["control"] == ["Finalize", "CloseStream"]
    assert [r.speaker for r in got] == [0, 1]


async def test_deepgram_without_key_is_unavailable():
    from app.stt import STTUnavailable
    with pytest.raises(STTUnavailable):
        await DeepgramSTT(api_key="", url="wss://x", vocab=[]).open()

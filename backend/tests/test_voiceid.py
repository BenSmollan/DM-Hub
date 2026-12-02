"""Voice ID front end, and the model itself when it has been downloaded (it is ~26 MB, fetched on first use)."""
import os
from pathlib import Path

import numpy as np
import pytest

from app.audio.voiceid import MODEL_FILE, VoiceID, fbank


def test_fbank_shape_and_normalisation():
    t = np.arange(16000) / 16000
    pcm = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    f = fbank(pcm)
    assert f.shape == (98, 80)                              # 25 ms frames every 10 ms
    assert np.allclose(f.mean(axis=0), 0, atol=1e-4)        # mean-normalised
    band = int(np.argmax(f[0]))
    assert 10 < band < 40                                  # 440 Hz lands in the lower mel bands


MODEL = Path(os.environ.get("DMC_TEST_VOICE_MODEL", Path.home() / ".cache" / "dmc" / MODEL_FILE))


@pytest.mark.skipif(not MODEL.exists(), reason="speaker model not downloaded")
def test_model_separates_different_signals(monkeypatch):
    monkeypatch.setenv("DMC_VOICE_ID", "1")
    from app import config
    monkeypatch.setattr(config.env, "voice_id", True)
    v = VoiceID(model_dir=MODEL.parent)
    rng = np.random.default_rng(0)
    t = np.arange(16000 * 3) / 16000
    a = (np.sin(2 * np.pi * 150 * t * (1 + 0.1 * np.sin(3 * t))) * 6000 + rng.normal(0, 300, t.size)).astype(np.int16)
    e1, e2 = v.embed(a[:24000]), v.embed(a[24000:])
    assert e1.shape == (256,) and abs(np.linalg.norm(e1) - 1) < 1e-3
    assert float(np.dot(e1, e2)) > 0.5
    assert v.embed(np.zeros(16000, np.int16)) is None       # silence: no voice print


def test_model_download_is_safe_when_two_engines_race(tmp_path, monkeypatch):
    """Two engines downloading at once used to share one .part file; the loser crashed renaming it."""
    import threading
    from app.audio import voiceid as v
    calls = []

    def fake_retrieve(url, dest):
        calls.append(dest)
        with open(dest, "wb") as f:
            f.write(b"x" * 2_000_000)

    monkeypatch.setattr(v.urllib.request, "urlretrieve", fake_retrieve)
    a, b = v.VoiceID(tmp_path), v.VoiceID(tmp_path)
    errs = []
    ts = [threading.Thread(target=lambda x=x: (x._download() if True else None)) for x in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert (tmp_path / v.MODEL_FILE).stat().st_size == 2_000_000
    assert len(set(calls)) == 2 and not errs
    assert not list(tmp_path.glob("*.part"))


def test_failed_load_is_retried(tmp_path, monkeypatch):
    from app.audio import voiceid as v
    vid = v.VoiceID(tmp_path)
    if not vid.available:
        return
    monkeypatch.setattr(vid, "_sess", lambda: (_ for _ in ()).throw(OSError("offline")))
    vid.warm()
    assert not vid.available and "try again" in vid.reason
    tried = []
    monkeypatch.setattr(vid, "_sess", lambda: tried.append(1))
    vid.retry_if_failed(0)
    assert tried and vid.available


def _unit(v):
    import numpy as np
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_a_line_with_two_speakers_is_split_at_the_word_where_the_voice_changes(tmp_path):
    """Whisper hands over a whole stretch of speech; people at a table talk straight after each other."""
    import numpy as np
    from app.audio import voiceid as v
    vid = v.VoiceID(tmp_path)
    vid.available = True
    A, B = _unit([1, 0, 0] + [0] * 253), _unit([0, 1, 0] + [0] * 253)
    vid.profiles = {"dm": A, "marcus": B}
    # 8 s of "audio": the first 4 s are the DM, the rest Marcus (embed_window looks at where the window sits)
    pcm = np.ones(8 * v.SR, dtype=np.int16)
    calls = iter(range(100))

    def fake_window(chunk):
        i = next(calls)
        centre = (i * v.HOP_S) + v.WIN_S / 2
        return A if centre < 4 else B
    vid.embed_window = fake_window
    words = [(w, 10 + i * 0.5, 10 + i * 0.5 + 0.4) for i, w in enumerate(
        "we head into the old mill now and I check the door for traps".split())]
    parts = v.split_by_speaker(vid, pcm, 10.0, words, 0.45)
    assert len(parts) == 2
    assert parts[0]["text"].startswith("we head into") and parts[1]["text"].endswith("for traps")
    assert parts[0]["t1"] <= 14.2 and parts[1]["t0"] >= 13.8


def test_one_voice_throughout_is_not_split(tmp_path):
    import numpy as np
    from app.audio import voiceid as v
    vid = v.VoiceID(tmp_path)
    vid.available = True
    A, B = _unit([1, 0, 0] + [0] * 253), _unit([0, 1, 0] + [0] * 253)
    vid.profiles = {"dm": A, "marcus": B}
    vid.embed_window = lambda chunk: A
    words = [(f"w{i}", i * 0.5, i * 0.5 + 0.4) for i in range(16)]
    assert len(v.split_by_speaker(vid, np.ones(8 * v.SR, dtype=np.int16), 0.0, words, 0.45)) == 1


def test_voice_groups_keep_similar_lines_together_and_others_apart():
    from app.audio.voiceid import VoiceClusters
    c = VoiceClusters(threshold=0.6)
    A, A2, B = _unit([1, 0.1] + [0] * 254), _unit([1, 0.2] + [0] * 254), _unit([0, 1] + [0] * 254)
    assert [c.label("room", x) for x in (A, B, A2, B)] == [0, 1, 0, 1]
    cent, n = c.centroid("room", 0)
    assert n == 2 and float(cent @ A) > 0.99


def test_whisper_gives_one_line_per_sentence_with_word_times(monkeypatch):
    """One stretch of speech with three sentences → three results, word times in stream seconds; Whisper's
    'probably not speech' segments (it invents 'Okay. Bye.' in silences) are dropped."""
    import asyncio
    from types import SimpleNamespace as NS

    import numpy as np
    from app.stt import whisper_local as wl

    def seg(text, a, b, nsp=0.01, lp=-0.2):
        words = [NS(word=" " + w, start=a + i * (b - a) / len(text.split()), end=a + (i + 1) * (b - a) / len(text.split()))
                 for i, w in enumerate(text.split())]
        return NS(text=" " + text, start=a, end=b, avg_logprob=lp, no_speech_prob=nsp, words=words)
    segs = [seg("We open the door.", 0.2, 2.0), seg("Roll for initiative.", 2.4, 4.0),
            seg("Okay. Bye.", 4.1, 4.6, nsp=0.9, lp=-1.2), seg("I attack the goblin.", 5.0, 7.5)]
    seen = {}

    class FakeModel:
        def transcribe(self, pcm, **kw):
            seen.update(kw)
            return iter(segs), None
    monkeypatch.setattr(wl, "_load_model", lambda *a: FakeModel())

    async def run():
        stt = wl.WhisperSTT(model_size="x", vocab=[], language="en")
        await stt.send(np.zeros(8 * 16000, dtype=np.int16).tobytes())   # stream starts at 0
        stt._buf_start = 30.0                                            # pretend this speech began at 30 s
        await stt._transcribe(bytes(stt._buf), 30.0)
        out = []
        while not stt._queue.empty():
            out.append(stt._queue.get_nowait())
        return out
    res = asyncio.run(run())
    assert [r.text for r in res] == ["We open the door.", "Roll for initiative.", "I attack the goblin."]
    assert res[1].start == 32.4 and res[1].words[0][0] == "Roll" and res[1].words[0][1] == 32.4
    assert seen["vad_filter"] is True and seen["word_timestamps"] is True


def test_corrections_made_at_the_table_count_even_if_enrolment_sounded_different(tmp_path):
    """Once a few corrected lines exist, a new line close to them matches even if it's far from the
    enrolment-dominated average."""
    import numpy as np
    from app.audio import voiceid as v
    vid = v.VoiceID(tmp_path)
    enrol = _unit([1, 0, 0, 0] + [0] * 252)
    table = [_unit([0.3, 1, 0.05 * i, 0] + [0] * 252) for i in range(3)]    # how they sound across the table
    other = _unit([0, 0, 0, 1] + [0] * 252)
    vid.set_samples({"marcus": [enrol] * 8 + table, "priya": [other]})
    new_line = _unit([0.3, 1, 0.08, 0] + [0] * 252)
    assert float(new_line @ vid.profiles["marcus"]) < 0.75                  # the plain average is pulled away
    assert vid.score(new_line, "marcus") > 0.9
    assert vid.match(new_line, 0.38)[0] == "marcus"


def test_relabelling_an_old_line_still_teaches(client):
    """Line voice prints are stored with the transcript, so a correction after a restart still adds a sample."""
    import numpy as np
    cp = client.app_state.cp
    if not cp.voice.available:
        return
    import asyncio
    e = _unit(list(np.random.default_rng(1).standard_normal(256)))
    line = asyncio.run(cp.ingest_line(text="I search the chest.", channel="room:x", embedding=e, listen=False))
    cp.line_emb.clear()                                                      # as after a restart
    client.post("/api/tools/set_line_speaker", json={"line_id": line["id"], "person": "marcus"})
    assert cp._voice_counts.get("marcus", 0) >= 1

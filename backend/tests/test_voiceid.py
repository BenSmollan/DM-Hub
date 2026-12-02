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

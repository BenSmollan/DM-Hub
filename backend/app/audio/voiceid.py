"""Voice identification with speaker embeddings, fully local.

Model: WeSpeaker ResNet34-LM trained on VoxCeleb (CC-BY-4.0, https://github.com/wenet-e2e/wespeaker),
run with onnxruntime (~26 MB, downloaded once to data/models/). No PyTorch needed.
Features: Kaldi-compatible 80-band log-mel filterbank, implemented here in numpy.

If the model can't be loaded the app still works: phone mics give ground truth, and the DM's
"this voice is X" corrections are remembered per stream.
"""
from __future__ import annotations

import logging
import threading
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)
MIN_SECONDS = 0.8
MODEL_URL = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx"
MODEL_FILE = "wespeaker_voxceleb_resnet34_LM.onnx"
SR = 16000


# ---------------------------------------------------------------------------
# Kaldi-compatible fbank (matches torchaudio.compliance.kaldi.fbank defaults used by WeSpeaker)
# ---------------------------------------------------------------------------
def _mel(f):
    return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)


_BANKS: dict = {}


def _mel_banks(n_mels: int = 80, n_fft: int = 512, low: float = 20.0, high: float = SR / 2) -> np.ndarray:
    key = (n_mels, n_fft)
    if key in _BANKS:
        return _BANKS[key]
    n_bins = n_fft // 2
    fft_freqs = np.arange(n_bins) * SR / n_fft
    mel_low, mel_high = _mel(low), _mel(high)
    delta = (mel_high - mel_low) / (n_mels + 1)
    centers = mel_low + delta * np.arange(n_mels + 2)
    mf = _mel(fft_freqs)
    banks = np.zeros((n_mels, n_bins + 1), dtype=np.float32)
    for m in range(n_mels):
        left, center, right = centers[m], centers[m + 1], centers[m + 2]
        up = (mf - left) / (center - left)
        down = (right - mf) / (right - center)
        banks[m, :n_bins] = np.maximum(0.0, np.minimum(up, down))
    _BANKS[key] = banks
    return banks


def fbank(pcm16: np.ndarray) -> np.ndarray:
    """int16 PCM at 16 kHz → (frames, 80) log-mel features with per-utterance mean removed."""
    x = pcm16.astype(np.float64)  # Kaldi works on the int16 scale
    flen, fshift, n_fft = 400, 160, 512
    if len(x) < flen:
        return np.zeros((0, 80), dtype=np.float32)
    n = 1 + (len(x) - flen) // fshift
    idx = np.arange(flen)[None, :] + fshift * np.arange(n)[:, None]
    frames = x[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)                      # remove DC offset
    frames = np.concatenate([frames[:, :1] - 0.97 * frames[:, :1],            # pre-emphasis (Kaldi style)
                             frames[:, 1:] - 0.97 * frames[:, :-1]], axis=1)
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(flen) / (flen - 1))) ** 0.85  # Povey window
    spec = np.abs(np.fft.rfft(frames * window, n=n_fft)) ** 2                  # power spectrum
    mel = spec @ _mel_banks(80, n_fft).T
    feats = np.log(np.maximum(mel, np.finfo(np.float64).eps)).astype(np.float32)
    return feats - feats.mean(axis=0, keepdims=True)                           # CMN


# ---------------------------------------------------------------------------
class VoiceID:
    def __init__(self, model_dir: Path | None = None):
        from ..config import env
        self.model_path = (model_dir or env.data_dir / "models") / MODEL_FILE
        self._session = None
        self._lock = threading.Lock()
        self.profiles: dict[str, np.ndarray] = {}  # person_id -> L2-normalised centroid
        self.reason = ""
        self._load_failed = 0.0                      # time of the last failed model load (we retry later)
        if not env.voice_id:
            self.available, self.reason = False, "Voice matching turned off (DMC_VOICE_ID=0)"
            return
        try:
            import onnxruntime  # noqa: F401
            self.available = True
        except Exception as e:
            self.available = False
            self.reason = f"Voice matching needs onnxruntime ({type(e).__name__})"

    def _sess(self):
        with self._lock:
            if self._session is None:
                import onnxruntime as ort
                if not self.model_path.exists():
                    self._download()
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                self._session = ort.InferenceSession(str(self.model_path), opts, providers=["CPUExecutionProvider"])
            return self._session

    def _download(self) -> None:
        """Fetch the model into a file of our own, then move it into place atomically. Safe when two engines
        start at once: whichever finishes second just finds the model already there."""
        import os
        import tempfile
        d = self.model_path.parent
        d.mkdir(parents=True, exist_ok=True)
        log.info("downloading speaker model (26 MB) to %s", self.model_path)
        fd, tmp = tempfile.mkstemp(prefix=MODEL_FILE + ".", suffix=".part", dir=d)
        os.close(fd)
        try:
            urllib.request.urlretrieve(MODEL_URL, tmp)
            if os.path.getsize(tmp) < 1_000_000:
                raise OSError("the download was incomplete")
            if not self.model_path.exists():
                os.replace(tmp, self.model_path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def retry_if_failed(self, after: float = 60) -> None:
        """Blocking. After a failed load (e.g. no internet), try again once `after` seconds have passed."""
        import time
        if not self.available and self._load_failed and time.monotonic() - self._load_failed > after:
            self.available, self.reason, self._load_failed = True, "", 0.0
            self.warm()

    def warm(self) -> None:
        try:
            self._sess()
        except Exception as e:
            import time
            self.available, self._load_failed = False, time.monotonic()
            self.reason = f"Couldn't load the speaker model ({type(e).__name__}: {e}); it will try again in a minute (needs internet once)"
            log.warning("voice model unavailable: %s", e)

    @staticmethod
    def _trim_silence(pcm16: np.ndarray) -> np.ndarray:
        """Drop quiet 30 ms frames so pauses don't dilute the voice print."""
        f = 480
        n = len(pcm16) // f
        if n < 3:
            return pcm16
        fr = pcm16[: n * f].astype(np.float32).reshape(n, f)
        rms = np.sqrt((fr ** 2).mean(axis=1))
        keep = rms > max(200.0, 0.15 * np.percentile(rms, 90))
        return fr[keep].reshape(-1).astype(np.int16)  # all quiet → empty → no voice print

    def embed(self, pcm16: np.ndarray, sr: int = SR) -> np.ndarray | None:
        """Blocking; call via asyncio.to_thread. Returns None for too-short/silent audio."""
        self.retry_if_failed()
        if not self.available or len(pcm16) < sr * MIN_SECONDS:
            return None
        speech = self._trim_silence(pcm16)
        if len(speech) < sr * MIN_SECONDS * 0.6:
            return None
        feats = fbank(speech)
        if len(feats) < 50:
            return None
        emb = self._sess().run(None, {"feats": feats[None, :, :]})[0][0].astype(np.float32)
        return emb / (np.linalg.norm(emb) + 1e-9)

    def embed_window(self, pcm16: np.ndarray) -> np.ndarray | None:
        """Blocking. Voice print of a short window (≥1 s of speech after trimming), for finding speaker changes."""
        if not self.available:
            return None
        speech = self._trim_silence(pcm16)
        if len(speech) < SR * 0.9:
            return None
        feats = fbank(speech)
        if len(feats) < 60:
            return None
        emb = self._sess().run(None, {"feats": feats[None, :, :]})[0][0].astype(np.float32)
        return emb / (np.linalg.norm(emb) + 1e-9)

    def set_samples(self, samples: dict[str, list[np.ndarray]]) -> None:
        profiles, banks = {}, {}
        for pid, embs in samples.items():
            embs = [e for e in embs if e is not None and e.shape == (256,)]   # ignore voice prints from older models
            if embs:
                st = np.stack(embs)
                c = st.mean(axis=0)
                profiles[pid] = c / (np.linalg.norm(c) + 1e-9)
                banks[pid] = st / (np.linalg.norm(st, axis=1, keepdims=True) + 1e-9)
        self.profiles, self.banks = profiles, banks

    def score(self, emb: np.ndarray, pid: str) -> float:
        """How much this voice sounds like the person: their average voice print, or, once corrections have
        added samples from the table itself, the closest few of those (a correction made in this room, from
        that seat, counts for more than an enrolment recorded differently)."""
        s = float(emb @ self.profiles[pid])
        bank = getattr(self, "banks", {}).get(pid)
        if bank is not None and len(bank) >= 3:
            top = np.sort(bank @ emb)[-2:]
            s = max(s, float(top.mean()) - 0.03)
        return s

    def match(self, emb: np.ndarray, threshold: float) -> tuple[str | None, float]:
        """Best enrolled person if similarity clears the threshold *and* beats the runner-up clearly."""
        if emb is None or not self.profiles:
            return None, 0.0
        scores = sorted(((self.score(emb, pid), pid) for pid in self.profiles), reverse=True)
        best, pid = scores[0]
        margin = best - scores[1][0] if len(scores) > 1 else 1.0
        if best >= threshold and margin >= 0.08:
            return pid, best
        return None, best


# ---------------------------------------------------------------------------
# Who spoke when, inside one stretch of speech
# ---------------------------------------------------------------------------
WIN_S, HOP_S = 1.5, 0.75


def split_by_speaker(vid: "VoiceID", pcm16: np.ndarray, t0: float, words: list[tuple[str, float, float]],
                     threshold: float) -> list[dict]:
    """Blocking. Cut a transcript line where the voice changes between enrolled people.

    The line's audio is scored in 1.5 s windows against every voice profile; each word takes the label of the
    window around it; runs of the same label become separate lines, at word boundaries. Short or uncertain
    bits stay with their neighbours. Returns [{"t0", "t1", "text"}] (one item = nothing to split)."""
    whole = [{"t0": words[0][1] if words else t0, "t1": words[-1][2] if words else t0, "text": " ".join(w for w, _, _ in words)}]
    if not vid.profiles or len(words) < 4 or len(pcm16) < SR * 3:
        return whole
    win, hop = int(WIN_S * SR), int(HOP_S * SR)
    names = list(vid.profiles)
    cents = np.stack([vid.profiles[n] for n in names])
    labels: list[tuple[float, int | None]] = []            # (window centre in line seconds, profile index)
    for a in range(0, max(1, len(pcm16) - win + 1), hop):
        e = vid.embed_window(pcm16[a:a + win])
        if e is None:
            continue
        sc = cents @ e
        order = np.argsort(sc)[::-1]
        best = int(order[0])
        ok = sc[best] >= threshold - 0.1 and (len(order) < 2 or sc[best] - sc[order[1]] >= 0.06)
        # -1: clearly nobody enrolled (a guest, or a player who hasn't enrolled yet)
        labels.append(((a + win / 2) / SR, best if ok else -1 if sc[best] < threshold - 0.2 else None))
    if len({lb for _, lb in labels if lb is not None}) < 2:
        return whole
    # smooth: a lone window that disagrees with both neighbours is noise
    sm = [lb for _, lb in labels]
    for i in range(1, len(sm) - 1):
        if sm[i - 1] == sm[i + 1] and sm[i] != sm[i - 1]:
            sm[i] = sm[i - 1]

    def label_at(t_line: float) -> int | None:
        i = min(range(len(labels)), key=lambda k: abs(labels[k][0] - t_line))
        return sm[i]
    runs: list[dict] = []
    for w, a, b in words:
        lb = label_at((a + b) / 2 - t0)
        if runs and (lb is None or runs[-1]["lb"] in (None, lb)):
            if runs[-1]["lb"] is None:
                runs[-1]["lb"] = lb
            runs[-1]["words"].append((w, a, b))
        else:
            runs.append({"lb": lb, "words": [(w, a, b)]})
    # merge runs too short to trust into the neighbour before (or after)
    merged: list[dict] = []
    for r in runs:
        dur = r["words"][-1][2] - r["words"][0][1]
        if merged and (dur < 1.0 or len(r["words"]) < 3):
            merged[-1]["words"] += r["words"]
        else:
            merged.append(r)
    if len(merged) > 1 and (merged[0]["words"][-1][2] - merged[0]["words"][0][1] < 1.0 or len(merged[0]["words"]) < 3):
        merged[1]["words"] = merged[0]["words"] + merged[1]["words"]
        merged.pop(0)
    out = [{"t0": r["words"][0][1], "t1": r["words"][-1][2], "text": " ".join(w for w, _, _ in r["words"])} for r in merged]
    return out if len(out) > 1 else whole


class VoiceClusters:
    """Groups the voices it hears per channel ("voice 1, voice 2…"), whether or not they're enrolled, so that
    relabelling one line teaches every line in that voice (the local speech engine has no diarization)."""

    def __init__(self, threshold: float = 0.5):
        self.threshold = threshold
        self.cents: dict[str, list[list]] = {}             # channel key -> [[centroid, count]]

    def label(self, key: str, emb: np.ndarray) -> int:
        cs = self.cents.setdefault(key, [])
        if cs:
            sims = [float(emb @ (c / (np.linalg.norm(c) + 1e-9))) for c, _ in cs]
            i = int(np.argmax(sims))
            if sims[i] >= self.threshold:
                c, n = cs[i]
                cs[i] = [c + emb, n + 1]
                return i
        cs.append([emb.copy(), 1])
        return len(cs) - 1

    def centroid(self, key: str, idx: int) -> tuple[np.ndarray | None, int]:
        cs = self.cents.get(key, [])
        if not 0 <= idx < len(cs):
            return None, 0
        c, n = cs[idx]
        return c / (np.linalg.norm(c) + 1e-9), n

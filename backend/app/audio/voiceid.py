"""Optional voice identification using speaker embeddings (resemblyzer, runs locally).

If the extra isn't installed the app still works: phone mics give ground
truth, and the DM's "this voice is X" corrections are remembered per stream.
"""
from __future__ import annotations

import logging
import threading

import numpy as np

log = logging.getLogger(__name__)
MIN_SECONDS = 1.0


class VoiceID:
    def __init__(self):
        self._encoder = None
        self._lock = threading.Lock()
        self.reason = ""
        from ..config import env
        if not env.voice_id:
            self.available, self.reason = False, "Voice matching turned off (DMC_VOICE_ID=0)"
            self.profiles = {}
            return
        try:
            import resemblyzer  # noqa: F401
            self.available = True
        except Exception as e:  # ImportError, or torch failing to load
            self.available = False
            self.reason = f"Voice matching disabled: install the 'voice' extra ({type(e).__name__})"
        self.profiles: dict[str, np.ndarray] = {}  # person_id -> L2-normalised centroid

    def _enc(self):
        with self._lock:
            if self._encoder is None:
                from resemblyzer import VoiceEncoder
                self._encoder = VoiceEncoder("cpu", verbose=False)
            return self._encoder

    def embed(self, pcm16: np.ndarray, sr: int = 16000) -> np.ndarray | None:
        """Blocking; call via asyncio.to_thread. Returns None for too-short/silent audio."""
        if not self.available or len(pcm16) < sr * MIN_SECONDS:
            return None
        from resemblyzer import preprocess_wav
        wav = preprocess_wav(pcm16.astype(np.float32) / 32768.0, source_sr=sr)
        if len(wav) < sr * MIN_SECONDS * 0.6:
            return None
        return self._enc().embed_utterance(wav).astype(np.float32)

    def set_samples(self, samples: dict[str, list[np.ndarray]]) -> None:
        profiles = {}
        for pid, embs in samples.items():
            if embs:
                c = np.mean(np.stack(embs), axis=0)
                profiles[pid] = c / (np.linalg.norm(c) + 1e-9)
        self.profiles = profiles

    def match(self, emb: np.ndarray, threshold: float) -> tuple[str | None, float]:
        """Best enrolled person if similarity clears the threshold *and* beats the runner-up clearly."""
        if emb is None or not self.profiles:
            return None, 0.0
        scores = sorted(((float(np.dot(emb, c)), pid) for pid, c in self.profiles.items()), reverse=True)
        best, pid = scores[0]
        margin = best - scores[1][0] if len(scores) > 1 else 1.0
        if best >= threshold and margin >= 0.04:
            return pid, best
        return None, best

"""Synthesize a transcript fixture into multi-voice table audio (for demos/tests without a real table).

Needs Piper TTS (pip install piper-tts) and four Piper voices (.onnx + .onnx.json) from
https://huggingface.co/rhasspy/piper-voices — by default en_GB-alan, en_US-ryan, en_US-amy, en_US-lessac (medium).

    python scripts/make_demo_audio.py fixtures/combat_demo.jsonl --voices ~/piper-voices --out demo/
Writes demo/table.wav (16 kHz mono, use as a fake mic) and demo/enroll_<person>.pcm (voice enrolment clips).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

VOICES = {"dm": "en_GB-alan-medium", "marcus": "en_US-ryan-medium", "priya": "en_US-amy-medium", "sam": "en_US-lessac-medium"}
ENROLL = ("My name is {n}. The old chapel bell rang seven times as we crossed the bridge. "
          "I roll for initiative and draw my weapon, ready for whatever waits in the dark.")


def tts(piper: str, voice_dir: Path, voice: str, text: str) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run([piper, "--model", str(voice_dir / f"{voice}.onnx"), "--output_file", f.name],
                       input=text.encode(), capture_output=True, check=True)
        with wave.open(f.name) as w:
            sr, a = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
    return np.interp(np.linspace(0, len(a) - 1, int(len(a) * 16000 / sr)), np.arange(len(a)), a).astype(np.int16)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("fixture")
    ap.add_argument("--voices", required=True, type=Path)
    ap.add_argument("--out", default="demo", type=Path)
    ap.add_argument("--piper", default=shutil.which("piper") or "piper")
    ap.add_argument("--gap", type=float, default=1.6)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(x) for x in Path(a.fixture).read_text().splitlines() if x.strip()]
    gap = np.zeros(int(a.gap * 16000), np.int16)
    parts = [np.zeros(32000, np.int16)]
    for r in rows:
        parts += [tts(a.piper, a.voices, VOICES[r["speaker"]], r["text"]), gap]
    parts.append(np.zeros(16000 * 20, np.int16))
    audio = np.concatenate(parts)
    with wave.open(str(a.out / "table.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(audio.tobytes())
    for pid, v in VOICES.items():
        tts(a.piper, a.voices, v, ENROLL.format(n=pid.title())).tofile(a.out / f"enroll_{pid}.pcm")
    print(f"{a.out / 'table.wav'}: {len(audio) / 16000 - 20:.0f} s of speech; enrolment clips for {', '.join(VOICES)}")


if __name__ == "__main__":
    main()

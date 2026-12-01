"""Replay a transcript fixture through the app and print what was stored.

    python scripts/replay_transcript.py fixtures/demo_session.jsonl [--fix "Vesper a thorn=Vespera Thorne"]

Each JSONL row: {"t": seconds, "speaker": person id/name (optional), "label": diarization label, "text": ...}.
Rows without "speaker" are attributed the way the room mic would be (unknown until taught).
Phase 2 adds the listener; this script will then also print the events it extracts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DMC_DATA_DIR", tempfile.mkdtemp(prefix="dmc-replay-"))
os.environ["DMC_PHONE_MIC"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("fixture")
    ap.add_argument("--fix", action="append", default=[], help='apply a DM correction mid-way: "heard=correct"')
    args = ap.parse_args()
    rows = [json.loads(x) for x in Path(args.fixture).read_text().splitlines() if x.strip()]
    app = create_app(f"sqlite:///{os.environ['DMC_DATA_DIR']}/replay.db", phone=False)
    with TestClient(app) as c:
        half = len(rows) // 2
        for i, r in enumerate(rows):
            if i == half:
                for f in args.fix:
                    heard, correct = f.split("=", 1)
                    c.post("/api/tools/add_replacement", json={"heard": heard, "correct": correct})
                    print(f"   ── DM taught: “{heard}” → “{correct}”")
            c.post("/api/dev/say", json={"text": r["text"], "person": r.get("speaker"), "channel": "replay",
                                         "diar_label": r.get("label")})
        people = c.get("/api/state").json()["people"]
        for ln in c.get("/api/transcript").json():
            who = people.get(ln["speaker_id"] or "", {}).get("name", "Unknown")
            fixed = "  (auto-fixed)" if ln["text"] != ln["raw_text"] else ""
            print(f"#{ln['id']:<3} {who:<10} {ln['text']}{fixed}")
        print("\nActions:")
        for g in c.get("/api/actions").json():
            if g["summaries"] and g["tool"] != "seed":
                print(f"  {g['actor']:<7} {'; '.join(g['summaries'])}")


if __name__ == "__main__":
    main()

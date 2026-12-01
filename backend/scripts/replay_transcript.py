"""Replay a transcript fixture through the app and print what was stored.

    python scripts/replay_transcript.py fixtures/demo_session.jsonl [--fix "Vesper a thorn=Vespera Thorne"]

Each JSONL row: {"t": seconds, "speaker": person id/name (optional), "label": diarization label, "text": ...}.
Rows without "speaker" are attributed the way the room mic would be (unknown until taught).
After each line the listener runs; the script prints what it applied (AUTO), what it only
suggested (SUGGEST), and any reference cards, then the final party/combat state.
Uses Claude when ANTHROPIC_API_KEY is set, the offline rules otherwise.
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
        shown: set = set()
        for i, r in enumerate(rows):
            if i == half:
                for f in args.fix:
                    heard, correct = f.split("=", 1)
                    c.post("/api/tools/add_replacement", json={"heard": heard, "correct": correct})
                    print(f"   ── DM taught: “{heard}” → “{correct}”")
            ln = c.post("/api/dev/say", json={"text": r["text"], "person": r.get("speaker"), "channel": "replay",
                                              "diar_label": r.get("label")}).json()
            c.post("/api/listener/flush")
            people = c.get("/api/state").json()["people"]
            who = people.get(ln["speaker_id"] or "", {}).get("name", "Unknown")
            fixed = "  (auto-fixed)" if ln["text"] != ln["raw_text"] else ""
            print(f"#{ln['id']:<3} {who:<9} {ln['text']}{fixed}")
            for g in c.get("/api/actions?limit=30").json():
                if ln["id"] in g["source_line_ids"] and g["summaries"] and g["group_id"] not in shown:
                    shown.add(g["group_id"])
                    tag = "SUGGEST" if g["tool"] == "suggest" else "AUTO" if g["actor"] == "auto" else g["actor"].upper()
                    print(f"      ⚡ {tag:<8} {'; '.join(g['summaries'])}")
            for card in c.get("/api/bootstrap").json()["cards"]:
                if card["id"] not in shown:
                    shown.add(card["id"])
                    print(f"      📖 {card['kind'].upper():<8} {card['title']}: {card['body'][:110].strip()}… [{card['source']}]")
        st = c.get("/api/state").json()
        if st["combat"]["combatants"] or st["party"]:
            print("\nState:")
            for cid, p in st["party"].items():
                conds = ", ".join(x["name"] for x in p["conditions"])
                print(f"  {st['characters'][cid]['name']:<18} HP {p['hp']}/{p['max_hp']}"
                      f"{' conc: ' + p['concentration']['spell'] if p['concentration'] else ''}"
                      f"{' [' + conds + ']' if conds else ''}{' ★' if p['inspiration'] else ''}"
                      f"{' slots used ' + str(p['slots_used']) if p['slots_used'] else ''}")
            cb = st["combat"]
            for cid, m in cb["combatants"].items():
                if m.get("kind") == "monster":
                    print(f"  {m['name']:<18} HP {m['hp']}/{m['max_hp']} init {m.get('initiative')}{' (down)' if m.get('defeated') else ''}")
            print(f"  combat: {'round ' + str(cb['round']) + ', current ' + str(cb['current']) if cb['active'] else 'not active'}")
            print(f"  open suggestions: {[s['preview'] for s in st['suggestions'].values()]}")


if __name__ == "__main__":
    main()

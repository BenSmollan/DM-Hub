"""Session wrap-up: what happened (from the event log), a "previously on…" recap, and next-session prep."""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from sqlalchemy import select

from .db import session_scope
from .models import GameSession, Setting, TranscriptLine

if TYPE_CHECKING:
    from .core import Copilot

log = logging.getLogger(__name__)

RECAP_SYSTEM = """You write the "Previously on…" recap a Dungeon Master reads aloud at the start of the next D&D session.
Write to the players in second person plural ("you"), 120–220 words, vivid but plain, past tense, in order of events.
Only use the facts given. Never reveal anything marked DM-only or secret. End with exactly where the party is now.
Then, on a new line starting "Left off:", one sentence for the DM: the precise situation when play stopped."""


def facts(cp: "Copilot", session_id: int) -> dict:
    """Everything that happened in one session, from the append-only log (undone actions excluded)."""
    from .events.log import undone_groups
    events = [e for e in cp.log.events if e.get("session_id") == session_id]
    undone = undone_groups(cp.log.events)
    live = [e for e in events if e["group_id"] not in undone and e["type"] != "undo"]
    st = cp.log.state
    out = {"combats": [], "met": [], "places": [], "loot": [], "quests": [], "threads": [], "notes": [], "downed": [],
           "rests": []}
    for e in live:
        p, t = e["payload"], e["type"]
        if t == "combat_end":
            out["combats"].append({"defeated": p.get("defeated", []), "xp": p.get("xp", 0)})
        elif t == "world_meet" and e["summary"]:
            out["met"].append(st.get("world", {}).get(p["id"], {}).get("name", "someone"))
        elif t == "scene_set":
            if not out["places"] or out["places"][-1] != p["title"]:
                out["places"].append(p["title"])
        elif t == "ledger_add":
            out["loot"].append(e["summary"])
        elif t == "quest_upsert":
            out["quests"].append(e["summary"])
        elif t == "thread_upsert":
            out["threads"].append(e["summary"])
        elif t == "note_add" and p.get("kind") != "secret":
            out["notes"].append(p["text"])
        elif t == "rest":
            out["rests"].append(p["kind"])
        elif t == "damage" and "dying" in e["summary"]:
            out["downed"].append(e["summary"].split(" takes")[0])
    with session_scope() as s:
        gs = s.get(GameSession, session_id)
        out["session"] = {"number": gs.number, "started": gs.started_at.isoformat() if gs.started_at else None,
                          "ended": gs.ended_at.isoformat() if gs.ended_at else None}
        lines = s.scalars(select(TranscriptLine).where(TranscriptLine.session_id == session_id).order_by(TranscriptLine.id)).all()
        out["lines"] = len(lines)
        out["last_lines"] = [cp._line_dict(r)["text"] for r in lines[-12:]]
    out["where"] = st.get("adventure", {}).get("scene_title") or st.get("location") or ""
    return out


def _place(t: str) -> str:
    import re
    t = re.sub(r"^(?:(?:area|room)\s+)?[A-Z]?\d{1,3}[a-z]?[.:)]\s*", "", t, flags=re.I).strip()
    return t if t[:4].lower() == "the " else f"the {t}"


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def offline_recap(f: dict) -> str:
    bits = []
    if f["places"]:
        bits.append("You made your way through " + _and([_place(p) for p in f["places"]]) + ".")
    if f["met"]:
        bits.append("You met " + _and(f["met"]) + ".")
    for c in f["combats"]:
        if c["defeated"]:
            import re
            kinds: dict[str, int] = {}
            for d in c["defeated"]:
                base = re.sub(r"\s+\d+$", "", d)
                kinds[base] = kinds.get(base, 0) + 1
            foes = _and([f"{n} {k.lower()}" if n > 1 else f"a {k.lower()}" for k, n in kinds.items()])
            bits.append(f"You fought and defeated {foes} ({c['xp']} XP).")
    if f["downed"]:
        bits.append(", ".join(dict.fromkeys(f["downed"])) + " went down during the fighting.")
    if f["loot"]:
        bits.append("You came away with " + _and([x.split(": ", 1)[-1] for x in f["loot"]]) + ".")
    if f["quests"]:
        bits.append(" ".join(q + "." for q in f["quests"]))
    if f["rests"]:
        bits.append("You took a " + " and a ".join(f["rests"]) + " rest.")
    if f["notes"]:
        bits.append("Notes: " + " ".join(f["notes"]))
    if f["where"]:
        bits.append(f"When we stopped, you were in {_place(f['where'])}.")
    return " ".join(bits) or "Nothing was recorded this session."


def stored(session_id: int) -> dict | None:
    with session_scope() as s:
        r = s.get(Setting, f"_recap_{session_id}")
        return r.value if r else None


def store(session_id: int, data: dict) -> None:
    with session_scope() as s:
        s.merge(Setting(key=f"_recap_{session_id}", value=data))


async def generate(cp: "Copilot", session_id: int, client=None) -> dict:
    f = facts(cp, session_id)
    result = {"session_id": session_id, "number": f["session"]["number"], "offline": offline_recap(f), "facts": {
        k: v for k, v in f.items() if k != "last_lines"}}
    from .config import env
    if env.anthropic_api_key or client:
        try:
            import anthropic
            client = client or anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=120, max_retries=1)
            model = cp.settings()["llm_heavy_model"]
            from .claude import heavy
            api, extra = heavy(client, model)
            msg = await api.create(
                model=model, max_tokens=12000, system=RECAP_SYSTEM, output_config={"effort": "low"}, **extra,
                messages=[{"role": "user", "content": "Facts from the session (DM-only secrets already removed):\n"
                           + json.dumps({k: v for k, v in f.items() if k not in ("lines",)}, default=str)}])
            cp.record_llm_usage(model, msg.usage, "recap")
            text = "".join(b.text for b in msg.content if b.type == "text").strip()
            if text and msg.stop_reason != "refusal":
                recap, _, left = text.partition("Left off:")
                result["recap"] = recap.strip()
                result["left_off"] = left.strip()
        except Exception as e:
            log.warning("recap generation failed: %s", e)
            result["error"] = f"{type(e).__name__}"
    store(session_id, result)
    return result


def prep(cp: "Copilot") -> dict:
    """Checklist for the next session."""
    st = cp.log.state
    adv = st.get("adventure", {})
    nxt = cp.adventures.next_scenes(adv["active"], adv.get("scene")) if adv.get("active") else []
    enc = {e["node_id"]: e for e in cp.adventures.encounters()} if adv.get("active") else {}
    party = []
    for cid, ch in st["characters"].items():
        p = st["party"][cid]
        issues = []
        if p["hp"] < p["max_hp"]:
            issues.append(f"{p['hp']}/{p['max_hp']} HP")
        used = sum(p["slots_used"].values())
        if used:
            issues.append(f"{used} spell slots used")
        if p["conditions"]:
            issues.append(", ".join(c["name"] for c in p["conditions"]))
        if p["exhaustion"]:
            issues.append(f"exhaustion {p['exhaustion']}")
        if issues:
            party.append(f"{ch['name']}: " + "; ".join(issues))
    return {
        "where": adv.get("scene_title") or st.get("location") or "",
        "next_scenes": [{**n, "difficulty": (enc.get(n["id"], {}).get("difficulty") or {}).get("difficulty"),
                         "unresolved": enc.get(n["id"], {}).get("unresolved", [])} for n in nxt],
        "quests": [q for q in st.get("quests", {}).values() if q.get("status", "open") == "open"],
        "threads": [t for t in st.get("threads", {}).values() if t.get("status", "open") == "open"],
        "party": party,
        "suggestions": [s["preview"] for s in st.get("suggestions", {}).values()],
        "npcs_unmet_nearby": [e["name"] for e in st.get("world", {}).values() if e.get("kind") == "npc" and not e.get("met")][:12],
    }

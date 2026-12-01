"""Markdown export of the campaign: party, wiki, quests, loose threads, ledger, recaps and notes."""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from .db import session_scope
from .models import GameSession

if TYPE_CHECKING:
    from .core import Copilot


def to_markdown(cp: "Copilot") -> str:
    from . import recap
    st = cp.log.state
    out = [f"# {st['campaign']['name']}", f"_Rules: {st['campaign']['rules_version']}_", ""]
    out += ["## Party", ""]
    for cid, ch in st["characters"].items():
        p = st["party"][cid]
        cls = " / ".join(f"{c['name']} {c['level']}" for c in ch.get("classes", []))
        player = st["people"].get(ch.get("player") or "", {}).get("name", "")
        out.append(f"- **{ch['name']}** ({ch.get('race', '')} {cls}){' — ' + player if player else ''}: "
                   f"HP {p['hp']}/{p['max_hp']}, AC {ch['ac']}{' ★' if p['inspiration'] else ''}")
    for kind, title in (("npc", "NPCs"), ("place", "Places"), ("faction", "Factions"), ("item", "Items")):
        es = [e for e in st.get("world", {}).values() if e["kind"] == kind]
        if es:
            out += ["", f"## {title}", ""]
            for e in sorted(es, key=lambda e: e["name"]):
                line = f"- **{e['name']}**" + (f" — {e['description']}" if e.get("description") else "")
                if e.get("status"):
                    line += f" _({e['status']})_"
                if e.get("met"):
                    line += f" · met in session {e['met'].get('session') or '?'}"
                out.append(line)
                if e.get("notes"):
                    out.append(f"  - Voice/notes: {e['notes']}")
                if e.get("secret"):
                    out.append(f"  - 🔒 DM only: {e['secret']}")
                for k in e.get("knows", []):
                    out.append(f"  - Known by {', '.join(k['who']) or 'the party'}: {k['fact']}")
    visited = st.get("adventure", {}).get("visited", [])
    if visited and st.get("adventure", {}).get("active"):
        titles = {n["id"]: n["title"] for n in cp.adventures.nodes(st["adventure"]["active"])}
        out += ["", "## Places visited", ""] + [f"- {titles.get(v, v)}" for v in visited]
    if st.get("quests"):
        out += ["", "## Quests", ""] + [f"- [{'x' if q.get('status') == 'done' else ' '}] **{q['title']}** ({q.get('status', 'open')})"
                                        + (f" — {q['notes']}" if q.get("notes") else "") for q in st["quests"].values()]
    if st.get("threads"):
        out += ["", "## Loose threads", ""] + [f"- [{'x' if t.get('status') == 'resolved' else ' '}] {t['text']}" for t in st["threads"].values()]
    if st.get("ledger"):
        gp = sum(e.get("gp") or 0 for e in st["ledger"])
        xp = sum(e.get("xp") or 0 for e in st["ledger"])
        out += ["", f"## Loot & XP (total {gp:g} gp, {xp} XP)", ""]
        for e in st["ledger"]:
            bits = [x for x in (f"{e.get('quantity', 1)} × {e['item']}" if e.get("item") else "", f"{e['gp']:g} gp" if e.get("gp") else "",
                                f"{e['xp']} XP" if e.get("xp") else "") if x]
            out.append(f"- {', '.join(bits)}" + (f" → {e['to']}" if e.get("to") else "") + (f" ({e['note']})" if e.get("note") else ""))
    with session_scope() as s:
        sessions = s.scalars(select(GameSession).where(GameSession.campaign_id == cp.campaign_id).order_by(GameSession.id)).all()
        ids = [(g.id, g.number) for g in sessions]
    recaps = [(n, recap.stored(i)) for i, n in ids]
    if any(r for _, r in recaps):
        out += ["", "## Session recaps", ""]
        for n, r in recaps:
            if r:
                out += [f"### Session {n}", "", r.get("recap") or r.get("offline", ""), ""]
    notes = [n for n in st.get("notes", []) if n.get("kind") != "secret"]
    secrets = [n for n in st.get("notes", []) if n.get("kind") == "secret"]
    if notes:
        out += ["", "## Notes", ""] + [f"- ({n['kind']}) {n['text']}" for n in notes]
    if secrets:
        out += ["", "## 🔒 DM-only notes", ""] + [f"- {n['text']}" for n in secrets]
    return "\n".join(out) + "\n"

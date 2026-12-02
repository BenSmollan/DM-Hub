"""Command bar: plain-language instructions → the same tools the UI uses.

With an Anthropic key the fast live model picks tools; without one (or if the
API is down) a small offline parser handles the common commands, so the bar
never becomes useless at the table.
"""
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

from .config import env
from .events.tools import TOOLS, ToolError, anthropic_tool_schemas

if TYPE_CHECKING:
    from .core import Copilot

log = logging.getLogger(__name__)

SYSTEM = """You are the command bar of "DM Copilot", a quiet assistant for a Dungeon Master running in-person D&D 5e.
The DM types or speaks short instructions. Carry them out by calling the provided tools.

Rules:
- The DM's word is final. Do exactly what was asked; never invent extra changes.
- Refer to people by the ids or names given in the context. Transcript lines are referenced by their #id.
- If an instruction is ambiguous (e.g. two people could match), do not call a tool; ask one short question.
- If no tool can do what was asked, say so in one short sentence (some features arrive in later phases).
- After calling tools, reply with at most one short sentence. No preamble.
"""

EXTRA_TOOLS = [{
    "name": "set_listening",
    "description": "Pause or resume listening to the table microphones.",
    "input_schema": {"type": "object", "properties": {"paused": {"type": "boolean"}}, "required": ["paused"]},
}]


async def run_command(cp: "Copilot", text: str, *, actor: str = "command") -> dict:
    text = text.strip()
    if not text:
        return {"ok": False, "message": "Empty command"}
    quick = await _offline(cp, text, actor)
    if quick is not None:
        return quick
    if not env.anthropic_api_key:
        table = await _as_table_talk(cp, text, actor)
        if table is not None:
            return table
        return {"ok": False, "message": "I didn't catch that offline. Try: undo, “we're at the tavern”, “start the fight”, "
                                         "“Thorin takes 7”, “note: …”. Add ANTHROPIC_API_KEY for anything else."}
    try:
        return await _llm(cp, text, actor)
    except Exception as e:
        log.exception("command LLM failed")
        return {"ok": False, "message": f"Assistant unavailable ({type(e).__name__}). Offline commands still work."}


async def _offline(cp: "Copilot", text: str, actor: str) -> dict | None:
    t = text.lower().strip(" .!")
    if re.fullmatch(r"undo( that| last( action)?)?", t):
        g = await cp.execute("undo", {}, actor=actor)
        return {"ok": bool(g), "message": "Undone." if g else "Nothing to undo."}
    if re.fullmatch(r"redo( that)?", t):
        g = await cp.execute("redo", {}, actor=actor)
        return {"ok": bool(g), "message": "Redone." if g else "Nothing to redo."}
    if m := re.fullmatch(r"(?:rewind|go back)\s+(\d+(?:\.\d+)?)\s*(?:m|min|mins|minutes?)", t):
        g = await cp.execute("rewind", {"minutes": float(m.group(1))}, actor=actor)
        return {"ok": bool(g), "message": f"Rewound {m.group(1)} min (Ctrl+Shift+Z to restore)." if g else "Nothing to rewind."}
    if t in ("pause", "pause listening", "stop listening"):
        await cp.set_paused(True)
        return {"ok": True, "message": "Listening paused."}
    if t in ("resume", "resume listening", "start listening", "unpause"):
        await cp.set_paused(False)
        return {"ok": True, "message": "Listening resumed."}
    if m := re.fullmatch(r"(note|secret|todo|hook)\s*:\s*(.+)", text.strip(), flags=re.I | re.S):
        g = await cp.execute("add_note", {"text": m.group(2).strip(), "kind": m.group(1).lower()}, actor=actor)
        return {"ok": True, "message": "Noted.", "groups": [g]}
    if m := re.fullmatch(r"(?:(?:we'?re|we are|the party is|party is|they'?re|they are)\s+(?:now\s+)?(?:at|in|inside|entering)|"
                         r"(?:go|move|head|travel|take (?:us|them|the party))\s+(?:the party\s+)?(?:to|into|in)|"
                         r"(?:the party\s+|they\s+|we\s+)?(?:enters?|arrives? at|reach(?:es)?)|here:|scene:)\s+(.+)", t):
        return await _go(cp, m.group(1), actor)
    if re.fullmatch(r"(?:start|run|begin)\s+(?:the\s+)?(?:fight|encounter|combat|battle)(?:\s+here)?", t):
        scene = cp.log.state.get("adventure", {}).get("scene")
        node = cp.adventures.node(scene) if scene else None
        if not node or not node["data"].get("monsters"):
            return {"ok": False, "message": "No fight is written for this place. Say “roll initiative” or build one in Combat."}
        g = await cp.execute("start_encounter", {"node_id": scene}, actor=actor)
        return {"ok": bool(g), "message": f"Fight started: {node['title']}.", "groups": [g] if g else []}
    if m := re.fullmatch(r"(?:vocab|vocabulary|word|words)\s*:\s*(.+)", text.strip(), flags=re.I):
        terms = [x.strip() for x in m.group(1).split(",") if x.strip()]
        g = await cp.execute("add_vocab", {"terms": terms}, actor=actor)
        return {"ok": True, "message": f"Added {len(terms)} word(s).", "groups": [g] if g else []}
    if m := re.fullmatch(r"(?:move|moves|take|send)\s+(?:the\s+)?party\s+(?:to|into|in)\s+(?:the\s+)?(.+)", t):
        g = await cp.execute("move_party", {"location": m.group(1).strip().title()}, actor=actor)
        return {"ok": True, "message": f"Party moved to {m.group(1).strip().title()}.", "groups": [g] if g else []}
    if re.fullmatch(r"(?:next(?: turn)?|next up)", t):
        g = await cp.execute("next_turn", {}, actor=actor)
        return {"ok": True, "message": "; ".join(cp.group_summaries(g)) or "Next turn.", "groups": [g] if g else []}
    return await _offline_events(cp, text, actor)


async def _offline_events(cp: "Copilot", text: str, actor: str) -> dict | None:
    """Reuse the listener's offline rules: the DM said it to the command bar, so it's authoritative."""
    from .events.play_tools import Ambiguous
    from .listener.heuristics import Extractor
    st = cp.log.state
    dm = next((pid for pid, p in st["people"].items() if p["role"] == "dm"), None)
    ex = Extractor(st, st["campaign"]["rules_version"])
    text = re.sub(r"^(?:please\s+)?(?:give)\b", "Give", text.strip())
    cands, _ = ex.extract([{"id": 0, "text": text, "speaker_id": dm, "speaker_source": "typed"}], [])
    cands = [c for c in cands if c.confidence >= 0.5 and not c.options]
    if not cands:
        return None
    groups, msgs = [], []
    for c in cands:
        try:
            g = await cp.execute(c.tool, c.params, actor=actor)
        except Ambiguous as e:
            return {"ok": False, "message": f"Which one? {', '.join(e.options)}", "groups": groups}
        except ToolError as e:
            msgs.append(str(e))
            continue
        if g:
            groups.append(g)
            msgs += cp.group_summaries(g)
    return {"ok": bool(groups), "message": "; ".join(msgs) or "No change.", "groups": groups}


def _context(cp: "Copilot") -> str:
    st = cp.log.state
    people = [{"id": p["id"], "name": p["name"], "role": p["role"], "character": p.get("character_name", "")}
              for p in st["people"].values()]
    lines = [f'#{ln["id"]} [{cp.person_name(ln["speaker_id"])}] {ln["text"]}' for ln in cp.recent_lines(15)]
    actions = [f'{g["group_id"]}: {"; ".join(g["summaries"])[:100]}{" (undone)" if g["undone"] else ""}'
               for g in cp.log.groups()[-8:] if g["summaries"]]
    return (f"Campaign: {st['campaign']['name']} (rules {st['campaign']['rules_version']})\n"
            f"People: {json.dumps(people)}\n"
            "Recent transcript:\n" + "\n".join(lines or ["(none)"]) + "\n"
            "Recent actions:\n" + "\n".join(actions or ["(none)"]))


async def _llm(cp: "Copilot", text: str, actor: str) -> dict:
    import anthropic

    client = anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=20, max_retries=1)
    model = cp.settings()["llm_live_model"]
    tools = anthropic_tool_schemas() + EXTRA_TOOLS
    messages = [{"role": "user", "content": f"<context>\n{_context(cp)}\n</context>\n\nDM: {text}"}]
    groups, notes, ok = [], [], True
    for _round in range(2):
        resp = await client.messages.create(
            model=model, max_tokens=2048, tools=tools,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": "low"}, messages=messages)
        cp.record_llm_usage(model, resp.usage, "command")
        uses = [b for b in resp.content if b.type == "tool_use"]
        reply = " ".join(b.text for b in resp.content if b.type == "text").strip()
        if not uses:
            return {"ok": ok, "message": reply or ("Done." if groups else "No change."), "groups": groups, "notes": notes}
        results, errored = [], False
        for u in uses:
            try:
                if u.name == "set_listening":
                    await cp.set_paused(bool(u.input.get("paused")))
                    out = "ok"
                else:
                    g = await cp.execute(u.name, dict(u.input), actor=actor)
                    if g:
                        groups.append(g)
                    out = f"ok (action {g})" if g else "no change"
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": out})
            except (ToolError, ValueError) as e:
                errored, ok = True, False
                notes.append(str(e))
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": str(e), "is_error": True})
        if not errored:  # skip the second round-trip when everything worked: faster at the table
            summary = "; ".join(s for g in groups for s in cp.group_summaries(g)) or reply
            return {"ok": True, "message": summary or "Done.", "groups": groups}
        messages += [{"role": "assistant", "content": resp.content}, {"role": "user", "content": results}]
    return {"ok": ok, "message": "; ".join(notes) or "Done.", "groups": groups, "notes": notes}


__all__ = ["run_command", "TOOLS"]


async def _go(cp: "Copilot", spoken: str, actor: str) -> dict:
    """Move the party to a place in the adventure, matched forgivingly ("the north farm")."""
    from .listener.places import match_place
    scenes = cp.adventures.scenes()
    if not scenes:
        place = re.sub(r"^(?:the|a|an)\s+", "", spoken.strip().strip("."), flags=re.I).title()
        g = await cp.execute("move_party", {"location": place}, actor=actor)
        return {"ok": True, "message": f"The party is at {place}.", "groups": [g] if g else []}
    hit = match_place(spoken, scenes)
    ref = str(hit[0]) if hit else spoken
    try:
        g = await cp.execute("set_scene", {"scene": ref}, actor=actor)
    except ToolError as e:
        return {"ok": False, "message": str(e)}
    title = next((t for i, t in scenes if str(i) == ref), spoken)
    return {"ok": True, "message": f"The party is at {title}." if g else f"Already at {title}.", "groups": [g] if g else []}


async def _as_table_talk(cp: "Copilot", text: str, actor: str) -> dict | None:
    """Offline: read the command the way the listener reads the DM at the table ("Thorin takes 7",
    "the wolf is prone") and apply what it finds. Typed by the DM, so it counts as the DM's word."""
    from .listener.heuristics import Extractor
    st = cp.log.state
    dm = next((pid for pid, p in st["people"].items() if p["role"] == "dm"), None)
    ex = Extractor(st, st["campaign"]["rules_version"], scenes=cp.adventures.scenes())
    cands, _ = ex.extract([{"id": -1, "text": text, "speaker_id": dm}], [])
    cands = [c for c in cands if c.confidence >= 0.5 and not c.options]
    if not cands:
        return None
    groups, said = [], []
    for c in cands:
        try:
            g = await cp.execute(c.tool, c.params, actor=actor)
        except ToolError as e:
            said.append(str(e))
            continue
        if g:
            groups.append(g)
            grp = next((x for x in reversed(cp.log.groups()) if x["group_id"] == g), None)
            said += grp["summaries"] if grp else []
    if not groups and not said:
        return None
    return {"ok": bool(groups), "message": "; ".join(said) or "Nothing changed.", "groups": groups}

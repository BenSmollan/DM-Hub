"""Claude-based event extraction for the live loop (fast model, prompt-cached system prompt + tools)."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..events.play_tools import combat_snapshot
from ..events.tools import TOOLS
from .heuristics import Candidate

if TYPE_CHECKING:
    from ..core import Copilot

LISTENER_TOOLS = ["apply_damage", "heal", "set_hp", "set_temp_hp", "set_condition", "set_concentration", "death_save",
                  "set_initiative", "start_combat", "add_monsters", "next_turn", "set_turn", "end_combat", "use_spell_slot",
                  "use_resource", "set_inspiration", "use_legendary_action", "use_legendary_resistance", "set_recharge",
                  "use_reaction", "rest", "move_party", "dismiss_prompt", "set_scene",
                  "remember", "met_npc", "note_knowledge", "quest", "loose_thread", "add_loot"]


def _tool_reference() -> str:
    lines = []
    for name in LISTENER_TOOLS:
        spec = TOOLS[name]
        props = spec.params.model_json_schema().get("properties", {})
        args = ", ".join(f"{k}: {v.get('type', 'any') if 'anyOf' not in v else '|'.join(x.get('type', '?') for x in v['anyOf'])}"
                         for k, v in props.items())
        lines.append(f"- {name}({args}): {spec.description}")
    return "\n".join(lines)


SYSTEM = """You are the silent listener of "DM Copilot", running during a live, in-person D&D 5e session.
You read the table's transcript and report game-state changes as structured events. The DM sees each event as
either an automatically applied change (with Undo) or an "Apply?" suggestion, depending on your confidence.

How to read the table:
- Rely on WHAT was said first and WHO said it second. Speaker labels can be wrong or "unknown voice".
  "Lia swings her sword... 9 damage" is about Lia even if the speaker label is wrong.
  If the content and the speaker label conflict, lower your confidence instead of guessing.
- Players usually report their own attacks and damage against monsters; the DM narrates monster attacks on PCs.
- A number "to hit" or an attack roll is NOT damage. A miss deals no damage. Rolls without a stated result change nothing.
- Initiative values are totals ("I got a 17"). When the DM says "roll initiative", start combat (with the monsters
  that were just described) unless combat is already running.
- "X is up" / "X's turn" from the DM means next_turn only if X is the next creature in the order.
- Casting a concentration spell means set_concentration; a levelled spell uses a slot (use the stated level if upcast).
- Use creature ids or exact names from the state. If the target is unclear ("the closest one", "him"), still emit
  the event with your best guess and confidence below 0.6, and put plausible alternatives in "options".
- Only report changes stated in the NEW lines. Earlier lines are context; their effects are already applied
  (see recent actions). Never repeat an action that is already in recent actions.
- Do not invent anything. Nothing changed → report no events.
- Rules questions (a player or the DM unsure how a rule works) go in "rules_questions" with a short search query.
- Campaign memory: when a named NPC or place comes up for the first time, use met_npc (or remember with details).
  Quests accepted or completed → quest. Promises, mysteries and foreshadowing the DM will want to remember →
  loose_thread. Treasure, coins (convert to gp) and XP awarded → add_loot. A secret learned → note_knowledge.

Confidence: 0.95 explicit and unambiguous ("the goblin takes 8 fire damage"); 0.85 clear from context; 0.6 probable;
below 0.5 a guess. Changes at 0.85 or above are applied automatically.

Available state-changing tools (call them by putting their name and params in an event):
{tools}
"""

REPORT_TOOL = {
    "name": "report",
    "description": "Report the game-state changes and rules questions found in the NEW transcript lines.",
    "input_schema": {
        "type": "object",
        "properties": {
            "events": {"type": "array", "items": {"type": "object", "properties": {
                "tool": {"type": "string", "enum": LISTENER_TOOLS},
                "params": {"type": "object"},
                "confidence": {"type": "number"},
                "line_ids": {"type": "array", "items": {"type": "integer"}},
                "reason": {"type": "string", "description": "a few words, e.g. 'Marcus: 11 slashing to goblin 1'"},
                "options": {"type": "array", "items": {"type": "object", "properties": {
                    "label": {"type": "string"}, "params": {"type": "object"}}}},
            }, "required": ["tool", "params", "confidence", "line_ids"]}},
            "rules_questions": {"type": "array", "items": {"type": "object", "properties": {
                "line_id": {"type": "integer"}, "question": {"type": "string"}, "search": {"type": "string"}},
                "required": ["line_id", "search"]}},
        },
        "required": ["events"],
    },
}


def build_context(cp: "Copilot", new_lines: list[dict], context: list[dict]) -> str:
    st = cp.log.state
    people = {pid: {"name": p["name"], "role": p["role"], "character": p.get("character_name", "")}
              for pid, p in st["people"].items()}
    party = {cid: {"name": ch["name"], "player": ch.get("player"), "hp": st["party"][cid]["hp"],
                   "max_hp": st["party"][cid]["max_hp"], "spell_slots_left": {
                       lv: mx - st["party"][cid]["slots_used"].get(lv, 0) for lv, mx in (ch.get("spell_slots") or {}).items()},
                   "resources": list((ch.get("resources") or {}).keys()),
                   "concentration": (st["party"][cid].get("concentration") or {}).get("spell")}
             for cid, ch in st["characters"].items()}
    prompts = [{"id": p["id"], "kind": p["kind"], "target": p["target"], "text": p["text"]} for p in st["prompts"].values()]
    new_ids = {ln["id"] for ln in new_lines}

    def fmt(ln):
        p = st["people"].get(ln.get("speaker_id") or "")
        who = (f"{p['name']}" + (f" (plays {p['character_name']})" if p.get("character_name") else "") + (" [DM]" if p["role"] == "dm" else "")) \
            if p else f"unknown voice{' ' + str(ln['diar_label']) if ln.get('diar_label') is not None else ''}"
        return f"{'NEW ' if ln['id'] in new_ids else ''}#{ln['id']} [{who}] {ln['text']}"

    actions = [f"{'; '.join(g['summaries'])} (lines {g['source_line_ids']})" for g in cp.log.groups()[-12:]
               if g["actor"] == "auto" and not g["undone"] and g["summaries"]]
    scenes = [{"id": i, "title": t} for i, t in cp.adventures.scenes()][:80]
    wiki = [{"name": e["name"], "kind": e["kind"], "met": bool(e.get("met"))} for e in st.get("world", {}).values()][:150]
    adv = st.get("adventure", {})
    return (f"<state>\npeople: {json.dumps(people)}\nparty: {json.dumps(party)}\n"
            f"adventure places (set_scene with the id: confidence 0.9 when the DM narrates the party arriving there; "
            f"confidence 0.6 when someone only proposes going there, e.g. 'let's check out the farm', so the DM is asked): "
            f"{json.dumps(scenes)}\n"
            f"current place: {adv.get('scene_title') or 'unknown'}\n"
            f"campaign wiki: {json.dumps(wiki)}\n"
            f"combat: {json.dumps(combat_snapshot(st))}\nopen prompts: {json.dumps(prompts)}\n</state>\n"
            f"<recent_actions>\n" + "\n".join(actions or ["(none)"]) + "\n</recent_actions>\n"
            "<transcript>\n" + "\n".join(fmt(x) for x in context + new_lines) + "\n</transcript>\n"
            "Report the changes in the NEW lines.")


async def llm_extract(cp: "Copilot", new_lines: list[dict], context: list[dict], client=None) -> tuple[list[Candidate], list[dict]]:
    import anthropic

    from ..config import env
    client = client or anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=12, max_retries=1)
    model = cp.settings()["llm_live_model"]
    resp = await client.messages.create(
        model=model, max_tokens=6000, tools=[REPORT_TOOL],
        system=[{"type": "text", "text": SYSTEM.replace("{tools}", _tool_reference()), "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": build_context(cp, new_lines, context)}])
    cp.record_llm_usage(model, resp.usage, "listener")
    cands, questions = [], []
    valid_ids = {ln["id"] for ln in new_lines}
    for block in resp.content:
        if block.type != "tool_use" or block.name != "report":
            continue
        data = block.input if isinstance(block.input, dict) else json.loads(block.input)
        for e in data.get("events", []):
            if e.get("tool") not in LISTENER_TOOLS or not isinstance(e.get("params"), dict):
                continue
            ids = [i for i in e.get("line_ids", []) if i in valid_ids] or sorted(valid_ids)[-1:]
            cands.append(Candidate(e["tool"], e["params"], float(e.get("confidence", 0.5)), ids, e.get("reason", ""),
                                   [o for o in e.get("options", []) if isinstance(o, dict) and "params" in o]))
        questions += [q for q in data.get("rules_questions", []) if q.get("search")]
    return cands, questions

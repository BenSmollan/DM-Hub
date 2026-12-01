"""Pure reducers: (state, event) -> state.

The game state is a plain JSON-serialisable dict so it can be sent to the UI
as-is and snapshotted cheaply. Reducers must be deterministic and must not
touch the database: replaying the same events always yields the same state.
"""
from __future__ import annotations

import copy
from typing import Callable

Reducer = Callable[[dict, dict], None]
REDUCERS: dict[str, Reducer] = {}


def reducer(event_type: str):
    def deco(fn: Reducer) -> Reducer:
        if event_type in REDUCERS:  # a second reducer would silently replace the first
            raise RuntimeError(f"Duplicate reducer for event type {event_type!r}")
        REDUCERS[event_type] = fn
        return fn
    return deco


def new_state() -> dict:
    return {
        "campaign": {"name": "", "rules_version": "2014"},
        "people": {},        # id -> {id, name, role, character_name, color, aliases[]}
        "vocab": {},         # term.lower() -> {term, category, source}
        "replacements": {},  # misheard.lower() -> correct  (learned from DM corrections)
        "line_edits": {},    # str(line_id) -> {text?, person_id?}
        "diar_map": {},      # "channel|epoch|label" -> person_id
        "notes": [],         # {id, text, kind, ts}
        # Phase 2 (see play_state.py)
        "characters": {}, "party": {},
        "combat": {"active": False, "round": 0, "current": None, "combatants": {}, "group_initiative": True},
        "prompts": {}, "suggestions": {}, "location": "",
        # Phase 3
        "adventure": {"active": None, "scene": None, "scene_title": "", "visited": [], "edits": {}},
        # Phase 4
        "bestiary": {},
        # Phase 5
        "maps": {},
        # Phase 6
        "world": {}, "quests": {}, "threads": {}, "ledger": [],
    }


def apply_event(state: dict, ev: dict) -> None:
    fn = REDUCERS.get(ev["type"])
    if fn is not None:
        fn(state, ev["payload"] | {"_ts": ev.get("ts"), "_id": ev.get("id")})


def fold(events: list[dict], base: dict | None = None) -> dict:
    state = copy.deepcopy(base) if base is not None else new_state()
    for ev in events:
        apply_event(state, ev)
    return state


# --- campaign -------------------------------------------------------------
@reducer("campaign_update")
def _campaign_update(s, p):
    for k in ("name", "rules_version"):
        if p.get(k) is not None:
            s["campaign"][k] = p[k]


# --- people / speakers ----------------------------------------------------
@reducer("person_upsert")
def _person_upsert(s, p):
    pid = p["id"]
    cur = s["people"].get(pid, {"id": pid, "name": "", "role": "player", "character_name": "",
                                 "color": "#8aa1ff", "aliases": []})
    for k in ("name", "role", "character_name", "color", "aliases"):
        if p.get(k) is not None:
            cur[k] = p[k]
    s["people"][pid] = cur


@reducer("person_remove")
def _person_remove(s, p):
    s["people"].pop(p["id"], None)
    s["diar_map"] = {k: v for k, v in s["diar_map"].items() if v != p["id"]}


# --- vocabulary -----------------------------------------------------------
@reducer("vocab_add")
def _vocab_add(s, p):
    term = p["term"].strip()
    if term:
        s["vocab"][term.lower()] = {"term": term, "category": p.get("category", "other"),
                                    "source": p.get("source", "manual")}


@reducer("vocab_remove")
def _vocab_remove(s, p):
    s["vocab"].pop(p["term"].strip().lower(), None)


@reducer("replacement_add")
def _replacement_add(s, p):
    s["replacements"][p["heard"].strip().lower()] = p["correct"].strip()


@reducer("replacement_remove")
def _replacement_remove(s, p):
    s["replacements"].pop(p["heard"].strip().lower(), None)


# --- transcript corrections -----------------------------------------------
@reducer("line_text_edit")
def _line_text_edit(s, p):
    s["line_edits"].setdefault(str(p["line_id"]), {})["text"] = p["text"]


@reducer("line_speaker_set")
def _line_speaker_set(s, p):
    s["line_edits"].setdefault(str(p["line_id"]), {})["person_id"] = p["person_id"]


@reducer("diar_map_set")
def _diar_map_set(s, p):
    key = f'{p["channel"]}|{p["epoch"]}|{p["label"]}'
    if p.get("person_id"):
        s["diar_map"][key] = p["person_id"]
    else:
        s["diar_map"].pop(key, None)


# --- notes ----------------------------------------------------------------
@reducer("note_add")
def _note_add(s, p):
    s["notes"].append({"id": p["id"], "text": p["text"], "kind": p.get("kind", "note"), "ts": p.get("_ts")})


from . import play_state  # noqa: E402,F401  (registers Phase 2 reducers)

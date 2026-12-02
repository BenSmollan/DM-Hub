"""Reducers for characters, party resources and combat (Phase 2).

Events carry *intent* (e.g. "8 damage to goblin-1"), and reducers apply the 5e rules
(temp HP first, dropping to 0, death saves, massive damage). Because state is a replay,
undoing an earlier heal correctly changes the result of later damage.
"""
from __future__ import annotations

from .state import reducer

TURN_SCOPED_PROMPTS = {"recharge", "death_save", "turn", "lair", "effects"}

# What a creature's own conditions mean on its turn (2014/2024 agree on these for attack rolls).
OWN_EFFECTS = {
    "poisoned": "disadvantage on attack rolls and ability checks",
    "frightened": "disadvantage on checks and attacks while the source is in sight; can't move closer to it",
    "blinded": "disadvantage on attack rolls; attacks against it have advantage",
    "restrained": "speed 0; disadvantage on attacks and Dex saves; attacks against it have advantage",
    "prone": "disadvantage on attack rolls; standing up costs half its speed",
    "grappled": "speed 0",
    "invisible": "advantage on attack rolls; attacks against it have disadvantage",
    "charmed": "can't attack the charmer",
    "incapacitated": "no actions or reactions",
    "stunned": "incapacitated, can't move; fails Str/Dex saves",
    "paralyzed": "incapacitated, can't move; fails Str/Dex saves; hits within 5 ft are crits",
    "unconscious": "incapacitated, prone; fails Str/Dex saves; hits within 5 ft are crits",
    "deafened": "can't hear",
    "petrified": "incapacitated; resistant to all damage",
}


def init_play_state(s: dict) -> None:
    s.setdefault("characters", {})   # id -> sheet (static-ish)
    s.setdefault("party", {})        # id -> live PC state
    s.setdefault("combat", {"active": False, "round": 0, "current": None, "combatants": {}, "group_initiative": True})
    s.setdefault("prompts", {})      # id -> {id, kind, text, target, data}
    s.setdefault("suggestions", {})  # id -> {id, tool, params, reason, confidence, line_ids, options}
    s.setdefault("location", "")


def _rec(s: dict, tid: str) -> dict | None:
    """The record that holds HP/conditions for a creature: party entry for PCs, combatant for monsters."""
    if tid in s["party"]:
        return s["party"][tid]
    return s["combat"]["combatants"].get(tid)


def _is_pc(s: dict, tid: str) -> bool:
    return tid in s["party"]


def _has(r: dict, cond: str) -> bool:
    return any(c["name"] == cond for c in r.get("conditions", []))


def _add_cond(r: dict, cond: dict) -> None:
    r["conditions"] = [c for c in r.get("conditions", []) if c["name"] != cond["name"]] + [cond]


def _remove_cond(r: dict, name: str, source: str | None = None) -> None:
    r["conditions"] = [c for c in r.get("conditions", []) if not (c["name"] == name and (source is None or c.get("source") == source))]


def new_pc_state(max_hp: int) -> dict:
    return {"hp": max_hp, "max_hp": max_hp, "temp_hp": 0, "conditions": [], "exhaustion": 0, "slots_used": {},
            "resources_used": {}, "inspiration": False, "concentration": None,
            "death_saves": {"success": 0, "failure": 0}, "stable": False, "dead": False}


# ---------------------------------------------------------------------------
# Characters
# ---------------------------------------------------------------------------
@reducer("character_upsert")
def _character_upsert(s, p):
    init_play_state(s)
    cid = p["id"]
    sheet = {k: v for k, v in p.items() if not k.startswith("_")}
    old = s["characters"].get(cid, {})
    s["characters"][cid] = {**old, **sheet}
    ps = s["party"].get(cid)
    max_hp = int(s["characters"][cid].get("max_hp") or 1)
    if ps is None:
        s["party"][cid] = new_pc_state(max_hp)
    elif ps["max_hp"] != max_hp:
        ps["max_hp"] = max_hp
        ps["hp"] = min(ps["hp"], max_hp)


@reducer("character_remove")
def _character_remove(s, p):
    init_play_state(s)
    s["characters"].pop(p["id"], None)
    s["party"].pop(p["id"], None)
    _drop_combatant(s, p["id"])


# ---------------------------------------------------------------------------
# Hit points
# ---------------------------------------------------------------------------
@reducer("damage")
def _damage(s, p):
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is None or r.get("dead"):
        return
    amt = max(0, int(p["amount"]))
    absorbed = min(r.get("temp_hp", 0), amt)
    r["temp_hp"] = r.get("temp_hp", 0) - absorbed
    amt -= absorbed
    if amt <= 0:
        return
    if _is_pc(s, p["target"]):
        if r["hp"] == 0:  # damage while dying: death save failure(s), massive damage kills
            if amt >= r["max_hp"]:
                r["dead"] = True
            else:
                r["stable"] = False
                r["death_saves"]["failure"] += 2 if p.get("critical") else 1
                if r["death_saves"]["failure"] >= 3:
                    r["dead"] = True
            return
        overflow = amt - r["hp"]
        r["hp"] = max(0, r["hp"] - amt)
        if r["hp"] == 0:
            if overflow >= r["max_hp"]:
                r["dead"] = True
            else:
                _add_cond(r, {"name": "unconscious", "rounds": None, "source": "dying"})
                r["death_saves"] = {"success": 0, "failure": 0}
                r["stable"] = False
            r["concentration"] = None
    else:
        r["hp"] = max(0, r["hp"] - amt)
        if r["hp"] == 0:
            r["defeated"] = True
            r["concentration"] = None


@reducer("heal")
def _heal(s, p):
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is None or r.get("dead"):
        return
    r["hp"] = min(r["max_hp"], r["hp"] + max(0, int(p["amount"])))
    if r["hp"] > 0:
        _wake(r)


def _wake(r: dict) -> None:
    _remove_cond(r, "unconscious", "dying")
    if "death_saves" in r:
        r["death_saves"] = {"success": 0, "failure": 0}
        r["stable"] = False
    if "death_saves" not in r:  # monsters
        r["defeated"] = False


@reducer("hp_set")
def _hp_set(s, p):
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is None:
        return
    if p.get("max_hp") is not None:
        r["max_hp"] = max(1, int(p["max_hp"]))
    if p.get("hp") is not None:
        r["hp"] = max(0, min(r["max_hp"], int(p["hp"])))
        if r["hp"] > 0:
            r["dead"] = False if "dead" in r else r.get("dead")
            _wake(r)
        elif not _is_pc(s, p["target"]):
            r["defeated"] = True
    if p.get("temp_hp") is not None:
        r["temp_hp"] = max(0, int(p["temp_hp"]))


@reducer("death_save")
def _death_save(s, p):
    init_play_state(s)
    r = s["party"].get(p["target"])
    if r is None or r["dead"] or r["hp"] > 0:
        return
    key = "success" if p["success"] else "failure"
    r["death_saves"][key] = min(3, r["death_saves"][key] + int(p.get("count", 1)))
    if r["death_saves"]["failure"] >= 3:
        r["dead"] = True
    elif r["death_saves"]["success"] >= 3:
        r["stable"] = True


@reducer("revive")
def _revive(s, p):  # DM override: "actually she's alive"
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is not None:
        r["dead"] = False
        r["hp"] = max(r["hp"], int(p.get("hp", 1)))
        _wake(r)


# ---------------------------------------------------------------------------
# Conditions, concentration, resources
# ---------------------------------------------------------------------------
@reducer("condition_set")
def _condition_set(s, p):
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is None:
        return
    name = p["condition"]
    if name == "exhaustion":
        r["exhaustion"] = max(0, min(6, int(p.get("level", 0))))
        if r["exhaustion"] >= 6 and "dead" in r:
            r["dead"] = True
        return
    if p.get("active", True):
        _add_cond(r, {"name": name, "rounds": p.get("rounds"), "note": p.get("note", ""), "source": p.get("source", "")})
        if name in ("unconscious", "paralyzed", "petrified", "stunned", "incapacitated"):
            r["concentration"] = None
    else:
        _remove_cond(r, name)


@reducer("concentration_set")
def _concentration_set(s, p):
    init_play_state(s)
    r = _rec(s, p["target"])
    if r is not None:
        r["concentration"] = {"spell": p["spell"]} if p.get("spell") else None


@reducer("slot_use")
def _slot_use(s, p):
    init_play_state(s)
    r = s["party"].get(p["target"])
    if r is None:
        return
    lvl = str(p["level"])
    mx = int((s["characters"].get(p["target"], {}).get("spell_slots") or {}).get(lvl, 0))
    r["slots_used"][lvl] = max(0, min(mx, r["slots_used"].get(lvl, 0) + int(p.get("count", 1))))


@reducer("resource_use")
def _resource_use(s, p):
    init_play_state(s)
    r = s["party"].get(p["target"])
    if r is None:
        return
    res = (s["characters"].get(p["target"], {}).get("resources") or {}).get(p["resource"], {})
    mx = int(res.get("max", 99))
    r["resources_used"][p["resource"]] = max(0, min(mx, r["resources_used"].get(p["resource"], 0) + int(p.get("count", 1))))


@reducer("inspiration_set")
def _inspiration_set(s, p):
    init_play_state(s)
    r = s["party"].get(p["target"])
    if r is not None:
        r["inspiration"] = bool(p["on"])


@reducer("rest")
def _rest(s, p):
    init_play_state(s)
    for cid in p["targets"]:
        r, sheet = s["party"].get(cid), s["characters"].get(cid, {})
        if r is None or r["dead"]:
            continue
        for name, res in (sheet.get("resources") or {}).items():
            if p["kind"] == "long" or res.get("recharge") == "short":
                r["resources_used"][name] = 0
        if sheet.get("pact_magic") or p["kind"] == "long":
            r["slots_used"] = {}
        if p["kind"] == "long":
            r["hp"] = r["max_hp"]
            r["temp_hp"] = 0
            r["exhaustion"] = max(0, r["exhaustion"] - 1)
            _wake(r)


# ---------------------------------------------------------------------------
# Combat
# ---------------------------------------------------------------------------
def turn_order(s: dict) -> list[str]:
    cs = s["combat"]["combatants"]

    def key(cid):
        c = cs[cid]
        return (-(c.get("initiative") if c.get("initiative") is not None else -99), -c.get("init_bonus", 0),
                c.get("name", cid))
    return sorted(cs, key=key)


def _alive_for_turns(s: dict, cid: str) -> bool:
    c = s["combat"]["combatants"][cid]
    if c.get("kind") == "pc":
        r = s["party"].get(cid)
        return bool(r) and not r["dead"]
    return not c.get("defeated")


def _drop_combatant(s, cid):
    cb = s["combat"]
    if cid not in cb["combatants"]:
        return
    if cb["current"] == cid:  # keep the turn pointer on a creature that is still here
        order = turn_order(s)
        i = order.index(cid)
        nxt = [x for x in order[i + 1:] + order[:i] if x != cid]
        cb["current"] = nxt[0] if nxt else None
    cb["combatants"].pop(cid)


@reducer("combat_start")
def _combat_start(s, p):
    init_play_state(s)
    cb = s["combat"]
    cb.update(active=True, round=1, current=None)
    if p.get("group_initiative") is not None:
        cb["group_initiative"] = bool(p["group_initiative"])
    for cid in p.get("pcs", []):
        if cid in s["characters"] and cid not in cb["combatants"]:
            cb["combatants"][cid] = {"id": cid, "kind": "pc", "name": s["characters"][cid]["name"],
                                     "initiative": None, "init_bonus": s["characters"][cid].get("init_bonus", 0),
                                     "reaction_used": False}


@reducer("combat_end")
def _combat_end(s, p):
    init_play_state(s)
    if p.get("xp"):  # the ledger remembers XP from every fight
        s.setdefault("ledger", []).append({"xp": p["xp"], "item": None, "gp": None, "to": None, "quantity": 1,
                                           "note": "defeated " + ", ".join(p.get("defeated", [])), "ts": p.get("_ts"), "eid": p.get("_id")})
    s["combat"] = {"active": False, "round": 0, "current": None, "combatants": {},
                   "group_initiative": s["combat"].get("group_initiative", True)}
    s["prompts"] = {k: v for k, v in s["prompts"].items() if v["kind"] not in TURN_SCOPED_PROMPTS | {"concentration", "tactics"}}


@reducer("combatant_add")
def _combatant_add(s, p):
    init_play_state(s)
    c = {k: v for k, v in p.items() if not k.startswith("_")}
    c.setdefault("conditions", [])
    c.setdefault("temp_hp", 0)
    c.setdefault("reaction_used", False)
    s["combat"]["combatants"][c["id"]] = c


@reducer("combatant_remove")
def _combatant_remove(s, p):
    init_play_state(s)
    _drop_combatant(s, p["id"])


@reducer("combatant_update")
def _combatant_update(s, p):
    init_play_state(s)
    c = s["combat"]["combatants"].get(p["target"])
    if c is None:
        return
    for k, v in p["fields"].items():
        if k == "max_hp":
            c["max_hp"] = max(1, int(v))
            c["hp"] = min(c.get("hp", c["max_hp"]), c["max_hp"])
        elif k == "statblock":
            c["statblock"] = {**c.get("statblock", {}), **v}
        else:
            c[k] = v


@reducer("initiative_set")
def _initiative_set(s, p):
    init_play_state(s)
    cs = s["combat"]["combatants"]
    c = cs.get(p["target"])
    if c is None:
        return
    targets = [c]
    if p.get("group") and c.get("group"):
        targets = [x for x in cs.values() if x.get("group") == c["group"]]
    for x in targets:
        x["initiative"] = int(p["value"])


@reducer("turn_advance")
def _turn_advance(s, p):
    init_play_state(s)
    cb = s["combat"]
    order = [c for c in turn_order(s) if cb["combatants"][c].get("initiative") is not None and _alive_for_turns(s, c)]
    if not cb["active"] or not order:
        return
    s["prompts"] = {k: v for k, v in s["prompts"].items() if v["kind"] not in TURN_SCOPED_PROMPTS}
    step = -1 if p.get("back") else 1
    full = turn_order(s)
    if cb["current"] is None:
        cb["current"], cb["round"] = order[0], max(1, cb["round"])
    else:
        # walk the full order (the current creature may have just been defeated)
        i = full.index(cb["current"]) if cb["current"] in full else -1
        for _ in range(len(full)):
            i += step
            if i >= len(full):
                i, cb["round"] = 0, cb["round"] + 1
                if any(x.get("lair") for x in cb["combatants"].values() if not x.get("defeated")):
                    s["prompts"][f"{p.get('_id')}-lair"] = {"id": f"{p.get('_id')}-lair", "kind": "lair", "target": None,
                                                            "text": f"Round {cb['round']}: lair action on initiative count 20", "data": {}}
            elif i < 0:
                i, cb["round"] = len(full) - 1, max(1, cb["round"] - 1)
            if full[i] in order:
                break
        cb["current"] = full[i]
    if not p.get("back"):
        _start_of_turn(s, cb["current"], p.get("_id"))


@reducer("turn_set")
def _turn_set(s, p):
    init_play_state(s)
    cb = s["combat"]
    if not cb["active"] or p["target"] not in cb["combatants"]:
        return
    s["prompts"] = {k: v for k, v in s["prompts"].items() if v["kind"] not in TURN_SCOPED_PROMPTS}
    full = turn_order(s)
    if cb["current"] in full and p["target"] in full and full.index(p["target"]) < full.index(cb["current"]):
        cb["round"] += 1  # jumping "backwards" in the order means a new round started
    cb["current"] = p["target"]
    cb["round"] = max(1, cb["round"])
    _start_of_turn(s, p["target"], p.get("_id"))


def _start_of_turn(s: dict, cid: str, eid) -> None:
    cb = s["combat"]
    c = cb["combatants"][cid]
    c["reaction_used"] = False
    r = _rec(s, cid)
    expired = []
    for cond in list(r.get("conditions", [])):
        if cond.get("rounds"):
            cond["rounds"] -= 1
            if cond["rounds"] <= 0:
                r["conditions"].remove(cond)
                expired.append(cond["name"])
    if expired:
        s["prompts"][f"{eid}-exp"] = {"id": f"{eid}-exp", "kind": "turn", "target": cid,
                                      "text": f"{c['name']}: {', '.join(expired)} ended", "data": {}}
    effects = [f"{x['name']}: {OWN_EFFECTS[x['name']]}" for x in r.get("conditions", []) if x["name"] in OWN_EFFECTS
               and not (x["name"] == "unconscious" and x.get("source") == "dying")]
    if r.get("exhaustion"):
        effects.append(f"exhaustion {r['exhaustion']}")
    if effects:
        s["prompts"][f"{eid}-fx"] = {"id": f"{eid}-fx", "kind": "effects", "target": cid,
                                     "text": f"{c['name']}'s turn — " + "; ".join(effects), "data": {}}
    if c.get("kind") == "pc":
        if r["hp"] == 0 and not r["stable"] and not r["dead"]:
            s["prompts"][f"{eid}-ds"] = {"id": f"{eid}-ds", "kind": "death_save", "target": cid,
                                         "text": f"{c['name']} is dying: death saving throw (DC 10)",
                                         "data": dict(r["death_saves"])}
        return
    c["legendary_used"] = 0
    pending = [a for a, ok in (c.get("recharge") or {}).items() if not ok]
    if pending:
        sb = c.get("statblock", {})
        mins = {a["name"]: a.get("recharge") for a in sb.get("actions", []) + sb.get("bonus_actions", []) if a.get("recharge")}
        txt = ", ".join(f"{a} ({mins.get(a, 6)}–6)" if mins.get(a, 6) < 6 else f"{a} (6)" for a in pending)
        s["prompts"][f"{eid}-rc"] = {"id": f"{eid}-rc", "kind": "recharge", "target": cid,
                                     "text": f"{c['name']}: roll recharge for {txt}", "data": {"actions": pending}}


@reducer("legendary_use")
def _legendary_use(s, p):
    init_play_state(s)
    c = s["combat"]["combatants"].get(p["target"])
    if c:
        mx = c.get("statblock", {}).get("legendary_per_round", 3)
        c["legendary_used"] = max(0, min(mx, c.get("legendary_used", 0) + int(p.get("cost", 1))))


@reducer("legendary_resistance_use")
def _lr_use(s, p):
    init_play_state(s)
    c = s["combat"]["combatants"].get(p["target"])
    if c:
        mx = c.get("statblock", {}).get("legendary_resistance", 0)
        c["lr_used"] = max(0, min(mx, c.get("lr_used", 0) + int(p.get("count", 1))))


@reducer("recharge_set")
def _recharge_set(s, p):
    init_play_state(s)
    c = s["combat"]["combatants"].get(p["target"])
    if c is not None:
        c.setdefault("recharge", {})[p["action"]] = bool(p["available"])


@reducer("reaction_set")
def _reaction_set(s, p):
    init_play_state(s)
    c = s["combat"]["combatants"].get(p["target"])
    if c is not None:
        c["reaction_used"] = bool(p["used"])


# ---------------------------------------------------------------------------
# Prompts, suggestions, location
# ---------------------------------------------------------------------------
@reducer("prompt_add")
def _prompt_add(s, p):
    init_play_state(s)
    pid = p.get("id") or f"p{p.get('_id')}"
    s["prompts"][pid] = {"id": pid, "kind": p["kind"], "text": p["text"], "target": p.get("target"),
                         "data": p.get("data", {})}


@reducer("prompt_dismiss")
def _prompt_dismiss(s, p):
    init_play_state(s)
    s["prompts"].pop(p["id"], None)


@reducer("suggestion_add")
def _suggestion_add(s, p):
    init_play_state(s)
    sid = p.get("id") or f"s{p.get('_id')}"
    s["suggestions"][sid] = {k: v for k, v in p.items() if not k.startswith("_")} | {"id": sid, "ts": p.get("_ts")}


@reducer("suggestion_resolve")
def _suggestion_resolve(s, p):
    init_play_state(s)
    s["suggestions"].pop(p["id"], None)


@reducer("location_set")
def _location_set(s, p):
    init_play_state(s)
    s["location"] = p["location"]


# ---------------------------------------------------------------------------
# Adventure (Phase 3)
# ---------------------------------------------------------------------------
def _adv(s: dict) -> dict:
    return s.setdefault("adventure", {"active": None, "scene": None, "scene_title": "", "visited": [], "edits": {}})


@reducer("adventure_activate")
def _adventure_activate(s, p):
    _adv(s)["active"] = p["id"]


@reducer("adventure_edit")
def _adventure_edit(s, p):
    a = _adv(s)
    a["edits"][str(p["node_id"])] = {**a["edits"].get(str(p["node_id"]), {}), **p["fields"]}


@reducer("scene_set")
def _scene_set(s, p):
    a = _adv(s)
    a["scene"], a["scene_title"] = p["node_id"], p["title"]
    if p["node_id"] not in a["visited"]:
        a["visited"].append(p["node_id"])
    init_play_state(s)
    s["location"] = p["title"]


# ---------------------------------------------------------------------------
# Bestiary (Phase 4): the campaign's own stat blocks (from the book or made by the DM). Beats the SRD.
# ---------------------------------------------------------------------------
@reducer("statblock_upsert")
def _statblock_upsert(s, p):
    s.setdefault("bestiary", {})[p["key"]] = p["statblock"]


@reducer("statblock_remove")
def _statblock_remove(s, p):
    s.setdefault("bestiary", {}).pop(p["key"], None)


# ---------------------------------------------------------------------------
# Maps (Phase 5): pins, grid, party marker per map
# ---------------------------------------------------------------------------
def _map(s: dict, mid: str) -> dict:
    return s.setdefault("maps", {}).setdefault(mid, {"pins": {}, "grid": {"on": False, "size": 4, "dx": 0, "dy": 0, "feet": 5},
                                                     "party": None, "image": None, "rotate": 0})


@reducer("map_pin_upsert")
def _map_pin_upsert(s, p):
    m = _map(s, p["map_id"])
    pin = p["pin"]
    m["pins"][pin["id"]] = {**m["pins"].get(pin["id"], {}), **pin}


@reducer("player_screen_set")
def _player_screen_set(s, p):
    s["player_screen"] = {**s.get("player_screen", {"map": None, "follow": True, "blank": False}), **p}


@reducer("map_pin_remove")
def _map_pin_remove(s, p):
    _map(s, p["map_id"])["pins"].pop(p["pin_id"], None)


@reducer("map_update")
def _map_update(s, p):
    m = _map(s, p["map_id"])
    for k, v in p["fields"].items():
        if k == "grid":
            m["grid"] = {**m["grid"], **v}
        else:
            m[k] = v

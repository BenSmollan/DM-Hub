"""Phase 2 tools: characters, party resources and combat.

Tools validate and resolve names ("the goblin", "Lia", "goblin 2"), compute friendly
summaries and side prompts (concentration checks), and return intent events.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .. import srd
from ..encounters import cr_xp
from .log import NewEvent
from .play_state import _rec, turn_order
from .tools import ToolContext, ToolError, short_id, tool

CONDITIONS = ["blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled", "incapacitated", "invisible",
              "paralyzed", "petrified", "poisoned", "prone", "restrained", "stunned", "unconscious"]
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "first": 1, "second": 2, "third": 3,
             "fourth": 4, "fifth": 5, "sixth": 6, "big": None}


TITLES = {"brother", "sister", "sir", "lady", "lord", "the", "of", "von", "van", "father", "mother"}


class Ambiguous(ToolError):
    def __init__(self, ref: str, options: list[str]):
        super().__init__(f'"{ref}" could be {", ".join(options)}')
        self.options = options


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or short_id()


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------
def resolve_creature(ctx: ToolContext, ref: str, *, alive_only: bool = True) -> str:
    """Map what someone said to a creature id. Raises Ambiguous with options when unsure."""
    st = ctx.state
    if not ref or not ref.strip():
        raise ToolError("Which creature?")
    raw = ref.strip()
    low = re.sub(r"^(the|a|an|that|this)\s+", "", raw.lower()).strip()
    cs, chars = st["combat"]["combatants"], st["characters"]
    if raw in cs or raw in chars:
        return raw
    # characters by full name, player name/alias, or any distinctive word of the name ("Aldric", "Fenwick")
    word_hits = set()
    for cid, ch in chars.items():
        names = {ch["name"].lower()}
        pl = st["people"].get(ch.get("player") or "")
        if pl:
            names |= {pl["name"].lower()} | {a.lower() for a in pl.get("aliases", [])}
        if low in names:
            return cid
        if low in {w for w in ch["name"].lower().split() if len(w) >= 3 and w not in TITLES}:
            word_hits.add(cid)
    if len(word_hits) == 1:
        return word_hits.pop()
    if len(word_hits) > 1:
        raise Ambiguous(raw, [chars[c]["name"] for c in word_hits])
    # combatants: exact display name
    for cid, c in cs.items():
        if c["name"].lower() == low:
            return cid
    rel = re.match(r"^(other|remaining|last|closest|nearest|wounded|injured|big|small|biggest|smallest)\s+(.+)$", low)
    if rel:  # "the other goblin": the only one still standing (or the most hurt for "wounded")
        word, base = rel.groups()
        base_s = base[:-1] if base.endswith("s") and not base.endswith("ss") else base
        pool = [(cid, c) for cid, c in cs.items() if c.get("kind") != "pc" and not c.get("defeated")
                and (c.get("base", "").lower() in (base, base_s) or base_s in c["name"].lower())]
        if word in ("wounded", "injured") and pool:
            pool.sort(key=lambda x: x[1]["hp"] / max(1, x[1]["max_hp"]))
            if len(pool) == 1 or pool[0][1]["hp"] / max(1, pool[0][1]["max_hp"]) < pool[1][1]["hp"] / max(1, pool[1][1]["max_hp"]):
                return pool[0][0]
        if len(pool) == 1:
            return pool[0][0]
        if pool:
            raise Ambiguous(raw, [c["name"] for _, c in pool])
        low = base
    # "goblin 2", "goblin two", "second goblin", "goblin number 2"
    m = re.match(r"^(?:(first|second|third|fourth|fifth|sixth)\s+)?(.+?)(?:\s+(?:number\s+)?(\d+|one|two|three|four|five|six))?$", low)
    ordinal = None
    base = low
    if m:
        base = m.group(2)
        tok = m.group(1) or m.group(3)
        if tok:
            ordinal = int(tok) if tok.isdigit() else NUM_WORDS.get(tok)
    base_s = base.rstrip("s") if base.endswith("s") and not base.endswith("ss") else base
    pool = [(cid, c) for cid, c in cs.items() if c.get("kind") != "pc"]
    matches = [(cid, c) for cid, c in pool
               if c.get("base", "").lower() in (base, base_s) or c["name"].lower().rstrip(" 0123456789") in (base, base_s)
               or base in c["name"].lower()]
    if ordinal is not None:
        for cid, c in matches:
            if c.get("number") == ordinal or c["name"].lower().endswith(f" {ordinal}"):
                return cid
    if alive_only:
        alive = [(cid, c) for cid, c in matches if not c.get("defeated")]
        matches = alive or matches
    if len(matches) == 1:
        return matches[0][0]
    if len(matches) > 1:
        raise Ambiguous(raw, [c["name"] for _, c in matches])
    raise ToolError(f'No creature called "{raw}" in this fight or party')


def creature_name(st: dict, cid: str) -> str:
    if cid in st["characters"]:
        return st["characters"][cid]["name"]
    c = st["combat"]["combatants"].get(cid)
    return c["name"] if c else cid


def defenses(st: dict, cid: str) -> dict:
    if cid in st["characters"]:
        ch = st["characters"][cid]
        return {k: [x.lower() for x in ch.get(k, [])] for k in ("resistances", "vulnerabilities", "immunities")}
    sb = st["combat"]["combatants"].get(cid, {}).get("statblock", {})
    return {k: sb.get(k, []) for k in ("resistances", "vulnerabilities", "immunities")}


def _defense_match(entries: list[str], dtype: str) -> tuple[bool, bool]:
    """(applies unconditionally, applies conditionally e.g. 'from nonmagical attacks')."""
    for e in entries:
        if dtype in e:
            return ("nonmagical" not in e and "silvered" not in e and "adamantine" not in e), True
    return False, False


# ---------------------------------------------------------------------------
# Characters
# ---------------------------------------------------------------------------
class ClassLevel(BaseModel):
    name: str
    level: int = 1
    subclass: str = ""


class Resource(BaseModel):
    max: int
    recharge: Literal["short", "long"] = "long"


class CharacterSheet(BaseModel):
    id: Optional[str] = Field(None, description="Existing character id to update; omit to create")
    name: str
    player: Optional[str] = Field(None, description="Person id or name of the player")
    race: str = ""
    classes: list[ClassLevel] = []
    max_hp: int = Field(ge=1)
    ac: int = 10
    speed: str = "30 ft."
    abilities: dict[str, int] = Field(default_factory=dict, description="str/dex/con/int/wis/cha scores")
    saves: dict[str, int] = Field(default_factory=dict, description="saving throw bonuses by ability")
    skills: dict[str, int] = Field(default_factory=dict, description="skill bonuses, e.g. perception: 5")
    passive_perception: Optional[int] = None
    init_bonus: Optional[int] = None
    spell_slots: dict[str, int] = Field(default_factory=dict, description='max slots by level, e.g. {"1": 4, "2": 2}')
    pact_magic: bool = False
    spell_save_dc: Optional[int] = None
    spells: list[str] = []
    resources: dict[str, Resource] = Field(default_factory=dict, description="e.g. Rage, Ki, Channel Divinity")
    resistances: list[str] = []
    immunities: list[str] = []
    vulnerabilities: list[str] = []
    features: list[str] = []
    senses: str = ""
    notes: str = ""
    source: str = "manual"


def mod(score: int | None) -> int:
    return ((score or 10) - 10) // 2


@tool("upsert_character", "Create or update a player character sheet (manual entry or import).", CharacterSheet)
def upsert_character(ctx: ToolContext, p: CharacterSheet) -> list[NewEvent]:
    st = ctx.state
    data = p.model_dump()
    cid = p.id or slug(p.name.split()[0])
    if not p.id:
        base, n = cid, 2
        while cid in st["characters"]:
            cid, n = f"{base}-{n}", n + 1
    data["id"] = cid
    abil = {k[:3].lower(): v for k, v in p.abilities.items()}
    data["abilities"] = abil
    data["level"] = sum(c.level for c in p.classes) or 1
    data["prof_bonus"] = 2 + (data["level"] - 1) // 4
    if p.init_bonus is None:
        data["init_bonus"] = mod(abil.get("dex"))
    if p.passive_perception is None:
        data["passive_perception"] = 10 + p.skills.get("perception", mod(abil.get("wis")))
    pid = ctx.resolve_person(p.player) if p.player else None
    data["player"] = pid
    evs = [NewEvent("character_upsert", data, ("Updated " if p.id else "Added character ") + p.name)]
    if pid:
        evs.append(NewEvent("person_upsert", {"id": pid, "character_name": p.name}, ""))
    if p.name.lower() not in st["vocab"]:
        evs.append(NewEvent("vocab_add", {"term": p.name, "category": "person", "source": "character"}, ""))
    return evs


class CharRef(BaseModel):
    character: str


@tool("remove_character", "Remove a player character.", CharRef)
def remove_character(ctx: ToolContext, p: CharRef) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.character)
    if cid not in ctx.state["characters"]:
        raise ToolError("That is not a player character")
    return [NewEvent("character_remove", {"id": cid}, f"Removed {creature_name(ctx.state, cid)}")]


# ---------------------------------------------------------------------------
# Hit points
# ---------------------------------------------------------------------------
class Damage(BaseModel):
    target: str = Field(description="Creature id or name, e.g. 'goblin 2', 'Lia'")
    amount: int = Field(ge=0)
    damage_type: Optional[str] = Field(None, description="fire, slashing, …")
    critical: bool = Field(False, description="Critical hit (counts as two death save failures at 0 HP)")
    ignore_defenses: bool = Field(False, description="Apply the amount as-is (DM already applied resistance)")


@tool("apply_damage", "Deal damage to a creature. Applies temp HP, resistance/vulnerability/immunity, dying rules.", Damage)
def apply_damage(ctx: ToolContext, p: Damage) -> list[NewEvent]:
    st = ctx.state
    cid = resolve_creature(ctx, p.target)
    r = _rec(st, cid)
    if r is None:
        raise ToolError(f"{creature_name(st, cid)} has no hit points tracked")
    amount, note = p.amount, ""
    dtype = (p.damage_type or "").lower().strip()
    if dtype and not p.ignore_defenses:
        d = defenses(st, cid)
        imm, imm_c = _defense_match(d["immunities"], dtype)
        res, res_c = _defense_match(d["resistances"], dtype)
        vul, _ = _defense_match(d["vulnerabilities"], dtype)
        if imm:
            amount, note = 0, f" (immune to {dtype})"
        elif res:
            amount, note = amount // 2, f" (resistant: {p.amount} → {amount})"
        elif vul:
            amount, note = amount * 2, f" (vulnerable: {p.amount} → {amount})"
        elif imm_c or res_c:
            note = f" (⚠ {'immune' if imm_c else 'resistant'} to {dtype} from nonmagical attacks: not applied)"
    name = creature_name(st, cid)
    temp = r.get("temp_hp", 0)
    after = max(0, r["hp"] - max(0, amount - temp))
    words = f"{amount}{' ' + dtype if dtype else ''}"
    summary = f"{name} takes {words}{note} ({r['hp']} → {after} HP)"
    evs = [NewEvent("damage", {"target": cid, "amount": amount, "raw_amount": p.amount, "damage_type": dtype,
                               "critical": p.critical}, summary)]
    if r.get("concentration") and amount > temp and after > 0:
        dc = max(10, amount // 2)
        spell = r["concentration"]["spell"]
        evs.append(NewEvent("prompt_add", {"kind": "concentration", "target": cid,
                                           "text": f"{name}: Constitution save DC {dc} to keep concentrating on {spell}",
                                           "data": {"dc": dc, "spell": spell}}, ""))
    if cid in st["party"] and r["hp"] > 0 and after == 0:
        evs[0].summary += " — dying"
    return evs


class Heal(BaseModel):
    target: str
    amount: int = Field(ge=0)


@tool("heal", "Restore hit points to a creature (wakes a dying PC).", Heal)
def heal(ctx: ToolContext, p: Heal) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target, alive_only=False)
    r = _rec(ctx.state, cid)
    if r is None:
        raise ToolError("No hit points tracked for that creature")
    if r.get("dead"):
        raise ToolError(f"{creature_name(ctx.state, cid)} is dead; healing needs magic like Revivify (use set_hp to override)")
    after = min(r["max_hp"], r["hp"] + p.amount)
    return [NewEvent("heal", {"target": cid, "amount": p.amount},
                     f"{creature_name(ctx.state, cid)} heals {p.amount} ({r['hp']} → {after} HP)")]


class SetHP(BaseModel):
    target: str
    hp: Optional[int] = Field(None, ge=0, description="Current HP")
    max_hp: Optional[int] = Field(None, ge=1)
    temp_hp: Optional[int] = Field(None, ge=0)


@tool("set_hp", "Set current/max/temporary HP directly (e.g. 'Grung has 5 HP left').", SetHP)
def set_hp(ctx: ToolContext, p: SetHP) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target, alive_only=False)
    r = _rec(ctx.state, cid)
    if r is None:
        raise ToolError("No hit points tracked for that creature")
    parts = []
    if p.hp is not None and (p.hp != r["hp"] or r.get("dead")):
        parts.append(f"HP {r['hp']} → {p.hp}")
    if p.max_hp is not None and p.max_hp != r["max_hp"]:
        parts.append(f"max HP {r['max_hp']} → {p.max_hp}")
    if p.temp_hp is not None and p.temp_hp != r.get("temp_hp", 0):
        parts.append(f"temp HP {p.temp_hp}")
    if not parts:
        return []
    evs = [NewEvent("hp_set", {"target": cid, "hp": p.hp, "max_hp": p.max_hp, "temp_hp": p.temp_hp},
                    f"{creature_name(ctx.state, cid)}: {', '.join(parts)}")]
    if p.hp and r.get("dead"):
        evs.insert(0, NewEvent("revive", {"target": cid, "hp": p.hp}, ""))
    return evs


class TempHP(BaseModel):
    target: str
    amount: int = Field(ge=0)


@tool("set_temp_hp", "Give temporary hit points (they don't stack: the higher value is kept).", TempHP)
def set_temp_hp(ctx: ToolContext, p: TempHP) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    r = _rec(ctx.state, cid)
    new = max(r.get("temp_hp", 0), p.amount)
    note = "" if new == p.amount else f" (kept existing {new}: temp HP don't stack)"
    return [NewEvent("hp_set", {"target": cid, "temp_hp": new}, f"{creature_name(ctx.state, cid)} temp HP {new}{note}")]


class DeathSave(BaseModel):
    target: str
    result: Literal["success", "failure", "nat20", "nat1"]


@tool("death_save", "Record a death saving throw for a dying PC.", DeathSave)
def death_save(ctx: ToolContext, p: DeathSave) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target, alive_only=False)
    r = ctx.state["party"].get(cid)
    if not r or r["hp"] > 0 or r["dead"]:
        raise ToolError(f"{creature_name(ctx.state, cid)} isn't making death saves")
    name = creature_name(ctx.state, cid)
    if p.result == "nat20":
        return [NewEvent("heal", {"target": cid, "amount": 1}, f"{name} rolls a natural 20 on a death save: back up with 1 HP!")]
    success = p.result == "success"
    count = 2 if p.result == "nat1" else 1
    ds = dict(r["death_saves"])
    ds["success" if success else "failure"] += count
    tail = " — dead" if ds["failure"] >= 3 else " — stable" if ds["success"] >= 3 else ""
    return [NewEvent("death_save", {"target": cid, "success": success, "count": count},
                     f"{name} death save: {'success' if success else 'failure'}{' ×2' if count == 2 else ''} "
                     f"({min(3, ds['success'])}✓ {min(3, ds['failure'])}✗){tail}")]


# ---------------------------------------------------------------------------
# Conditions / concentration
# ---------------------------------------------------------------------------
class SetCondition(BaseModel):
    target: str
    condition: str = Field(description=f"One of {', '.join(CONDITIONS)}, or a custom effect name")
    active: bool = True
    rounds: Optional[int] = Field(None, ge=1, description="Duration in rounds (1 minute = 10)")
    level: Optional[int] = Field(None, ge=0, le=6, description="Exhaustion level")
    note: str = ""


@tool("set_condition", "Apply or remove a condition (prone, poisoned, …) or exhaustion level.", SetCondition)
def set_condition(ctx: ToolContext, p: SetCondition) -> list[NewEvent]:
    st = ctx.state
    cid = resolve_creature(ctx, p.target, alive_only=False)
    cond = p.condition.strip().lower()
    if cond.endswith("ed") and cond[:-1] in CONDITIONS:  # "proned" etc.
        cond = cond[:-1]
    r = _rec(st, cid)
    name = creature_name(st, cid)
    if cond == "exhaustion":
        lvl = p.level if p.level is not None else (r.get("exhaustion", 0) + (1 if p.active else -1))
        return [NewEvent("condition_set", {"target": cid, "condition": "exhaustion", "level": lvl},
                         f"{name}: exhaustion level {max(0, min(6, lvl))}")]
    if p.active and cid in st["combat"]["combatants"]:
        immune = st["combat"]["combatants"][cid].get("statblock", {}).get("condition_immunities", [])
        if cond in immune:
            raise ToolError(f"{name} is immune to being {cond}")
    has = any(c["name"] == cond for c in r.get("conditions", []))
    if p.active == has and not p.rounds:
        return []
    dur = f" for {p.rounds} rounds" if p.rounds else ""
    evs = [NewEvent("condition_set", {"target": cid, "condition": cond, "active": p.active, "rounds": p.rounds,
                                      "note": p.note}, f"{name} is {cond}{dur}" if p.active else f"{name} is no longer {cond}")]
    if p.active and r.get("concentration") and cond in ("unconscious", "paralyzed", "petrified", "stunned", "incapacitated"):
        evs[0].summary += f" (loses concentration on {r['concentration']['spell']})"
    return evs


class SetConcentration(BaseModel):
    target: str
    spell: Optional[str] = Field(None, description="Spell being concentrated on; null to end concentration")


@tool("set_concentration", "Start or end concentration on a spell.", SetConcentration)
def set_concentration(ctx: ToolContext, p: SetConcentration) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    r = _rec(ctx.state, cid)
    name = creature_name(ctx.state, cid)
    old = (r.get("concentration") or {}).get("spell")
    if p.spell:
        txt = f"{name} concentrates on {p.spell}" + (f" (ends {old})" if old and old != p.spell else "")
    else:
        if not old:
            return []
        txt = f"{name} stops concentrating on {old}"
    evs = [NewEvent("concentration_set", {"target": cid, "spell": p.spell}, txt)]
    if not p.spell:  # resolving any open concentration-check prompt
        evs += [NewEvent("prompt_dismiss", {"id": pid}, "") for pid, pr in ctx.state["prompts"].items()
                if pr["kind"] == "concentration" and pr["target"] == cid]
    return evs


# ---------------------------------------------------------------------------
# Party resources
# ---------------------------------------------------------------------------
class SpellSlot(BaseModel):
    target: str
    level: int = Field(ge=1, le=9)
    count: int = Field(1, description="Slots used (negative to restore)")


@tool("use_spell_slot", "Mark spell slots used (or restored with a negative count).", SpellSlot)
def use_spell_slot(ctx: ToolContext, p: SpellSlot) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    ch = ctx.state["characters"].get(cid)
    if not ch:
        raise ToolError("Spell slots are tracked for player characters only")
    mx = int((ch.get("spell_slots") or {}).get(str(p.level), 0))
    used = ctx.state["party"][cid]["slots_used"].get(str(p.level), 0)
    if mx == 0:
        raise ToolError(f"{ch['name']} has no level-{p.level} slots on their sheet")
    if p.count > 0 and used >= mx:
        raise ToolError(f"{ch['name']} has no level-{p.level} slots left")
    left = mx - max(0, min(mx, used + p.count))
    verb = "uses" if p.count > 0 else "regains"
    return [NewEvent("slot_use", {"target": cid, "level": p.level, "count": p.count},
                     f"{ch['name']} {verb} {abs(p.count)} level-{p.level} slot{'s' if abs(p.count) > 1 else ''} ({left}/{mx} left)")]


class UseResource(BaseModel):
    target: str
    resource: str = Field(description="Resource name from the sheet, e.g. Rage, Ki, Bardic Inspiration")
    count: int = 1


@tool("use_resource", "Spend (or regain with negative count) a class resource.", UseResource)
def use_resource(ctx: ToolContext, p: UseResource) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    ch = ctx.state["characters"].get(cid)
    if not ch:
        raise ToolError("Resources are tracked for player characters only")
    names = {k.lower(): k for k in (ch.get("resources") or {})}
    key = names.get(p.resource.lower()) or next((v for k, v in names.items() if p.resource.lower() in k), None)
    if not key:
        raise ToolError(f"{ch['name']} has no resource called {p.resource}")
    mx = ch["resources"][key]["max"]
    used = ctx.state["party"][cid]["resources_used"].get(key, 0)
    left = mx - max(0, min(mx, used + p.count))
    return [NewEvent("resource_use", {"target": cid, "resource": key, "count": p.count},
                     f"{ch['name']} {'uses' if p.count > 0 else 'regains'} {key} ({left}/{mx} left)")]


class Inspiration(BaseModel):
    target: str
    has: bool = True


@tool("set_inspiration", "Give or spend Inspiration (Heroic Inspiration in 2024).", Inspiration)
def set_inspiration(ctx: ToolContext, p: Inspiration) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    if cid not in ctx.state["party"]:
        raise ToolError("Only player characters have Inspiration")
    if ctx.state["party"][cid]["inspiration"] == p.has:
        return []
    name = creature_name(ctx.state, cid)
    return [NewEvent("inspiration_set", {"target": cid, "on": p.has}, f"{name} {'gains' if p.has else 'spends'} Inspiration")]


class Rest(BaseModel):
    kind: Literal["short", "long"]
    targets: Optional[list[str]] = Field(None, description="Characters resting; default the whole party")


@tool("rest", "Short or long rest for the party (long rest restores HP, slots and resources).", Rest)
def rest(ctx: ToolContext, p: Rest) -> list[NewEvent]:
    ids = [resolve_creature(ctx, t, alive_only=False) for t in p.targets] if p.targets else list(ctx.state["characters"])
    if ctx.state["combat"]["active"]:
        raise ToolError("You can't rest during combat (end combat first)")
    names = ", ".join(creature_name(ctx.state, i) for i in ids) or "nobody"
    extra = "" if p.kind == "long" else " (spend Hit Dice by healing)"
    return [NewEvent("rest", {"kind": p.kind, "targets": ids}, f"{p.kind.capitalize()} rest: {names}{extra}")]


# ---------------------------------------------------------------------------
# Combat
# ---------------------------------------------------------------------------
class StartCombat(BaseModel):
    monsters: list[str] = Field(default_factory=list, description="Monsters joining, e.g. ['2 goblins', 'bugbear']")
    include_party: bool = True
    group_initiative: Optional[bool] = Field(None, description="Same-type monsters share one initiative")


def _parse_count(s: str) -> tuple[int, str]:
    m = re.match(r"^\s*(\d+|one|two|three|four|five|six|seven|eight|a|an)\s+(.+)$", s.strip(), re.I)
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "a": 1, "an": 1}
    if m:
        n = m.group(1).lower()
        name = m.group(2)
        cnt = int(n) if n.isdigit() else words[n]
        if cnt > 1 and name.endswith("s") and not name.endswith("ss"):
            name = name[:-1]
        return cnt, name
    return 1, s


@tool("start_combat", "Start combat: adds the party and any monsters; then capture initiative.", StartCombat)
def start_combat(ctx: ToolContext, p: StartCombat) -> list[NewEvent]:
    st = ctx.state
    if st["combat"]["active"]:
        raise ToolError("Combat is already running")
    pcs = [cid for cid, r in st["party"].items() if not r["dead"]] if p.include_party else []
    evs = [NewEvent("combat_start", {"pcs": pcs, "group_initiative": p.group_initiative},
                    "Combat started" + (f" with {len(pcs)} PCs" if pcs else ""))]
    sim = _simulate(st, evs)
    for m in p.monsters:
        n, name = _parse_count(m)
        evs += _monster_events(sim, name, n, None, None, None)
    return evs


def _simulate(st: dict, evs: list[NewEvent]) -> dict:
    """State after these events (so later events in the same tool call see earlier ones)."""
    import copy

    from .state import apply_event
    s = copy.deepcopy(st)
    for i, e in enumerate(evs):
        apply_event(s, {"type": e.type, "payload": e.payload, "id": -1 - i, "ts": None})
    return s


class AddMonsters(BaseModel):
    monster: str = Field(description="SRD monster name (e.g. 'goblin') or a custom name")
    count: int = Field(1, ge=1, le=30)
    initiative: Optional[int] = None
    name: Optional[str] = Field(None, description="Custom display name, e.g. 'Grung'")
    hp: Optional[int] = Field(None, ge=1, description="Override HP (required for custom monsters)")
    ac: Optional[int] = None
    cr: Optional[str] = None


STATBLOCK_DEFAULTS = {"ac": 12, "hp": 10, "cr": "0", "xp": 0, "init_bonus": 0, "speed": "30 ft.", "actions": [],
                      "traits": [], "bonus_actions": [], "reactions": [], "legendary_actions": [], "resistances": [],
                      "vulnerabilities": [], "immunities": [], "condition_immunities": [], "legendary_per_round": 0,
                      "legendary_resistance": 0}


def complete_statblock(sb: dict, source: str) -> dict:
    out = {**STATBLOCK_DEFAULTS, **{k: v for k, v in sb.items() if v is not None}}
    out["key"] = out.get("key") or slug(out["name"])
    out["xp"] = out.get("xp") or cr_xp(out.get("cr") or 0)
    if out.get("abilities"):
        out["init_bonus"] = (int(out["abilities"].get("dex", 10)) - 10) // 2
    out["source"] = out.get("source") or source
    out["custom"] = source != "srd"
    return out


def lookup_statblock(st: dict, name: str) -> tuple[dict | None, str | None]:
    """The campaign bestiary (DM-made or from the book) first, then the SRD."""
    low = name.strip().lower()
    for key, sb in (st.get("bestiary") or {}).items():
        if key == slug(name) or sb.get("name", "").lower() == low:
            return sb, sb.get("origin", "custom")
    sb = srd.find_monster(name, st["campaign"]["rules_version"])
    return (sb, "srd") if sb else (None, None)


def _monster_events(st: dict, monster: str, count: int, initiative, name, hp, ac=None, cr=None) -> list[NewEvent]:
    version = st["campaign"]["rules_version"]
    sb, _src = lookup_statblock(st, monster)
    if sb is None:
        if not hp:
            raise ToolError(f'"{monster}" is not in the SRD; give its HP (and AC) to add it as a custom creature')
        sb = {"key": slug(monster), "name": monster.title(), "ac": ac or 12, "hp": hp, "cr": cr or "0", "xp": cr_xp(cr or 0),
              "init_bonus": 0, "actions": [], "traits": [], "bonus_actions": [], "reactions": [], "legendary_actions": [],
              "resistances": [], "vulnerabilities": [], "immunities": [], "condition_immunities": [],
              "legendary_per_round": 0, "legendary_resistance": 0, "custom": True, "source": "custom"}
    cs = st["combat"]["combatants"]
    base = name or sb["name"]
    existing = [c for c in cs.values() if c.get("base") == base]
    total = len(existing) + count
    evs = []
    group = slug(base) if st["combat"].get("group_initiative", True) else None
    shared_init = initiative
    if shared_init is None and group:
        shared_init = next((c["initiative"] for c in existing if c.get("initiative") is not None), None)
    if total > 1 and len(existing) == 1 and existing[0]["name"] == base:  # rename the lone one to "X 1"
        evs.append(NewEvent("combatant_update", {"target": existing[0]["id"], "fields": {"name": f"{base} 1", "number": 1}}, ""))
    for i in range(count):
        n = len(existing) + i + 1
        cid = f"{slug(base)}-{n}"
        while cid in cs:
            n += 1
            cid = f"{slug(base)}-{n}"
        mhp = hp or sb["hp"]
        evs.append(NewEvent("combatant_add", {
            "id": cid, "kind": "monster", "name": f"{base} {n}" if total > 1 else base, "base": base, "number": n,
            "srd_key": sb.get("key"), "hp": mhp, "max_hp": mhp, "ac": ac or sb["ac"], "initiative": shared_init,
            "init_bonus": sb.get("init_bonus", 0), "group": group, "statblock": sb, "legendary_used": 0, "lr_used": 0,
            "recharge": {a["name"]: True for a in sb.get("actions", []) + sb.get("bonus_actions", []) if a.get("recharge")},
        }, ""))
    evs[-1].summary = f"Added {count} × {base}" + (f" (initiative {shared_init})" if shared_init is not None else "") + \
        (" — custom stat block" if sb.get("custom") else "")
    return evs


@tool("add_monsters", "Add monsters to the fight from the SRD (or a custom creature with HP/AC).", AddMonsters)
def add_monsters(ctx: ToolContext, p: AddMonsters) -> list[NewEvent]:
    return _monster_events(ctx.state, p.monster, p.count, p.initiative, p.name, p.hp, p.ac, p.cr)


class Target(BaseModel):
    target: str


@tool("remove_combatant", "Remove a creature from the initiative order (fled, banished…).", Target)
def remove_combatant(ctx: ToolContext, p: Target) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target, alive_only=False)
    if cid not in ctx.state["combat"]["combatants"]:
        raise ToolError("Not in the fight")
    return [NewEvent("combatant_remove", {"id": cid}, f"{creature_name(ctx.state, cid)} leaves the fight")]


class SetInitiative(BaseModel):
    target: str
    value: int


@tool("set_initiative", "Record an initiative roll (total).", SetInitiative)
def set_initiative(ctx: ToolContext, p: SetInitiative) -> list[NewEvent]:
    st = ctx.state
    try:
        cid = resolve_creature(ctx, p.target)
    except Ambiguous as e:  # "the goblins got 14" with group initiative: one roll for the whole group
        cs = st["combat"]["combatants"].values()
        groups = {c.get("group") for c in cs if c["name"] in e.options}
        if len(groups) == 1 and None not in groups and st["combat"].get("group_initiative", True):
            cid = next(c["id"] for c in cs if c["name"] in e.options)
        else:
            raise
    evs: list[NewEvent] = []
    if cid not in st["combat"]["combatants"]:
        if cid in st["characters"] and st["combat"]["active"]:
            evs.append(NewEvent("combatant_add", {"id": cid, "kind": "pc", "name": st["characters"][cid]["name"],
                                                  "initiative": None, "init_bonus": st["characters"][cid].get("init_bonus", 0)}, ""))
        else:
            raise ToolError(f"{creature_name(st, cid)} isn't in a fight (start combat first)")
    c = st["combat"]["combatants"].get(cid, {})
    group = bool(c.get("group")) and st["combat"].get("group_initiative", True)
    who = c.get("base", creature_name(st, cid)) + " (all)" if group and \
        sum(1 for x in st["combat"]["combatants"].values() if x.get("group") == c.get("group")) > 1 else creature_name(st, cid)
    evs.append(NewEvent("initiative_set", {"target": cid, "value": p.value, "group": group}, f"{who}: initiative {p.value}"))
    return evs


class Empty(BaseModel):
    pass


@tool("next_turn", "Advance to the next creature's turn (handles round changes and start-of-turn effects).", Empty)
def next_turn(ctx: ToolContext, p: Empty) -> list[NewEvent]:
    st = ctx.state
    if not st["combat"]["active"]:
        raise ToolError("No combat running")
    missing = [c["name"] for c in st["combat"]["combatants"].values() if c.get("initiative") is None]
    sim = _simulate(st, [NewEvent("turn_advance", {})])
    cur = sim["combat"]["current"]
    if cur is None:
        raise ToolError("Nobody has initiative yet")
    txt = f"Round {sim['combat']['round']}: {creature_name(st, cur)}'s turn"
    if missing and st["combat"]["current"] is None:
        txt += f" (no initiative yet: {', '.join(missing)})"
    return [NewEvent("turn_advance", {}, txt)]


@tool("set_turn", "Jump straight to a specific creature's turn (the DM called someone out of order).", Target)
def set_turn(ctx: ToolContext, p: Target) -> list[NewEvent]:
    st = ctx.state
    if not st["combat"]["active"]:
        raise ToolError("No combat running")
    cid = resolve_creature(ctx, p.target)
    if cid not in st["combat"]["combatants"]:
        raise ToolError(f"{creature_name(st, cid)} isn't in the fight")
    if st["combat"]["current"] == cid:
        return []
    return [NewEvent("turn_set", {"target": cid}, f"{creature_name(st, cid)}'s turn")]


@tool("previous_turn", "Go back to the previous turn.", Empty)
def previous_turn(ctx: ToolContext, p: Empty) -> list[NewEvent]:
    if not ctx.state["combat"]["active"] or ctx.state["combat"]["current"] is None:
        raise ToolError("No turn to go back to")
    return [NewEvent("turn_advance", {"back": True}, "Back one turn")]


@tool("end_combat", "End combat and clear the initiative order.", Empty)
def end_combat(ctx: ToolContext, p: Empty) -> list[NewEvent]:
    st = ctx.state
    if not st["combat"]["active"]:
        raise ToolError("No combat running")
    defeated = [c for c in st["combat"]["combatants"].values() if c.get("kind") == "monster" and c.get("defeated")]
    xp = sum(c.get("statblock", {}).get("xp", 0) for c in defeated)
    n = max(1, len(st["characters"]))
    tail = f": {len(defeated)} defeated, {xp} XP ({xp // n} each)" if defeated else ""
    return [NewEvent("combat_end", {"xp": xp, "defeated": [c["name"] for c in defeated]}, f"Combat ended after round {st['combat']['round']}{tail}")]


class Legendary(BaseModel):
    target: str
    cost: int = Field(1, ge=1, le=3)


@tool("use_legendary_action", "Spend legendary actions for a legendary monster.", Legendary)
def use_legendary_action(ctx: ToolContext, p: Legendary) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    c = ctx.state["combat"]["combatants"].get(cid)
    mx = (c or {}).get("statblock", {}).get("legendary_per_round", 0)
    if not mx:
        raise ToolError(f"{creature_name(ctx.state, cid)} has no legendary actions")
    left = mx - min(mx, c.get("legendary_used", 0) + p.cost)
    if c.get("legendary_used", 0) + p.cost > mx:
        raise ToolError(f"{c['name']} only has {mx - c.get('legendary_used', 0)} legendary actions left this round")
    return [NewEvent("legendary_use", {"target": cid, "cost": p.cost}, f"{c['name']} uses {p.cost} legendary action{'s' * (p.cost > 1)} ({left}/{mx} left)")]


@tool("use_legendary_resistance", "Spend a use of Legendary Resistance (turn a failed save into a success).", Target)
def use_legendary_resistance(ctx: ToolContext, p: Target) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    c = ctx.state["combat"]["combatants"].get(cid) or {}
    mx = c.get("statblock", {}).get("legendary_resistance", 0)
    if not mx or c.get("lr_used", 0) >= mx:
        raise ToolError(f"{creature_name(ctx.state, cid)} has no Legendary Resistance left")
    return [NewEvent("legendary_resistance_use", {"target": cid}, f"{c['name']} uses Legendary Resistance ({mx - c.get('lr_used', 0) - 1}/{mx} left)")]


class Recharge(BaseModel):
    target: str
    action: str
    available: bool = Field(description="false when used, true when the recharge roll succeeds")


@tool("set_recharge", "Mark a recharge ability (e.g. Fire Breath) used or recharged.", Recharge)
def set_recharge(ctx: ToolContext, p: Recharge) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    c = ctx.state["combat"]["combatants"].get(cid) or {}
    names = {k.lower(): k for k in c.get("recharge", {})}
    key = names.get(p.action.lower()) or next((v for k, v in names.items() if p.action.lower() in k), None)
    if not key:
        raise ToolError(f"{creature_name(ctx.state, cid)} has no recharge ability called {p.action}")
    evs = [NewEvent("recharge_set", {"target": cid, "action": key, "available": p.available},
                    f"{c['name']}: {key} {'recharged' if p.available else 'used'}")]
    if p.available:
        evs += [NewEvent("prompt_dismiss", {"id": pid}, "") for pid, pr in ctx.state["prompts"].items()
                if pr["kind"] == "recharge" and pr["target"] == cid]
    return evs


class Reaction(BaseModel):
    target: str
    used: bool = True


@tool("use_reaction", "Mark a creature's reaction as used (or available).", Reaction)
def use_reaction(ctx: ToolContext, p: Reaction) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target)
    if cid not in ctx.state["combat"]["combatants"]:
        raise ToolError("Not in the fight")
    return [NewEvent("reaction_set", {"target": cid, "used": p.used},
                     f"{creature_name(ctx.state, cid)} {'uses their reaction' if p.used else 'has their reaction back'}")]


class EditCombatant(BaseModel):
    target: str
    name: Optional[str] = None
    ac: Optional[int] = None
    max_hp: Optional[int] = Field(None, ge=1)
    notes: Optional[str] = None
    lair: Optional[bool] = Field(None, description="Has lair actions (reminder on initiative 20)")
    statblock: Optional[dict] = Field(None, description="Stat block fields to override, e.g. resistances")


@tool("edit_monster", "Edit a monster in the fight: name, AC, max HP, notes, stat block fields.", EditCombatant)
def edit_monster(ctx: ToolContext, p: EditCombatant) -> list[NewEvent]:
    cid = resolve_creature(ctx, p.target, alive_only=False)
    if cid not in ctx.state["combat"]["combatants"] or cid in ctx.state["characters"]:
        raise ToolError("edit_monster works on monsters in the fight")
    fields = p.model_dump(exclude_none=True, exclude={"target"})
    if not fields:
        return []
    return [NewEvent("combatant_update", {"target": cid, "fields": fields},
                     f"{creature_name(ctx.state, cid)}: " + ", ".join(f"{k} → {v}" for k, v in fields.items() if k != "statblock")
                     + (" (stat block edited)" if "statblock" in fields else ""))]


class Location(BaseModel):
    location: str


@tool("move_party", "Set where the party is now.", Location)
def move_party(ctx: ToolContext, p: Location) -> list[NewEvent]:
    if p.location.strip().lower() == (ctx.state.get("location") or "").lower():
        return []
    return [NewEvent("location_set", {"location": p.location.strip()}, f"Party is now at {p.location.strip()}")]


class PromptRef(BaseModel):
    id: str


@tool("dismiss_prompt", "Dismiss a reminder card (concentration check, recharge roll…).", PromptRef)
def dismiss_prompt(ctx: ToolContext, p: PromptRef) -> list[NewEvent]:
    pr = ctx.state["prompts"].get(p.id)
    if not pr:
        return []
    return [NewEvent("prompt_dismiss", {"id": p.id}, "")]


def combat_snapshot(st: dict) -> dict:
    """Compact view used by the listener prompt and the Live strip."""
    cb = st["combat"]
    out = []
    for cid in turn_order(st):
        c = cb["combatants"][cid]
        r = _rec(st, cid) or {}
        out.append({"id": cid, "name": c["name"], "kind": c.get("kind"), "init": c.get("initiative"),
                    "hp": r.get("hp"), "max_hp": r.get("max_hp"), "conditions": [x["name"] for x in r.get("conditions", [])],
                    "concentration": (r.get("concentration") or {}).get("spell"),
                    "down": bool(c.get("defeated") or r.get("dead") or (c.get("kind") == "pc" and r.get("hp") == 0))})
    return {"active": cb["active"], "round": cb["round"], "current": cb["current"], "order": out}


# ---------------------------------------------------------------------------
# Adventure (Phase 3)
# ---------------------------------------------------------------------------
def _scene_title(t: str) -> str:
    return re.sub(r"^(?:(?:area|room)\s+)?[A-Z]?\d{1,3}[a-z]?[.:)]\s*", "", t, flags=re.I).strip()


def find_scene(ctx: ToolContext, ref: str) -> tuple[int, str]:
    scenes = ctx.scenes()
    if not scenes:
        raise ToolError("No adventure loaded (upload one in the Adventure tab)")
    r = str(ref).strip()
    if r.isdigit() and any(i == int(r) for i, _ in scenes):
        return next((i, t) for i, t in scenes if i == int(r))
    low = re.sub(r"^(?:the)\s+", "", r.lower())
    m = re.match(r"^(?:area|room)\s+([a-z]?\d{1,3}[a-z]?)$", low)
    for i, t in scenes:
        tl = t.lower()
        if m and re.match(rf"^(?:(?:area|room)\s+)?{re.escape(m.group(1))}[.:)]", tl):
            return i, t
        if low in (tl, _scene_title(t).lower()):
            return i, t
    hits = [(i, t) for i, t in scenes if low and low in _scene_title(t).lower()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise Ambiguous(r, [t for _, t in hits])
    raise ToolError(f'No place called "{r}" in the adventure')


class SetScene(BaseModel):
    scene: str = Field(description="Adventure location: node id, 'area 3', or its name ('the crypt')")


@tool("set_scene", "Mark where the party is in the adventure (drives 'what's likely next').", SetScene)
def set_scene(ctx: ToolContext, p: SetScene) -> list[NewEvent]:
    nid, title = find_scene(ctx, p.scene)
    if ctx.state.get("adventure", {}).get("scene") == nid:
        return []
    # the party moved: any open "heading to…?" question is settled
    stale = [NewEvent("suggestion_resolve", {"id": sid, "outcome": "moved"}, "")
             for sid, sg in ctx.state.get("suggestions", {}).items() if sg.get("tool") == "set_scene"]
    return [NewEvent("scene_set", {"node_id": nid, "title": title}, f"The party is at {title}")] + stale


class EncounterMonster(BaseModel):
    name: str
    count: int = Field(1, ge=0, le=40)


class EncounterEdit(BaseModel):
    monsters: Optional[list[EncounterMonster]] = None
    tactics: Optional[str] = None
    terrain: Optional[str] = None


class EditNode(BaseModel):
    node_id: int
    encounter: Optional[EncounterEdit] = Field(None, description="Monsters (with counts), tactics and terrain for this place")
    title: Optional[str] = None
    body: Optional[str] = None
    kind: Optional[Literal["chapter", "section", "room", "read_aloud", "statblock", "npc", "item", "secret", "hook",
                           "treasure", "map", "text"]] = None
    hidden: Optional[bool] = Field(None, description="Hide a wrongly detected entry")


@tool("edit_adventure_node", "Correct a parsed adventure entry (title, text, kind) or hide it.", EditNode)
def edit_adventure_node(ctx: ToolContext, p: EditNode) -> list[NewEvent]:
    fields = p.model_dump(exclude_none=True, exclude={"node_id"})
    if not fields:
        return []
    if "encounter" in fields:
        node = ctx.adventure_node(p.node_id) or {}
        enc = {**(node.get("data") or {}).get("encounter_edit", {}), **fields["encounter"]}
        if "monsters" in enc:
            enc["monsters"] = [m for m in enc["monsters"] if m["count"] > 0]
        fields["encounter"] = enc
    what = "hidden" if fields.get("hidden") else ", ".join(fields)
    return [NewEvent("adventure_edit", {"node_id": p.node_id, "fields": fields}, f"Adventure entry #{p.node_id}: {what}")]


# ---------------------------------------------------------------------------
# Phase 4: stat blocks and encounters
# ---------------------------------------------------------------------------
class SaveStatblock(BaseModel):
    name: str
    ac: int = Field(12, ge=1, le=30)
    hp: int = Field(10, ge=1)
    cr: str = "0"
    speed: str = "30 ft."
    hit_dice: str = ""
    abilities: Optional[dict[str, int]] = None
    actions: list[dict] = Field(default_factory=list, description='[{"name": "Bite", "desc": "+4 to hit, 1d6+2 piercing"}]')
    traits: list[dict] = Field(default_factory=list)
    resistances: list[str] = []
    immunities: list[str] = []
    vulnerabilities: list[str] = []
    condition_immunities: list[str] = []
    legendary_per_round: int = 0
    legendary_resistance: int = 0
    notes: str = ""


@tool("save_statblock", "Create or edit a custom stat block in the campaign bestiary (used before the SRD).", SaveStatblock)
def save_statblock(ctx: ToolContext, p: SaveStatblock) -> list[NewEvent]:
    data = p.model_dump()
    data["resistances"] = [x.lower() for x in p.resistances]
    data["immunities"] = [x.lower() for x in p.immunities]
    data["vulnerabilities"] = [x.lower() for x in p.vulnerabilities]
    data["condition_immunities"] = [x.lower() for x in p.condition_immunities]
    existing, origin = lookup_statblock(ctx.state, p.name)
    sb = complete_statblock({**data, "origin": "custom"}, "custom")
    verb = "Updated" if existing and origin != "srd" else "Created"
    return [NewEvent("statblock_upsert", {"key": sb["key"], "statblock": sb}, f"{verb} stat block: {p.name} (AC {p.ac}, HP {p.hp}, CR {p.cr})")]


class StartEncounter(BaseModel):
    node_id: int = Field(description="Adventure place with an encounter")
    include_party: bool = True


@tool("start_encounter", "Start the fight written for a place in the adventure (its monsters, tactics and scene).", StartEncounter)
def start_encounter(ctx: ToolContext, p: StartEncounter) -> list[NewEvent]:
    st = ctx.state
    node = ctx.adventure_node(p.node_id)
    if not node:
        raise ToolError("No such place in the adventure")
    monsters = [m for m in (node["data"].get("monsters") or []) if m.get("count", 1) > 0]
    if not monsters:
        raise ToolError(f"No monsters are listed for {node['title']}")
    missing = [m["name"] for m in monsters if lookup_statblock(st, m["name"])[0] is None]
    if missing:
        raise ToolError(f"Create stat blocks first for: {', '.join(missing)}")
    evs: list[NewEvent] = []
    if not st["combat"]["active"]:
        pcs = [cid for cid, r in st["party"].items() if not r["dead"]] if p.include_party else []
        evs.append(NewEvent("combat_start", {"pcs": pcs}, ""))
    sim = _simulate(st, evs)
    for m in monsters:
        new = _monster_events(sim, m["name"], m.get("count", 1), None, None, None)
        evs += new
        sim = _simulate(st, evs)
    if node["kind"] in ("room", "section") and st.get("adventure", {}).get("scene") != node["id"]:
        evs.append(NewEvent("scene_set", {"node_id": node["id"], "title": node["title"]}, ""))
    notes = [x for x in (node["data"].get("tactics"), node["data"].get("terrain")) if x]
    if notes:
        evs.append(NewEvent("prompt_add", {"kind": "tactics", "target": None, "text": f"{node['title']}: " + " · ".join(notes),
                                           "data": {"node_id": node["id"]}}, ""))
    evs[0].summary = f"Encounter started: {node['title']} (" + ", ".join(f"{m.get('count', 1)} × {m['name']}" for m in monsters) + ")"
    return evs


# ---------------------------------------------------------------------------
# Phase 5: maps
# ---------------------------------------------------------------------------
PIN_KINDS = Literal["room", "trap", "secret", "monster", "treasure", "npc", "door", "note"]


class PinUpsert(BaseModel):
    map_id: str
    pin_id: Optional[str] = Field(None, description="Existing pin to edit; omit to create")
    x: Optional[float] = Field(None, ge=0, le=100, description="Percent of map width")
    y: Optional[float] = Field(None, ge=0, le=100, description="Percent of map height")
    label: Optional[str] = None
    kind: Optional[PIN_KINDS] = None
    color: Optional[str] = None
    node_id: Optional[int] = Field(None, description="Linked adventure entry")
    revealed: Optional[bool] = Field(None, description="The players know about it")
    note: Optional[str] = None


@tool("pin_map", "Add or edit a pin on a map (position in percent, label, kind, colour, linked adventure entry).", PinUpsert)
def pin_map(ctx: ToolContext, p: PinUpsert) -> list[NewEvent]:
    fields = p.model_dump(exclude_none=True, exclude={"map_id", "pin_id"})
    existing = (ctx.state.get("maps", {}).get(p.map_id, {}).get("pins") or {}).get(p.pin_id or "")
    if p.pin_id and not existing:
        raise ToolError("No such pin")
    if not existing and (p.x is None or p.y is None):
        raise ToolError("A new pin needs a position")
    pin = {"id": p.pin_id or short_id(), **({"kind": "note", "label": "", "revealed": False} if not existing else {}), **fields}
    label = pin.get("label") or (existing or {}).get("label") or pin.get("kind", "pin")
    what = "Moved" if existing and set(fields) <= {"x", "y"} else "Updated" if existing else "Added"
    return [NewEvent("map_pin_upsert", {"map_id": p.map_id, "pin": pin}, f"{what} map pin “{label}”")]


class PinRemove(BaseModel):
    map_id: str
    pin_id: str


@tool("remove_pin", "Remove a pin from a map.", PinRemove)
def remove_pin(ctx: ToolContext, p: PinRemove) -> list[NewEvent]:
    pin = (ctx.state.get("maps", {}).get(p.map_id, {}).get("pins") or {}).get(p.pin_id)
    if not pin:
        return []
    return [NewEvent("map_pin_remove", {"map_id": p.map_id, "pin_id": p.pin_id}, f"Removed map pin “{pin.get('label') or pin['kind']}”")]


class MapUpdate(BaseModel):
    map_id: str
    grid_on: Optional[bool] = None
    grid_size: Optional[float] = Field(None, gt=0, description="Grid square size in percent of map width")
    grid_dx: Optional[float] = None
    grid_dy: Optional[float] = None
    grid_feet: Optional[int] = None
    party_x: Optional[float] = Field(None, ge=0, le=100)
    party_y: Optional[float] = Field(None, ge=0, le=100)
    clear_party: bool = False
    title: Optional[str] = None


@tool("update_map", "Map settings: grid overlay, party marker position, title.", MapUpdate)
def update_map(ctx: ToolContext, p: MapUpdate) -> list[NewEvent]:
    fields: dict = {}
    grid = {k.removeprefix("grid_"): v for k, v in p.model_dump(exclude_none=True).items() if k.startswith("grid_")}
    if grid:
        fields["grid"] = grid
    if p.party_x is not None and p.party_y is not None:
        fields["party"] = {"x": p.party_x, "y": p.party_y}
    if p.clear_party:
        fields["party"] = None
    if p.title:
        fields["title"] = p.title
    if not fields:
        return []
    what = "party marker moved" if "party" in fields else "grid" if "grid" in fields else ", ".join(fields)
    return [NewEvent("map_update", {"map_id": p.map_id, "fields": fields}, f"Map: {what}")]


class PlayerScreen(BaseModel):
    map_id: Optional[str] = Field(None, description="Map to show on the player screen")
    follow: Optional[bool] = Field(None, description="Switch to the map of wherever the party is")
    blank: Optional[bool] = Field(None, description="Hide everything (e.g. while the DM prepares a reveal)")


@tool("player_screen", "Choose what the player screen (TV / second monitor) shows.", PlayerScreen)
def player_screen(ctx: ToolContext, p: PlayerScreen) -> list[NewEvent]:
    fields = p.model_dump(exclude_none=True)
    if "map_id" in fields:
        fields["map"] = fields.pop("map_id")
        fields.setdefault("follow", False)          # picking a map by hand stops the auto-follow
    if not fields:
        return []
    cur = ctx.state.get("player_screen", {})
    if all(cur.get(k) == v for k, v in fields.items()):
        return []
    what = ("Player screen hidden" if fields.get("blank") else "Player screen showing again" if fields.get("blank") is False
            else "Player screen follows the party" if fields.get("follow") else "Player screen shows a chosen map")
    return [NewEvent("player_screen_set", fields, what)]

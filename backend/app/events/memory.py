"""Phase 6: campaign memory — world wiki (NPCs, places, factions), knowledge, quests, loose threads, loot/XP ledger.
Reducers and tools in one module; everything is an undoable event like the rest of the game state."""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .log import NewEvent
from .play_state import init_play_state
from .state import reducer
from .tools import ToolContext, ToolError, short_id, tool

WORLD_KINDS = Literal["npc", "place", "faction", "item", "other"]


def _mem(s: dict) -> dict:
    init_play_state(s)
    for k in ("world", "quests", "threads"):
        s.setdefault(k, {})
    s.setdefault("ledger", [])
    return s


# ---------------------------------------------------------------------------
# Reducers
# ---------------------------------------------------------------------------
@reducer("world_upsert")
def _world_upsert(s, p):
    w = _mem(s)["world"]
    e = p["entry"]
    w[e["id"]] = {**w.get(e["id"], {"knows": [], "met": None, "mentions": 0}), **e}


@reducer("world_remove")
def _world_remove(s, p):
    _mem(s)["world"].pop(p["id"], None)


@reducer("world_meet")
def _world_meet(s, p):
    e = _mem(s)["world"].get(p["id"])
    if e is not None:
        e["mentions"] = e.get("mentions", 0) + 1
        e["last_seen"] = {"session": p.get("session"), "line_id": p.get("line_id"), "ts": p.get("_ts")}
        if not e.get("met"):
            e["met"] = {"session": p.get("session"), "line_id": p.get("line_id"), "ts": p.get("_ts")}


@reducer("knowledge_add")
def _knowledge_add(s, p):
    e = _mem(s)["world"].get(p["id"])
    if e is not None:
        e.setdefault("knows", []).append({"fact": p["fact"], "who": p.get("who", []), "ts": p.get("_ts")})


@reducer("quest_upsert")
def _quest_upsert(s, p):
    q = _mem(s)["quests"]
    q[p["id"]] = {**q.get(p["id"], {"status": "open", "notes": "", "ts": p.get("_ts")}), **{k: v for k, v in p.items() if not k.startswith("_")}}


@reducer("thread_upsert")
def _thread_upsert(s, p):
    t = _mem(s)["threads"]
    t[p["id"]] = {**t.get(p["id"], {"status": "open", "ts": p.get("_ts")}), **{k: v for k, v in p.items() if not k.startswith("_")}}


@reducer("ledger_add")
def _ledger_add(s, p):
    _mem(s)["ledger"].append({k: v for k, v in p.items() if not k.startswith("_")} | {"ts": p.get("_ts"), "eid": p.get("_id")})


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def find_world(ctx: ToolContext, ref: str, kind: str | None = None) -> str | None:
    w = ctx.state.get("world", {})
    if ref in w:
        return ref
    low = ref.strip().lower()
    for i, e in w.items():
        names = [e["name"].lower()] + [a.lower() for a in e.get("aliases", [])]
        if (kind is None or e["kind"] == kind) and (low in names or (len(low) >= 4 and any(n.split()[0] == low for n in names))):
            return i
    return None


class WorldUpsert(BaseModel):
    name: str
    kind: WORLD_KINDS = "npc"
    description: Optional[str] = None
    notes: Optional[str] = Field(None, description="Voice, mannerisms, how to play them")
    secret: Optional[str] = Field(None, description="DM-only")
    status: Optional[str] = Field(None, description="e.g. alive, dead, missing, ally, hostile")
    aliases: Optional[list[str]] = None
    node_id: Optional[int] = Field(None, description="Linked adventure entry")
    location: Optional[str] = None


@tool("remember", "Add or update a wiki entry: an NPC, place, faction or item the party has met or heard of.", WorldUpsert)
def remember(ctx: ToolContext, p: WorldUpsert) -> list[NewEvent]:
    eid = find_world(ctx, p.name, p.kind) or short_id()
    exists = eid in ctx.state.get("world", {})
    entry = {"id": eid, **p.model_dump(exclude_none=True)}
    evs = [NewEvent("world_upsert", {"entry": entry}, f"{'Updated' if exists else 'New'} {p.kind}: {p.name}")]
    if not exists and p.name.lower() not in ctx.state["vocab"]:
        cat = {"npc": "npc", "place": "place", "faction": "faction", "item": "item"}.get(p.kind, "other")
        evs.append(NewEvent("vocab_add", {"term": p.name, "category": cat, "source": "wiki"}, ""))
    return evs


class Forget(BaseModel):
    name: str


@tool("forget_entry", "Remove a wiki entry.", Forget)
def forget_entry(ctx: ToolContext, p: Forget) -> list[NewEvent]:
    eid = find_world(ctx, p.name)
    if not eid:
        raise ToolError(f"No wiki entry called {p.name}")
    return [NewEvent("world_remove", {"id": eid}, f"Removed {ctx.state['world'][eid]['name']} from the wiki")]


class Meet(BaseModel):
    name: str
    line_id: Optional[int] = None


@tool("met_npc", "Record that the party met or heard about an NPC/place (first meeting is remembered).", Meet)
def met_npc(ctx: ToolContext, p: Meet) -> list[NewEvent]:
    eid = find_world(ctx, p.name)
    evs = []
    if not eid:
        eid = short_id()
        evs.append(NewEvent("world_upsert", {"entry": {"id": eid, "name": p.name, "kind": "npc"}}, ""))
    e = ctx.state.get("world", {}).get(eid, {"name": p.name, "met": None})
    evs.append(NewEvent("world_meet", {"id": eid, "line_id": p.line_id, "session": ctx.session_number},
                        f"Met {e['name']}" if not e.get("met") else ""))
    return evs


class Know(BaseModel):
    about: str = Field(description="Wiki entry the fact is about")
    fact: str
    who: list[str] = Field(default_factory=list, description="Who knows it: character or NPC names; empty = the whole party")


@tool("note_knowledge", "Record who knows what (a secret learned, a rumour heard).", Know)
def note_knowledge(ctx: ToolContext, p: Know) -> list[NewEvent]:
    eid = find_world(ctx, p.about)
    if not eid:
        raise ToolError(f"No wiki entry called {p.about}")
    who = ", ".join(p.who) or "the party"
    return [NewEvent("knowledge_add", {"id": eid, "fact": p.fact, "who": p.who}, f"{who} now know: {p.fact[:60]}")]


class QuestUpsert(BaseModel):
    title: str
    status: Optional[Literal["open", "done", "failed", "abandoned"]] = None
    giver: Optional[str] = None
    reward: Optional[str] = None
    notes: Optional[str] = None


@tool("quest", "Add a quest or update its status (open, done, failed, abandoned).", QuestUpsert)
def quest(ctx: ToolContext, p: QuestUpsert) -> list[NewEvent]:
    qs = ctx.state.get("quests", {})
    qid = next((i for i, q in qs.items() if q["title"].lower() == p.title.lower()), None) or short_id()
    data = {"id": qid, **p.model_dump(exclude_none=True)}
    verb = "New quest" if qid not in qs else f"Quest {p.status}" if p.status else "Quest updated"
    return [NewEvent("quest_upsert", data, f"{verb}: {p.title}")]


class Thread(BaseModel):
    text: str = Field(description="An unresolved hook, promise, mystery or foreshadowed event")
    resolve: bool = False


@tool("loose_thread", "Add a loose thread (promise, mystery, foreshadowing) or mark one resolved.", Thread)
def loose_thread(ctx: ToolContext, p: Thread) -> list[NewEvent]:
    ts = ctx.state.get("threads", {})
    low = p.text.lower()
    tid = next((i for i, t in ts.items() if t["text"].lower() == low or (p.resolve and low in t["text"].lower())), None)
    if p.resolve:
        if not tid:
            raise ToolError("No matching loose thread")
        return [NewEvent("thread_upsert", {"id": tid, "status": "resolved"}, f"Resolved: {ts[tid]['text'][:60]}")]
    return [NewEvent("thread_upsert", {"id": tid or short_id(), "text": p.text}, f"Loose thread: {p.text[:60]}")]


class Loot(BaseModel):
    item: Optional[str] = Field(None, description="Item found or bought")
    quantity: int = 1
    gp: Optional[float] = Field(None, description="Gold-piece value of coins gained (negative when spent)")
    xp: Optional[int] = Field(None, description="XP awarded to the whole party")
    to: Optional[str] = Field(None, description="Character who took it; empty = the party")
    note: str = ""


@tool("add_loot", "Log treasure, coins (in gp), or XP in the party ledger.", Loot)
def add_loot(ctx: ToolContext, p: Loot) -> list[NewEvent]:
    if not (p.item or p.gp or p.xp):
        raise ToolError("Nothing to log")
    who = p.to or "the party"
    parts = [f"{p.quantity} × {p.item}" if p.item and p.quantity != 1 else p.item] if p.item else []
    if p.gp:
        parts.append(f"{p.gp:g} gp")
    if p.xp:
        parts.append(f"{p.xp} XP")
    return [NewEvent("ledger_add", {"item": p.item, "quantity": p.quantity, "gp": p.gp, "xp": p.xp, "to": p.to, "note": p.note},
                     f"{who.capitalize() if who == 'the party' else who}: {', '.join(parts)}")]


def coins_to_gp(amount: float, unit: str) -> float:
    return amount * {"pp": 10, "platinum": 10, "gp": 1, "gold": 1, "ep": 0.5, "electrum": 0.5, "sp": 0.1, "silver": 0.1,
                     "cp": 0.01, "copper": 0.01}.get(unit.lower().rstrip("s"), 1)


MONEY_RE = re.compile(r"(\d[\d,]*)\s*(pp|gp|ep|sp|cp|platinum|gold|electrum|silver|copper)(?:\s+pieces?)?\b", re.I)

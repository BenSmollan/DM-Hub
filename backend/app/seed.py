"""Demo campaign so the app is usable on first launch."""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from .db import session_scope
from .events.log import EventLog, NewEvent
from .models import Campaign

if TYPE_CHECKING:
    from .core import Copilot

DEMO_NAME = "The Sunken Chapel (demo)"
DEMO_PEOPLE = [
    {"id": "dm", "name": "You (DM)", "role": "dm", "character_name": "", "color": "#f2c14e", "aliases": ["DM"]},
    {"id": "marcus", "name": "Marcus", "role": "player", "character_name": "Thorin Ironfist", "color": "#e4572e", "aliases": []},
    {"id": "priya", "name": "Priya", "role": "player", "character_name": "Lia Fenwick", "color": "#4cb944", "aliases": []},
    {"id": "sam", "name": "Sam", "role": "player", "character_name": "Brother Aldric", "color": "#3fa7d6", "aliases": []},
]
DEMO_VOCAB = [("Vespera Thorne", "npc"), ("Old Mag", "npc"), ("Saltmere", "place"), ("Drowned Chapel", "place"),
              ("Sahuagin", "monster"), ("Kuo-toa", "monster"), ("Sacred Flame", "spell"), ("Guidance", "spell"),
              ("Tidecallers", "faction")]


def ensure_campaign(cp: "Copilot") -> int:
    """Return the active campaign id, creating the demo campaign on an empty database."""
    created = False
    with session_scope() as s:
        active = cp.settings().get("_active_campaign")
        if active and s.get(Campaign, active):
            return active
        first = s.scalars(select(Campaign).order_by(Campaign.id)).first()
        if first is None:
            first = Campaign(name=DEMO_NAME, rules_version="2014")
            s.add(first)
            s.flush()
            created = True
        cid = first.id
    if created:
        seed_events(cid)
    cp._store_setting("_active_campaign", cid)
    return cid


DEMO_CHARACTERS = [
    {"id": "thorin", "name": "Thorin Ironfist", "player": "marcus", "race": "Mountain Dwarf",
     "classes": [{"name": "Fighter", "level": 3, "subclass": "Battle Master"}], "max_hp": 31, "ac": 18,
     "speed": "25 ft.", "abilities": {"str": 17, "dex": 10, "con": 16, "int": 8, "wis": 12, "cha": 10},
     "saves": {"str": 5, "con": 5}, "skills": {"athletics": 5, "perception": 3}, "init_bonus": 0,
     "passive_perception": 13, "resources": {"Second Wind": {"max": 1, "recharge": "short"},
                                             "Action Surge": {"max": 1, "recharge": "short"},
                                             "Superiority Dice": {"max": 4, "recharge": "short"}},
     "resistances": ["poison"], "features": ["Dwarven Resilience", "Great Weapon Fighting"], "source": "demo"},
    {"id": "lia", "name": "Lia Fenwick", "player": "priya", "race": "Lightfoot Halfling",
     "classes": [{"name": "Rogue", "level": 3, "subclass": "Thief"}], "max_hp": 21, "ac": 15, "speed": "25 ft.",
     "abilities": {"str": 8, "dex": 17, "con": 12, "int": 12, "wis": 13, "cha": 14}, "saves": {"dex": 5, "int": 3},
     "skills": {"stealth": 7, "perception": 5, "acrobatics": 5, "sleight of hand": 7}, "init_bonus": 3,
     "passive_perception": 15, "features": ["Sneak Attack 2d6", "Cunning Action", "Lucky"], "source": "demo"},
    {"id": "aldric", "name": "Brother Aldric", "player": "sam", "race": "Human",
     "classes": [{"name": "Cleric", "level": 3, "subclass": "Life Domain"}], "max_hp": 24, "ac": 18,
     "abilities": {"str": 14, "dex": 10, "con": 13, "int": 10, "wis": 16, "cha": 12}, "saves": {"wis": 5, "cha": 3},
     "skills": {"medicine": 5, "religion": 2, "perception": 3}, "init_bonus": 0, "passive_perception": 13,
     "spell_slots": {"1": 4, "2": 2}, "spell_save_dc": 13,
     "spells": ["Sacred Flame", "Guidance", "Bless", "Cure Wounds", "Healing Word", "Spiritual Weapon", "Lesser Restoration"],
     "resources": {"Channel Divinity": {"max": 1, "recharge": "short"}}, "source": "demo"},
]


def seed_events(campaign_id: int) -> None:
    evlog = EventLog(campaign_id)
    evs = [NewEvent("campaign_update", {"name": DEMO_NAME, "rules_version": "2014"})]
    for p in DEMO_PEOPLE:
        evs.append(NewEvent("person_upsert", p))
        for term in (p["name"], p["character_name"]):
            if term and term != "You (DM)":
                evs.append(NewEvent("vocab_add", {"term": term, "category": "person", "source": "character"}))
    evs += [NewEvent("vocab_add", {"term": t, "category": c, "source": "seed"}) for t, c in DEMO_VOCAB]
    from .events.play_tools import CharacterSheet, upsert_character
    from .events.state import fold
    from .events.tools import ToolContext
    st = fold([{"type": e.type, "payload": e.payload} for e in evs])
    for ch in DEMO_CHARACTERS:
        ctx = ToolContext(state=st, get_line=lambda i: None, find_lines=lambda *a: [])
        new = upsert_character(ctx, CharacterSheet.model_validate(ch))
        st = fold([{"type": e.type, "payload": e.payload} for e in new], st)
        evs += new
    evlog.append(evs, actor="system", tool="seed", session_id=None, undoable=False)

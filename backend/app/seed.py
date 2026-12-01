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


def seed_events(campaign_id: int) -> None:
    evlog = EventLog(campaign_id)
    evs = [NewEvent("campaign_update", {"name": DEMO_NAME, "rules_version": "2014"})]
    for p in DEMO_PEOPLE:
        evs.append(NewEvent("person_upsert", p))
        for term in (p["name"], p["character_name"]):
            if term and term != "You (DM)":
                evs.append(NewEvent("vocab_add", {"term": term, "category": "person", "source": "character"}))
    evs += [NewEvent("vocab_add", {"term": t, "category": c, "source": "seed"}) for t, c in DEMO_VOCAB]
    evlog.append(evs, actor="system", tool="seed", session_id=None, undoable=False)

"""Append-only event log with group-based undo/redo and rewind.

Every tool call writes one *group* of events. Undo appends an `undo` event
targeting a group; redo undoes that undo. Because undo events are themselves
events, the effective set is computed by walking the log backwards:

    an `undo` event is effective iff its own group has not been undone.

Rewind to time T = one new group containing undo events for every effective
group after T, so a rewind is itself a single undo step.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select

from ..db import session_scope
from ..models import Event
from .state import fold

UNDO = "undo"


def new_group_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class NewEvent:
    type: str
    payload: dict
    summary: str = ""
    confidence: float | None = None
    status: str = "applied"
    source_line_ids: list[int] = field(default_factory=list)


def event_to_dict(e: Event) -> dict:
    ts = e.ts if e.ts.tzinfo else e.ts.replace(tzinfo=timezone.utc)
    return {
        "id": e.id, "ts": ts.isoformat(), "group_id": e.group_id, "type": e.type,
        "payload": e.payload, "actor": e.actor, "tool": e.tool, "summary": e.summary,
        "confidence": e.confidence, "status": e.status, "source_line_ids": e.source_line_ids,
        "undoable": e.undoable, "session_id": e.session_id,
    }


def undone_groups(events: list[dict]) -> set[str]:
    undone: set[str] = set()
    for ev in reversed(events):
        if ev["type"] == UNDO and ev["group_id"] not in undone:
            undone.update(ev["payload"]["target_groups"])
    return undone


def effective_events(events: list[dict]) -> list[dict]:
    undone = undone_groups(events)
    return [e for e in events
            if e["type"] != UNDO and e["group_id"] not in undone and e["status"] == "applied"]


class EventLog:
    """Owns the log for one campaign and keeps the projected state cached in memory."""

    def __init__(self, campaign_id: int):
        self.campaign_id = campaign_id
        self.events: list[dict] = []
        self.state: dict = {}
        self.reload()

    # -- reading -----------------------------------------------------------
    def reload(self) -> None:
        with session_scope() as s:
            rows = s.scalars(select(Event).where(Event.campaign_id == self.campaign_id).order_by(Event.id)).all()
            self.events = [event_to_dict(r) for r in rows]
        self.state = fold(effective_events(self.events))

    def state_at(self, as_of: datetime) -> dict:
        """Read-only view of the state as it was at `as_of` (for 'what did it look like 5 min ago')."""
        cutoff = as_of.astimezone(timezone.utc).isoformat()
        return fold(effective_events([e for e in self.events if e["ts"] <= cutoff]))

    def groups(self) -> list[dict]:
        """Groups in log order with their undo status (for the action log UI)."""
        undone = undone_groups(self.events)
        out: dict[str, dict] = {}
        for e in self.events:
            g = out.setdefault(e["group_id"], {
                "group_id": e["group_id"], "ts": e["ts"], "actor": e["actor"], "tool": e["tool"],
                "summaries": [], "undoable": e["undoable"], "is_undo": e["type"] == UNDO,
                "undone": e["group_id"] in undone, "event_ids": [], "status": e["status"],
                "source_line_ids": [],
            })
            g["event_ids"].append(e["id"])
            g["source_line_ids"] += e["source_line_ids"]
            if e["summary"]:
                g["summaries"].append(e["summary"])
        return list(out.values())

    # -- writing -----------------------------------------------------------
    def append(self, new: list[NewEvent], *, actor: str, tool: str, session_id: int | None,
               undoable: bool = True, group_id: str | None = None) -> str:
        if not new:
            return ""
        gid = group_id or new_group_id()
        with session_scope() as s:
            rows = [Event(campaign_id=self.campaign_id, session_id=session_id, group_id=gid, type=n.type,
                          payload=n.payload, actor=actor, tool=tool, summary=n.summary,
                          confidence=n.confidence, status=n.status, source_line_ids=n.source_line_ids,
                          undoable=undoable) for n in new]
            s.add_all(rows)
            s.flush()
            dicts = [event_to_dict(r) for r in rows]
        self.events.extend(dicts)
        if any(d["type"] == UNDO for d in dicts):
            self.state = fold(effective_events(self.events))  # full replay; cheap at table scale
        else:
            from .state import apply_event
            for d in dicts:
                if d["status"] == "applied":
                    apply_event(self.state, d)
        return gid

    # -- undo / redo / rewind ---------------------------------------------
    def _last_effective_group(self, *, want_undo: bool) -> dict | None:
        for g in reversed(self.groups()):
            if g["undone"] or not g["undoable"] or g["status"] != "applied":
                continue
            if g["tool"] == "redo":  # a redo is never itself a redo candidate
                continue
            if g["is_undo"] == want_undo:
                return g
            if not want_undo:
                continue
            # For redo, stop at the first effective non-undo action: redo is only
            # valid immediately after undos (standard editor semantics).
            return None
        return None

    def undo(self, group_id: str | None = None, *, actor: str = "dm", session_id: int | None = None) -> str | None:
        target = next((g for g in self.groups() if g["group_id"] == group_id), None) if group_id \
            else self._last_effective_group(want_undo=False)
        if not target or target["undone"] or not target["undoable"]:
            return None
        summary = "Undo: " + ("; ".join(target["summaries"]) or target["tool"])
        if target["is_undo"]:
            summary = "Redo: " + "; ".join(s.removeprefix("Undo: ") for s in target["summaries"])
        return self.append([NewEvent(UNDO, {"target_groups": [target["group_id"]]}, summary)],
                           actor=actor, tool="redo" if target["is_undo"] else "undo", session_id=session_id)

    def redo(self, *, actor: str = "dm", session_id: int | None = None) -> str | None:
        last_undo = self._last_effective_group(want_undo=True)
        if not last_undo:
            return None
        return self.undo(last_undo["group_id"], actor=actor, session_id=session_id)

    def rewind(self, to: datetime, *, actor: str = "dm", session_id: int | None = None) -> str | None:
        cutoff = to.astimezone(timezone.utc).isoformat()
        targets = [g["group_id"] for g in self.groups()
                   if g["ts"] > cutoff and not g["undone"] and g["undoable"] and g["status"] == "applied"]
        if not targets:
            return None
        return self.append([NewEvent(UNDO, {"target_groups": targets},
                                     f"Rewind to {to.astimezone().strftime('%H:%M:%S')} ({len(targets)} actions)")],
                           actor=actor, tool="rewind", session_id=session_id)

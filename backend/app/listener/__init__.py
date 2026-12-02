"""The listener: turns finished transcript lines into game events, suggestions and reference cards.

Flow per batch of new lines (debounced ~0.8 s so a burst of speech costs one call):
  prefilter → extractor (Claude when configured, offline rules otherwise or on failure)
  → each candidate: confidence ≥ threshold ? auto-apply (Undo-able) : "Apply?" suggestion
  → reference cards (rules questions, spells cast, conditions applied).
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import re
import time
from collections import deque
from dataclasses import asdict
from typing import TYPE_CHECKING

from .. import srd
from ..events.log import NewEvent
from ..events.play_tools import Ambiguous
from ..events.tools import TOOLS, ToolError
from .places import travel_intent
from .heuristics import Candidate, Card, Extractor, all_monsters_down

if TYPE_CHECKING:
    from ..core import Copilot

log = logging.getLogger(__name__)
_card_ids = itertools.count(1)

RELEVANT = re.compile(
    r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|thirty|forty|fifty)\b|damage|heal|hit|initiative|turn|cast|spell|slot|concentrat|save|"
    r"prone|poison|stun|frighten|charm|grappl|restrain|blind|deaf|paraly|petrif|invisib|unconscious|exhaust|incapacit|"
    r"inspiration|rest|legendary|recharge|reaction|dead|dies|down|combat|fight|attack|\?|stand|stood|temp|"
    r"enter|arrive|descend|climb|wade|head|reach|step|walk|area|room|door|return|cross|make your way|push|go |"
    r"find|found|gold|silver|copper|coins?|gp|treasure|loot|reward|pay|promise|swear|vow|quest|meet|met", re.I)


class Listener:
    def __init__(self, cp: "Copilot"):
        self.cp = cp
        self.pending: list[dict] = []
        self.task: asyncio.Task | None = None
        self.cards: deque[dict] = deque(maxlen=30)
        self.log: deque[dict] = deque(maxlen=200)   # what the listener decided, for debugging/replay
        self.lock = asyncio.Lock()
        self.last_error = ""
        self.mode_used = ""
        self._end_suggested_for = None

    # ---------------------------------------------------------------- intake
    def on_line(self, line: dict) -> None:
        if self.cp.settings().get("listener_mode", "auto") == "off":
            return
        self.pending.append(line)
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._debounced())

    async def _debounced(self) -> None:
        await asyncio.sleep(self.cp.settings().get("listener_debounce_s", 0.8))
        await self.flush()

    async def flush(self) -> None:
        async with self.lock:
            while self.pending:
                batch, self.pending = self.pending, []
                try:
                    await self.process(batch)
                except Exception:
                    log.exception("listener batch failed")

    # ---------------------------------------------------------------- processing
    async def process(self, new_lines: list[dict]) -> None:
        cp = self.cp
        st = cp.log.state
        names = [v["term"].lower() for v in st["vocab"].values() if len(v["term"]) >= 4] + \
            [e["name"].lower() for e in st.get("world", {}).values()]
        relevant = [ln for ln in new_lines if RELEVANT.search(ln["text"]) or any(n in ln["text"].lower() for n in names)
                    or travel_intent(ln["text"])]
        if not relevant and not st["combat"]["active"]:
            return
        ids = {ln["id"] for ln in new_lines}
        context = [ln for ln in cp.recent_lines(30) if ln["id"] not in ids and ln["id"] < min(ids)][-20:]
        version = st["campaign"]["rules_version"]
        recent_targets = []
        for e in reversed(cp.log.events[-60:]):
            t = e["payload"].get("target") if isinstance(e.get("payload"), dict) else None
            if t and e["type"] in ("damage", "heal", "condition_set", "hp_set") and t not in recent_targets:
                recent_targets.append(t)
        ex = Extractor(st, version, recent_targets=recent_targets, scenes=cp.adventures.scenes())
        cands, cards = ex.extract(new_lines, context)
        mode = cp.settings().get("listener_mode", "auto")
        from ..config import env
        if mode == "auto" and env.anthropic_api_key and relevant and not cp.audio.paused:
            try:
                from .llm import llm_extract
                llm_cands, questions = await llm_extract(cp, new_lines, context)
                # the model sees everything the rules saw, and more; but "where do they want to go" is only a
                # question for the DM, so the rules' travel suggestion stays if the model didn't make one
                travel = [c for c in cands if c.tool == "set_scene" and c.confidence < 0.85]
                cands = llm_cands + ([] if any(c.tool == "set_scene" for c in llm_cands) else travel)
                self.mode_used, self.last_error = "llm", ""
                for q in questions:
                    hits = srd.search(q["search"], version=version, kinds=["rule", "condition", "spell"], limit=3)
                    if hits and not any(c.kind == "rule" for c in cards):
                        h = hits[0]
                        cards.append(Card("rule", h["name"], h["text"], h["source"], q.get("line_id"), h["version_note"],
                                          f"{h['kind']}:{h['key']}", [{"name": x["name"], "kind": x["kind"], "key": x["key"]} for x in hits[1:]]))
            except Exception as e:  # network/LLM trouble: the offline rules already ran
                self.mode_used, self.last_error = "rules (LLM failed)", f"{type(e).__name__}: {e}"
                log.warning("listener LLM failed, using offline rules: %s", e)
        else:
            self.mode_used = "rules"
        for c in cands:
            await self.apply(c)
        for card in cards:
            self.add_card(card)
        for eid in dict.fromkeys(ex.npc_mentions):
            e = cp.log.state.get("world", {}).get(eid)
            if e:
                body = "\n".join(x for x in (e.get("description", ""), f"Voice: {e['notes']}" if e.get("notes") else "",
                                             f"Secret: {e['secret']}" if e.get("secret") else "",
                                             f"Status: {e['status']}" if e.get("status") else "") if x)
                self.add_card(Card("npc", e["name"], body or "No notes yet.", "Campaign wiki", new_lines[-1]["id"], "",
                                   f"npc:{eid}"))
        st = cp.log.state
        if st["combat"]["active"] and all_monsters_down(st) and self._end_suggested_for != id(st["combat"]["combatants"]):
            if not any(s["tool"] == "end_combat" for s in st["suggestions"].values()):
                await self.suggest(Candidate("end_combat", {}, 0.7, [new_lines[-1]["id"]], "every monster is down"))
            self._end_suggested_for = id(st["combat"]["combatants"])

    async def apply(self, c: Candidate) -> None:
        cp = self.cp
        threshold = cp.settings().get("auto_apply_confidence", 0.85)
        spec = TOOLS.get(c.tool)
        if spec is None:
            return
        entry = {"ts": time.time(), "tool": c.tool, "params": c.params, "confidence": c.confidence,
                 "line_ids": c.line_ids, "reason": c.reason}
        try:
            spec.params.model_validate(c.params)
        except Exception as e:
            self.log.append(entry | {"outcome": f"invalid: {e}"})
            return
        if c.confidence >= threshold and not c.options:
            try:
                gid = await cp.execute(c.tool, c.params, actor="auto", source_line_ids=c.line_ids, confidence=c.confidence)
                self.log.append(entry | {"outcome": "applied" if gid else "no change", "group_id": gid})
                if gid and c.tool == "set_condition" and c.params.get("active", True):
                    self.condition_card(c.params["condition"], c.line_ids)
                return
            except Ambiguous as e:
                c.options = [{"label": o, "params": {"target": o}} for o in e.options]
                c.reason += f" ({e})"
            except ToolError as e:
                self.log.append(entry | {"outcome": f"rejected: {e}"})
                return
        await self.suggest(c)
        self.log.append(entry | {"outcome": "suggested"})

    async def suggest(self, c: Candidate) -> str | None:
        """Queue an "Apply?" card. The preview text comes from a dry run of the tool."""
        cp = self.cp
        spec = TOOLS[c.tool]
        opts = []
        for o in (c.options or [None]):
            params = {**c.params, **(o["params"] if o else {})}
            try:
                evs = spec.fn(cp._ctx(), spec.params.model_validate(params)) if spec.fn else []
                preview = next((e.summary for e in evs if e.summary), c.tool.replace("_", " "))
                opts.append({"label": o["label"] if o else "", "params": params, "preview": preview})
            except Ambiguous as e:
                for name in e.options:
                    p2 = {**params, "target": name}
                    try:
                        evs = spec.fn(cp._ctx(), spec.params.model_validate(p2))
                        opts.append({"label": name, "params": p2, "preview": evs[0].summary})
                    except ToolError:
                        pass
            except ToolError as e:
                log.info("suggestion dropped (%s): %s", c.tool, e)
            except Exception:
                log.exception("preview failed")
        if not opts:
            return None
        if c.tool == "end_combat" and not opts[0]["preview"]:
            opts[0]["preview"] = "End combat"
        payload = {"tool": c.tool, "params": opts[0]["params"], "options": opts if len(opts) > 1 else [],
                   "preview": opts[0]["preview"], "reason": c.reason, "confidence": c.confidence, "line_ids": c.line_ids}
        pending = cp.log.state["suggestions"]
        if any(s["tool"] == c.tool and s["params"] == payload["params"] for s in pending.values()):
            return None                                     # already asked
        extra: list[NewEvent] = []
        if c.tool == "set_scene":
            try:
                payload["scene"] = cp.adventures.brief(int(payload["params"]["scene"]))
            except Exception:
                log.exception("scene brief failed")
            # the table changed its mind: an older "go to…?" is replaced by the new one
            extra = [NewEvent("suggestion_resolve", {"id": sid, "outcome": "superseded"}, "")
                     for sid, s in pending.items() if s["tool"] == "set_scene"]
        label = opts[0]["preview"] if len(opts) == 1 else f"{c.tool.replace('_', ' ')}: {', '.join(o['label'] for o in opts)}?"
        return cp.log_append(extra + [NewEvent("suggestion_add", payload, f"Suggested: {label}", confidence=c.confidence,
                                               source_line_ids=c.line_ids)], actor="auto", tool="suggest")

    # ---------------------------------------------------------------- cards
    def add_card(self, card: Card) -> None:
        window = 1200 if card.kind == "nudge" else 600 if card.kind == "npc" else 120
        if any(c["key"] == card.key and time.time() - c["ts"] < window for c in self.cards):
            return  # same card shown in the last two minutes
        d = asdict(card) | {"id": f"c{next(_card_ids)}", "ts": time.time()}
        self.cards.append(d)
        self.cp.hub.send("card", d)

    def condition_card(self, condition: str, line_ids: list[int]) -> None:
        version = self.cp.log.state["campaign"]["rules_version"]
        e = srd.get_entry("condition", condition, version)
        if e:
            self.add_card(Card("condition", e["name"], e["text"], e["source"], line_ids[0] if line_ids else None,
                               e["version_note"], f"condition:{e['key']}"))

    def dismiss_card(self, card_id: str) -> None:
        for c in list(self.cards):
            if c["id"] == card_id:
                self.cards.remove(c)
        self.cp.hub.send("cards", list(self.cards))

    def status(self) -> dict:
        from ..config import env
        mode = self.cp.settings().get("listener_mode", "auto")
        return {"mode": mode, "llm": bool(env.anthropic_api_key) and mode == "auto", "last_used": self.mode_used,
                "last_error": self.last_error, "pending": len(self.pending)}

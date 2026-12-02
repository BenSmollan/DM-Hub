"""Adventure ingestion jobs, outline access (with DM edits applied), page images and 'what's next'."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..config import env
from ..db import session_scope
from ..events.log import NewEvent
from ..models import Adventure, AdventureNode
from .ingest import build_outline, extract_pages, names_for_vocab

if TYPE_CHECKING:
    from ..core import Copilot

log = logging.getLogger(__name__)
NAV_KINDS = ("chapter", "section", "room")


def adv_dir(adv_id: int) -> Path:
    return env.data_dir / "adventures" / str(adv_id)


class Adventures:
    def __init__(self, cp: "Copilot"):
        self.cp = cp
        self.tasks: dict[int, asyncio.Task] = {}

    # ---------------------------------------------------------------- jobs
    def create(self, filename: str, data: bytes) -> int:
        if not data.startswith(b"%PDF"):
            raise ValueError("That isn't a PDF file")
        title = re.sub(r"[_-]+", " ", Path(filename).stem).strip().title() or "Adventure"
        with session_scope() as s:
            a = Adventure(campaign_id=self.cp.campaign_id, title=title, filename=Path(filename).name, status="queued")
            s.add(a)
            s.flush()
            aid = a.id
        d = adv_dir(aid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "source.pdf").write_bytes(data)
        self.tasks[aid] = asyncio.create_task(self.ingest(aid))
        return aid

    def reprocess(self, aid: int) -> None:
        """Re-read an uploaded adventure with the current reader (keeps the PDF; replaces the outline)."""
        if aid in self.tasks and not self.tasks[aid].done():
            raise ValueError("Already being read")
        if not (adv_dir(aid) / "source.pdf").exists():
            raise ValueError("The original PDF is missing; upload it again")
        with session_scope() as s:
            for row in s.scalars(select(AdventureNode).where(AdventureNode.adventure_id == aid)):
                s.delete(row)
        shutil.rmtree(adv_dir(aid) / "images", ignore_errors=True)
        shutil.rmtree(adv_dir(aid) / "pages", ignore_errors=True)
        self._update(aid, status="queued", progress=0.0, message="Re-reading", used_llm=False)
        self.tasks[aid] = asyncio.create_task(self.ingest(aid))

    def _update(self, aid: int, **kw) -> None:
        with session_scope() as s:
            a = s.get(Adventure, aid)
            for k, v in kw.items():
                setattr(a, k, v)
            info = self._info(a)
        self.cp.hub.send("adventure", info)

    async def ingest(self, aid: int) -> None:
        loop = asyncio.get_running_loop()
        last = [0.0]

        def progress(p: float, msg: str) -> None:  # called from the worker thread
            if p - last[0] >= 0.03 or p >= 0.99:
                last[0] = p
                loop.call_soon_threadsafe(lambda: self._update(aid, progress=round(p, 3), message=msg))

        try:
            self._update(aid, status="reading", progress=0.02, message="Opening the PDF")
            d = adv_dir(aid)
            version = self.cp.log.state["campaign"]["rules_version"]
            lines, maps, pages = await asyncio.to_thread(extract_pages, d / "source.pdf", d / "images", progress)
            if not lines:
                raise ValueError("No text found: this PDF may be scanned images only (OCR support is not built yet)")
            self._update(aid, pages=pages)
            used_llm, found = False, None
            if env.anthropic_api_key:
                self._update(aid, status="enriching")
                from . import llm
                try:
                    if maps:
                        await llm.look_at_maps(self.cp, maps, d / "images", progress)
                        maps = [m for m in maps if m.get("is_map", True)]       # drop illustrations Claude rejected
                    found = await llm.structure(self.cp, lines, pages, progress)
                    used_llm = True
                except Exception as e:  # keep the layout outline if Claude is unavailable
                    log.warning("adventure Claude pass failed: %s", e)
                    progress(0.85, f"Claude pass failed ({type(e).__name__}); using the layout outline")
            nodes = await asyncio.to_thread(build_outline, lines, maps, version, progress,
                                            found["headings"] if found and found["headings"] else None)
            if found:
                from .ingest import _prune_empty
                llm.apply_kinds(nodes, found["kinds"])
                for r in found["extras"]:
                    llm.merge(nodes, r)
                llm.apply_read_aloud(nodes, found.get("read_aloud", []))
                nodes = _prune_empty(nodes)
            self._save(aid, nodes)
            from ..maps import pins_from_areas, room_keys
            saved = self.nodes(aid)
            keys = room_keys(saved)
            places = [(n["id"], n["title"]) for n in saved if n["kind"] in ("room", "section")]
            pin_events = [NewEvent("map_pin_upsert", {"map_id": f"a{aid}-n{n['id']}", "pin": pin}, "")
                          for n in saved if n["kind"] == "map" and n["data"].get("areas")
                          for pin in pins_from_areas(f"a{aid}-n{n['id']}", n["data"]["areas"], keys, places)]
            title = next((n.title for n in nodes if n.kind == "chapter" and n.page_start == 1), None)
            self._update(aid, status="ready", progress=1.0, pages=pages, used_llm=used_llm,
                         message=f"{sum(n.kind in NAV_KINDS for n in nodes)} places, "
                                 f"{sum(bool(n.data.get('encounter')) for n in nodes)} encounters, "
                                 f"{sum(n.kind == 'npc' for n in nodes)} NPCs, {sum(n.kind == 'map' for n in nodes)} maps",
                         **({"title": title} if title else {}))
            vocab = [NewEvent("vocab_add", {"term": t, "category": c, "source": "adventure"}, "")
                     for t, c in names_for_vocab(nodes) if t.lower() not in self.cp.log.state["vocab"]]
            from ..events.play_tools import complete_statblock
            book = [NewEvent("statblock_upsert", {"key": sbd["key"], "statblock": sbd}, "")
                    for sbd in (complete_statblock({**n.data["statblock"], "name": n.title, "origin": "book",
                                                    "source": f"{title or 'adventure'} p{n.page_start}"}, "book")
                                for n in nodes if n.kind == "statblock" and n.data.get("statblock") and n.title != "Stat block")]
            wiki = []
            have = {e["name"].lower() for e in self.cp.log.state.get("world", {}).values()}
            for n in saved:
                if n["kind"] == "npc" and n["title"].lower() not in have:
                    have.add(n["title"].lower())
                    d = n["data"]
                    entry = {"id": f"npc{n['id']}", "name": n["title"], "kind": "npc", "node_id": n["id"],
                             "description": d.get("description") or n["body"][:300], "notes": d.get("voice", ""),
                             "secret": " ".join(x for x in (d.get("secret", ""), f"Wants: {d['wants']}" if d.get("wants") else "") if x),
                             "source": "adventure"}
                    wiki.append(NewEvent("world_upsert", {"entry": entry}, ""))
            evs = [NewEvent("adventure_activate", {"id": aid}, f"Adventure ready: {title or aid}")] + vocab + book + pin_events + wiki
            if vocab:
                evs[0].summary += f" ({len(vocab)} names added to the vocabulary)"
            self.cp.log_append(evs, actor="system", tool="adventure_import")
        except Exception as e:
            log.exception("adventure ingest failed")
            self._update(aid, status="error", message=str(e)[:290])

    def _save(self, aid: int, nodes) -> list[int]:
        with session_scope() as s:
            ids: list[int] = []
            for i, n in enumerate(nodes):
                row = AdventureNode(adventure_id=aid, parent_id=ids[n.parent] if n.parent is not None else None, ord=i,
                                    kind=n.kind, title=n.title[:300], body=n.body, page_start=n.page_start,
                                    page_end=n.page_end, data={}, source=n.data.get("source", "layout"))
                s.add(row)
                s.flush()
                ids.append(row.id)
            # second pass: translate list indices in data (links) to row ids
            for i, n in enumerate(nodes):
                data = dict(n.data)
                if "links" in data:
                    data["links"] = [ids[j] for j in data["links"]]
                s.get(AdventureNode, ids[i]).data = data
        return ids

    # ---------------------------------------------------------------- reading
    @staticmethod
    def _info(a: Adventure) -> dict:
        return {"id": a.id, "title": a.title, "filename": a.filename, "pages": a.pages, "status": a.status,
                "progress": a.progress, "message": a.message, "used_llm": a.used_llm}

    def list(self) -> list[dict]:
        with session_scope() as s:
            return [self._info(a) for a in s.scalars(select(Adventure).where(Adventure.campaign_id == self.cp.campaign_id)
                                                     .order_by(Adventure.id))]

    def nodes(self, aid: int) -> list[dict]:
        edits = self.cp.log.state.get("adventure", {}).get("edits", {})
        with session_scope() as s:
            rows = s.scalars(select(AdventureNode).where(AdventureNode.adventure_id == aid).order_by(AdventureNode.ord)).all()
            out = []
            for r in rows:
                d = {"id": r.id, "parent_id": r.parent_id, "kind": r.kind, "title": r.title, "body": r.body,
                     "page_start": r.page_start, "page_end": r.page_end, "data": r.data, "source": r.source}
                e = edits.get(str(r.id))
                if e:
                    d.update({k: v for k, v in e.items() if k in ("title", "body", "kind", "hidden")})
                    if e.get("encounter"):
                        enc = e["encounter"]
                        d["data"] = {**d["data"], "encounter_edit": enc, "encounter": True,
                                     **{k: enc[k] for k in ("tactics", "terrain") if k in enc}}
                        if "monsters" in enc:
                            d["data"]["monsters"] = [{**m, "source": "dm"} for m in enc["monsters"]]
                    d["edited"] = True
                out.append(d)
        return out

    def scenes(self) -> list[tuple[int, str]]:
        aid = self.cp.log.state.get("adventure", {}).get("active")
        if not aid:
            return []
        return [(n["id"], n["title"]) for n in self.nodes(aid) if n["kind"] in ("room", "section") and not n.get("hidden")]

    def next_scenes(self, aid: int, node_id: int | None) -> list[dict]:
        """Where the party is likely to go next: linked areas first, then the next places in reading order."""
        nodes = self.nodes(aid)
        nav = [n for n in nodes if n["kind"] in NAV_KINDS and not n.get("hidden")
               and not re.match(r"(appendix|credits|introduction|running the adventure|conclusion)", n["title"], re.I)]
        by_id = {n["id"]: n for n in nodes}
        visited = set(self.cp.log.state.get("adventure", {}).get("visited", []))
        cur = by_id.get(node_id) if node_id else None
        picks: list[tuple[dict, str]] = []
        if cur:
            for lid in cur["data"].get("links", []):
                if lid in by_id:
                    picks.append((by_id[lid], "connected"))
            idx = next((i for i, n in enumerate(nav) if n["id"] == cur["id"]), -1)
            picks += [(n, "next in the book") for n in nav[idx + 1: idx + 4]]
        else:                                         # the start of play: the first chapter's first places with content
            first = next((i for i, n in enumerate(nav) if n["kind"] == "chapter"), 0)
            has_text = {n["parent_id"] for n in nodes if n["kind"] == "read_aloud"}
            start = [n for n in nav[first:] if n["kind"] != "chapter" and (n["body"].strip() or n["id"] in has_text)]
            picks += [(n, "start here") for n in (start or nav)[:3]]
        out, seen = [], set()
        for n, why in picks:
            if n["id"] in seen:
                continue
            seen.add(n["id"])
            kids = [c for c in nodes if c["parent_id"] == n["id"]]
            ra = next((c["body"] for c in kids if c["kind"] == "read_aloud"), "")
            out.append({"id": n["id"], "title": n["title"], "kind": n["kind"], "page": n["page_start"], "why": why,
                        "visited": n["id"] in visited, "read_aloud": ra[:220],
                        "monsters": n["data"].get("monsters", []), "encounter": bool(n["data"].get("encounter")),
                        "flags": sorted({c["kind"] for c in kids if c["kind"] in ("treasure", "secret", "npc", "item")})})
        return out[:5]

    def brief(self, node_id: int, full: bool = False) -> dict:
        """What the DM needs to run a place at a glance: page, opening read-aloud, fight, secrets."""
        aid = self.cp.log.state.get("adventure", {}).get("active")
        nodes = self.nodes(aid) if aid else []
        n = next((x for x in nodes if x["id"] == node_id), None)
        if not n:
            return {"id": node_id}
        kids = [c for c in nodes if c["parent_id"] == n["id"] and not c.get("hidden")]
        ra = next((c["body"] for c in kids if c["kind"] == "read_aloud"), "")
        out = {"id": n["id"], "title": n["title"], "page": n["page_start"], "read_aloud": ra if full else ra[:260],
                "summary": (n["body"] or "")[:200], "encounter": bool(n["data"].get("encounter")),
                "monsters": [{"name": m["name"], "count": m.get("count", 1)} for m in n["data"].get("monsters", [])],
                "flags": sorted({c["kind"] for c in kids if c["kind"] in ("treasure", "secret", "npc", "item", "map")}),
                "visited": n["id"] in set(self.cp.log.state.get("adventure", {}).get("visited", []))}
        if full:   # every read-aloud passage of the place, in order, and its notable entries
            out["read_alouds"] = [c["body"] for c in kids if c["kind"] == "read_aloud"]
            out["entries"] = [{"id": c["id"], "kind": c["kind"], "title": c["title"]} for c in kids
                              if c["kind"] in ("npc", "secret", "treasure", "item", "map", "statblock", "room", "section")]
            out["tactics"] = n["data"].get("tactics", "")
        return out

    def node(self, node_id: int) -> dict | None:
        aid = self.cp.log.state.get("adventure", {}).get("active")
        if not aid:
            return None
        return next((n for n in self.nodes(aid) if n["id"] == node_id), None)

    def evaluate(self, monsters: list[dict], method: str | None = None) -> dict:
        """Resolve each monster's stat block and rate the fight against the current party."""
        from ..encounters import evaluate, scale_suggestions
        from ..events.play_tools import lookup_statblock
        st = self.cp.log.state
        method = method or st["campaign"]["rules_version"]
        rows, flat = [], []
        for m in monsters:
            sb, src = lookup_statblock(st, m["name"])
            rows.append({"name": m["name"], "count": m.get("count", 1), "resolved": src,
                         "cr": sb.get("cr") if sb else None, "xp": sb.get("xp") if sb else None,
                         "ac": sb.get("ac") if sb else None, "hp": sb.get("hp") if sb else None})
            if sb:
                flat += [{"name": m["name"], "cr": sb.get("cr", 0), "xp": sb.get("xp", 0)}] * max(0, m.get("count", 1))
        levels = [c.get("level", 1) for cid, c in st["characters"].items() if not st["party"].get(cid, {}).get("dead")]
        out = {"monsters": rows, "party_levels": levels, "unresolved": [r["name"] for r in rows if not r["resolved"]]}
        if flat and levels:
            out["difficulty"] = evaluate(levels, flat, method)
            out["scaling"] = scale_suggestions(levels, flat, method)
        return out

    def encounters(self) -> list[dict]:
        aid = self.cp.log.state.get("adventure", {}).get("active")
        if not aid:
            return []
        out = []
        for n in self.nodes(aid):
            if n.get("hidden") or not (n["data"].get("encounter") or n["data"].get("monsters")):
                continue
            ev = self.evaluate(n["data"].get("monsters") or [])
            out.append({"node_id": n["id"], "title": n["title"], "page": n["page_start"], "kind": n["kind"],
                        "tactics": n["data"].get("tactics", ""), "terrain": n["data"].get("terrain", ""), **ev})
        return out

    def page_png(self, aid: int, page: int) -> Path:
        d = adv_dir(aid) / "pages"
        f = d / f"{page}.png"
        if not f.exists():
            import pdfplumber
            d.mkdir(parents=True, exist_ok=True)
            with pdfplumber.open(str(adv_dir(aid) / "source.pdf")) as pdf:
                if not 1 <= page <= len(pdf.pages):
                    raise ValueError("No such page")
                pdf.pages[page - 1].to_image(resolution=90).original.save(f)
        return f

    def delete(self, aid: int) -> None:
        with session_scope() as s:
            a = s.get(Adventure, aid)
            if a:
                s.delete(a)
        shutil.rmtree(adv_dir(aid), ignore_errors=True)

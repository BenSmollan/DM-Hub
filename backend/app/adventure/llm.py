"""Claude passes over an uploaded adventure (only when an Anthropic key is configured).

1. structure(): the book in ~15-page windows → which lines are real chapter/section/room headings, plus NPCs
   (wants, secret, voice), encounters (monsters, tactics), secrets, items and hooks. Headings feed back into the
   layout outline builder, so bodies, read-aloud boxes and page links still come from the book's own text.
2. look_at_maps(): every map candidate image → is it really a map, what is it called, which labelled areas are on
   it and where (as percentages of the image) — those become map pins.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ..claude import heavy
from .ingest import Line, Node, heading_key

if TYPE_CHECKING:
    from ..core import Copilot

log = logging.getLogger(__name__)
WINDOW_PAGES = 15
PARALLEL = 3


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": props, "required": required or list(props)}


S, I = {"type": "string"}, {"type": "integer"}
STRUCTURE_SCHEMA = _obj({
    "headings": {"type": "array", "items": _obj({"page": I, "text": S, "level": I, "kind": {"type": "string", "enum": ["chapter", "section", "room"]}})},
    "npcs": {"type": "array", "items": _obj({"name": S, "page": I, "description": S, "wants": S, "secret": S, "voice": S, "location": S})},
    "encounters": {"type": "array", "items": _obj({"location": S, "page": I, "tactics": S,
                                                   "monsters": {"type": "array", "items": _obj({"name": S, "count": I})}})},
    "secrets": {"type": "array", "items": _obj({"text": S, "page": I, "location": S})},
    "items": {"type": "array", "items": _obj({"name": S, "page": I, "location": S, "description": S})},
    "hooks": {"type": "array", "items": _obj({"title": S, "page": I, "text": S})},
    "read_aloud": {"type": "array", "items": _obj({"page": I, "starts_with": S})},
})

STRUCTURE_SYSTEM = """You turn pages of a tabletop RPG adventure into a Dungeon Master's prep outline.
The text was extracted from a PDF. "[page N]" marks page starts. Lines starting "## " were set in a larger or bold
font (heading candidates, but also pull-quotes and labels). Lines starting "> " were in a shaded box (usually
read-aloud text or a sidebar).

headings: every real chapter, section and keyed location heading on these pages, in order. Copy "text" EXACTLY as
the line appears (without the "## "). level: 1 chapter/part, 2 section, 3 sub-section or keyed area. kind "room"
only for keyed locations ("1. Flooded Nave", "A3. Crypt", "Area 12"); otherwise "chapter" or "section".
Leave out running headers, page numbers, table headers, stat block lines and captions.

npcs: named characters (not generic monsters). wants/secret/voice only if the text says so, else "".
encounters: places where a fight is likely, with the monsters and counts named, and any tactics given.
secrets, items (notable treasure and magic items), hooks (reasons for the party to get involved).
read_aloud: every passage written to be read out to the players (boxed or not): give the page and the first 8–12
words exactly as printed. GM notes, options for the DM, sidebars and rules text are not read-aloud, even in a box.
Use the location headings' text for "location". Extract only what the text states; never invent."""

MAP_SCHEMA = _obj({
    "is_map": {"type": "boolean"},
    "title": S,
    "kind": {"type": "string", "enum": ["dungeon", "building", "cave", "town", "region", "world", "battle", "other"]},
    "areas": {"type": "array", "items": _obj({"label": S, "name": S, "x": {"type": "number"}, "y": {"type": "number"}})},
})
MAP_SYSTEM = """You look at one image cut from a tabletop RPG adventure PDF.
Decide whether it is a map (dungeon, building, cave, town, region, battle map) rather than an illustration or a
handout. If it is a map: give it a short title (use the printed title if visible), its kind, and list every
labelled or numbered area you can read: label (e.g. "1", "A3"), name if printed (else ""), and the position of the
label as x and y percentages of the image width and height (0 = left/top, 100 = right/bottom).
If it is not a map, set is_map false and leave areas empty."""


def _window_text(lines: list[Line], first: int, last: int, body_size: float) -> str:
    out, page = [], None
    for ln in lines:
        if not first <= ln.page <= last:
            continue
        if ln.page != page:
            out.append(f"[page {ln.page}]")
            page = ln.page
        prefix = "> " if ln.boxed else "## " if (ln.size >= body_size + 1.5 or (ln.bold and len(ln.text) < 70)) else ""
        out.append(prefix + ln.text)
    return "\n".join(out)


def _client(client):
    if client is not None:
        return client
    import anthropic

    from ..config import env
    return anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=600, max_retries=2)


async def structure(cp: "Copilot", lines: list[Line], pages: int, progress, client=None) -> dict:
    """Returns {"headings": {(page, norm): level}, "kinds": {(page, norm): kind}, "extras": [window results]}."""
    from collections import Counter
    client = _client(client)
    model = cp.settings()["llm_heavy_model"]
    body = Counter(round(ln.size) for ln in lines if len(ln.text) > 30).most_common(1)
    body_size = body[0][0] if body else 10
    windows = [(a, min(pages, a + WINDOW_PAGES - 1)) for a in range(1, pages + 1, WINDOW_PAGES)]
    sem = asyncio.Semaphore(PARALLEL)
    done = [0]

    async def one(first: int, last: int) -> dict | None:
        text = _window_text(lines, first, last, body_size)
        if len(text) < 150:
            return None
        api, extra = heavy(client, model)
        async with sem:
            async with api.stream(
                    model=model, max_tokens=32000, system=STRUCTURE_SYSTEM, **extra,
                    messages=[{"role": "user", "content": f"<pages first=\"{first}\" last=\"{last}\">\n{text}\n</pages>"}],
                    output_config={"effort": "medium", "format": {"type": "json_schema", "schema": STRUCTURE_SCHEMA}}) as stream:
                msg = await stream.get_final_message()
        cp.record_llm_usage(model, msg.usage, "adventure structure")
        done[0] += 1
        progress(0.6 + 0.2 * done[0] / len(windows), f"Claude read pages {first}–{last}")
        if msg.stop_reason in ("refusal", "max_tokens"):
            log.warning("structure window %s-%s stopped: %s", first, last, msg.stop_reason)
            if msg.stop_reason == "refusal":
                return None
        try:
            return json.loads(next(b.text for b in msg.content if b.type == "text"))
        except (StopIteration, json.JSONDecodeError) as e:
            log.warning("structure window %s-%s unreadable: %s", first, last, e)
            return None

    results = [r for r in await asyncio.gather(*(one(a, b) for a, b in windows)) if r]
    headings, kinds = {}, {}
    for r in results:
        for h in r.get("headings", []):
            k = heading_key(h["page"], h["text"])
            headings[k] = max(1, min(4, int(h.get("level", 2))))
            kinds[k] = h.get("kind", "section")
    read_aloud = [r_ for r in results for r_ in r.get("read_aloud", [])]
    return {"headings": headings, "kinds": kinds, "extras": results, "read_aloud": read_aloud}


def apply_kinds(nodes: list[Node], kinds: dict) -> None:
    for n in nodes:
        k = kinds.get(heading_key(n.page_start, n.title))
        if k and n.kind in ("chapter", "section", "room"):
            n.kind = k


async def look_at_maps(cp: "Copilot", maps: list[dict], image_dir: Path, progress, client=None) -> None:
    """Adds is_map/title/areas to each map candidate in place."""
    from PIL import Image
    client = _client(client)
    model = cp.settings()["llm_heavy_model"]
    sem = asyncio.Semaphore(PARALLEL)

    async def one(m: dict) -> None:
        try:
            im = Image.open(image_dir / m["file"]).convert("RGB")
            im.thumbnail((1568, 1568))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            data = base64.b64encode(buf.getvalue()).decode()
        except Exception as e:
            log.warning("map image unreadable: %s", e)
            return
        caption = f' The page caption near it reads: "{m["caption"]}".' if m.get("caption") else ""
        api, extra = heavy(client, model)
        async with sem:
            msg = await api.create(
                model=model, max_tokens=12000, system=MAP_SYSTEM, **extra,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
                    {"type": "text", "text": f"Image from page {m['page']}.{caption}"}]}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": MAP_SCHEMA}})
        cp.record_llm_usage(model, msg.usage, "adventure maps")
        if msg.stop_reason == "refusal":
            return
        try:
            r = json.loads(next(b.text for b in msg.content if b.type == "text"))
        except (StopIteration, json.JSONDecodeError):
            return
        m["checked"] = True
        m["is_map"] = bool(r.get("is_map"))
        if r.get("title") and not m.get("caption"):
            m["caption"] = r["title"]
        m["map_kind"] = r.get("kind", "other")
        m["areas"] = [a for a in r.get("areas", []) if 0 <= a.get("x", -1) <= 100 and 0 <= a.get("y", -1) <= 100]

    progress(0.82, f"Claude is checking {len(maps)} map(s)")
    await asyncio.gather(*(one(m) for m in maps))


def _words(t: str, n: int = 6) -> str:
    return " ".join(_norm(t).split()[:n])


def apply_read_aloud(nodes: list[Node], passages: list[dict]) -> int:
    """Claude's list of read-aloud passages corrects the layout guess: boxes that are really GM notes or
    options go back into the text, and narration printed without a box becomes read-aloud. Returns changes."""
    if not passages:
        return 0
    starts = {(p.get("page", 0), _words(p.get("starts_with", ""))) for p in passages if len(_norm(p.get("starts_with", ""))) > 8}
    keys = {k for _, k in starts}
    changed = 0
    for n in nodes:
        if n.kind == "read_aloud" and not any(k and k in _norm(n.body)[:400] for k in keys):
            if n.parent is not None:
                par = nodes[n.parent]
                par.body = (par.body + "\n\n" + n.body).strip()
            n.kind = "text"                            # dropped by the caller's prune
            changed += 1
    have = {_words(n.body) for n in nodes if n.kind == "read_aloud"}
    for page, key in starts:
        if not key or any(key in h or h in key for h in have if h):
            continue
        for i, n in enumerate(nodes):
            if n.kind not in ("section", "room", "chapter") or not n.body or not n.page_start <= page <= max(n.page_end, n.page_start):
                continue
            paras = n.body.split("\n\n")
            hit = next((j for j, para in enumerate(paras) if _norm(para).startswith(key)), None)
            if hit is None:
                continue
            text = paras.pop(hit)
            n.body = "\n\n".join(paras)
            nodes.append(Node("read_aloud", "Read aloud", text, page, page, i, {"source": "llm"}))
            have.add(key)
            changed += 1
            break
    return changed


# ---------------------------------------------------------------------------
# Merging Claude's NPCs / encounters / secrets / items / hooks into the outline
# ---------------------------------------------------------------------------
def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _find_location(nodes: list[Node], name: str, page: int) -> int | None:
    low = _norm(name)
    if low:
        for i, n in enumerate(nodes):
            if n.kind in ("room", "section", "chapter") and (low == _norm(n.title) or low in _norm(n.title)
                                                               or _norm(n.title).split(" ", 1)[-1] == low):
                return i
    # fall back to the place whose pages contain it
    best = None
    for i, n in enumerate(nodes):
        if n.kind in ("room", "section", "chapter") and n.page_start <= page:
            best = i
    return best


def merge(nodes: list[Node], data: dict) -> int:
    added = 0
    for npc in data.get("npcs", []):
        existing = next((x for x in nodes if x.kind == "npc" and _norm(x.title) == _norm(npc["name"])), None)
        extra = {k: v for k, v in npc.items() if k in ("wants", "secret", "voice") and v}
        if existing:
            existing.data.update(extra)
            continue
        nodes.append(Node("npc", npc["name"], npc.get("description", ""), npc["page"], npc["page"],
                          _find_location(nodes, npc.get("location", ""), npc["page"]), extra | {"source": "llm"}))
        added += 1
    for e in data.get("encounters", []):
        i = _find_location(nodes, e["location"], e["page"])
        if i is None:
            continue
        n = nodes[i]
        n.data["encounter"] = True
        if e.get("tactics"):
            n.data["tactics"] = e["tactics"]
        known = {_norm(m["name"]) for m in n.data.get("monsters", [])}
        for m in e.get("monsters", []):
            if _norm(m["name"]) not in known:
                n.data.setdefault("monsters", []).append({"name": m["name"], "count": max(1, m.get("count", 1)),
                                                          "source": "llm", "ref": m["name"]})
    for sct in data.get("secrets", []):
        if not any(n.kind == "secret" and _norm(sct["text"])[:40] in _norm(n.body) for n in nodes):
            nodes.append(Node("secret", "Secret", sct["text"], sct["page"], sct["page"],
                              _find_location(nodes, sct.get("location", ""), sct["page"]), {"source": "llm"}))
            added += 1
    for it in data.get("items", []):
        if not any(n.kind in ("item", "treasure") and _norm(it["name"]) in _norm(n.title + " " + n.body) for n in nodes):
            nodes.append(Node("item", it["name"], it.get("description", ""), it["page"], it["page"],
                              _find_location(nodes, it.get("location", ""), it["page"]), {"source": "llm"}))
            added += 1
    for h in data.get("hooks", []):
        if not any(n.kind == "hook" and _norm(n.title) == _norm(h["title"]) for n in nodes):
            nodes.append(Node("hook", h["title"], h["text"], h["page"], h["page"],
                              _find_location(nodes, "", h["page"]), {"source": "llm"}))
            added += 1
    return added

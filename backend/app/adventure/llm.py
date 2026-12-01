"""Optional Claude enrichment of a parsed adventure (heavy model, structured output, one call per chapter)."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from .ingest import Line, Node

if TYPE_CHECKING:
    from ..core import Copilot

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "npcs": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
            "name": {"type": "string"}, "page": {"type": "integer"}, "description": {"type": "string"},
            "wants": {"type": "string"}, "secret": {"type": "string"}, "voice": {"type": "string"},
            "location": {"type": "string"}}, "required": ["name", "page", "description", "wants", "secret", "voice", "location"]}},
        "encounters": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
            "location": {"type": "string"}, "page": {"type": "integer"}, "tactics": {"type": "string"},
            "monsters": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
                "name": {"type": "string"}, "count": {"type": "integer"}}, "required": ["name", "count"]}}},
            "required": ["location", "page", "tactics", "monsters"]}},
        "secrets": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
            "text": {"type": "string"}, "page": {"type": "integer"}, "location": {"type": "string"}},
            "required": ["text", "page", "location"]}},
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
            "name": {"type": "string"}, "page": {"type": "integer"}, "location": {"type": "string"},
            "description": {"type": "string"}}, "required": ["name", "page", "location", "description"]}},
        "hooks": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {
            "title": {"type": "string"}, "page": {"type": "integer"}, "text": {"type": "string"}},
            "required": ["title", "page", "text"]}},
    },
    "required": ["npcs", "encounters", "secrets", "items", "hooks"],
}

SYSTEM = """You turn a chapter of a tabletop RPG adventure into structured prep notes for the Dungeon Master.
Extract only what the text states; never invent. Page numbers come from the [page N] markers.
- npcs: named characters (not generic monsters). wants/secret/voice: from the text, or "" if not stated.
- encounters: places where a fight is likely, with the monsters and counts named, and tactics if given.
- secrets: hidden doors, hidden truths, things the players don't know yet.
- items: notable treasure and magic items.
- hooks: reasons for the party to get involved.
Use the location names exactly as the headings in the text."""


def chapter_text(lines: list[Line], first: int, last: int) -> str:
    out, page = [], None
    for ln in lines:
        if first <= ln.page <= last:
            if ln.page != page:
                out.append(f"\n[page {ln.page}]")
                page = ln.page
            out.append(ln.text)
    return "\n".join(out)


async def enrich(cp: "Copilot", lines: list[Line], nodes: list[Node], progress, client=None) -> int:
    import anthropic

    from ..config import env
    client = client or anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=300, max_retries=2)
    model = cp.settings()["llm_heavy_model"]
    chapters = [(i, n) for i, n in enumerate(nodes) if n.kind == "chapter"]
    added = 0
    for k, (ci, ch) in enumerate(chapters):
        last = max([n.page_end for n in nodes if _under(nodes, nodes.index(n), ci)] + [ch.page_end])
        text = chapter_text(lines, ch.page_start, last)
        if len(text) < 200:
            continue
        progress(0.75 + 0.2 * k / max(1, len(chapters)), f"Reading “{ch.title}” with Claude")
        async with client.messages.stream(
                model=model, max_tokens=16000, system=SYSTEM,
                messages=[{"role": "user", "content": f"<chapter title=\"{ch.title}\">\n{text}\n</chapter>"}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}}) as stream:
            msg = await stream.get_final_message()
        cp.record_llm_usage(model, msg.usage, "adventure")
        if msg.stop_reason == "refusal":
            continue
        data = json.loads(next(b.text for b in msg.content if b.type == "text"))
        added += merge(nodes, ci, data)
    return added


def _under(nodes: list[Node], i: int, ancestor: int) -> bool:
    p = nodes[i].parent
    while p is not None:
        if p == ancestor:
            return True
        p = nodes[p].parent
    return False


def _find_location(nodes: list[Node], name: str, chapter: int) -> int:
    low = (name or "").lower()
    for i, n in enumerate(nodes):
        if n.kind in ("room", "section") and low and (low in n.title.lower() or n.title.lower().split(". ", 1)[-1] in low):
            return i
    return chapter


def merge(nodes: list[Node], chapter: int, data: dict) -> int:
    added = 0
    have = {(n.kind, n.title.lower()) for n in nodes}
    for npc in data.get("npcs", []):
        if ("npc", npc["name"].lower()) in have:
            n = next(x for x in nodes if x.kind == "npc" and x.title.lower() == npc["name"].lower())
            n.data.update({k: v for k, v in npc.items() if k in ("wants", "secret", "voice") and v})
            continue
        nodes.append(Node("npc", npc["name"], npc["description"], npc["page"], npc["page"],
                          _find_location(nodes, npc.get("location", ""), chapter),
                          {k: v for k, v in npc.items() if k in ("wants", "secret", "voice", "description") and v} | {"source": "llm"}))
        added += 1
    for e in data.get("encounters", []):
        i = _find_location(nodes, e["location"], chapter)
        n = nodes[i]
        n.data["encounter"] = True
        if e.get("tactics"):
            n.data["tactics"] = e["tactics"]
        known = {m["name"].lower() for m in n.data.get("monsters", [])}
        for m in e.get("monsters", []):
            if m["name"].lower() not in known:
                n.data.setdefault("monsters", []).append({"name": m["name"], "count": m.get("count", 1), "source": "llm", "ref": m["name"]})
    for sct in data.get("secrets", []):
        if not any(n.kind == "secret" and sct["text"][:40] in n.body for n in nodes):
            nodes.append(Node("secret", "Secret", sct["text"], sct["page"], sct["page"],
                              _find_location(nodes, sct.get("location", ""), chapter), {"source": "llm"}))
            added += 1
    for it in data.get("items", []):
        if ("item", it["name"].lower()) not in have:
            nodes.append(Node("item", it["name"], it.get("description", ""), it["page"], it["page"],
                              _find_location(nodes, it.get("location", ""), chapter), {"source": "llm"}))
            added += 1
    for h in data.get("hooks", []):
        if not any(n.kind == "hook" and n.title.lower() == h["title"].lower() for n in nodes):
            nodes.append(Node("hook", h["title"], h["text"], h["page"], h["page"], chapter, {"source": "llm"}))
            added += 1
    return added

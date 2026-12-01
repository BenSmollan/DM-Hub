"""Adventure PDF → structured outline (chapters, sections, rooms, encounters, NPCs, items, secrets,
read-aloud text, hooks, treasure, stat blocks, maps), every node linked to its source page.

Offline pass (always): layout analysis with pdfplumber — font sizes give the heading hierarchy, shaded
boxes give read-aloud text, large images are map candidates, "Armor Class/Hit Points" runs are stat blocks.
Optional Claude pass (heavy model): fills in NPCs, secrets, hooks and encounter details per chapter.
The DM reviews and corrects everything afterwards (edits are undoable events).
"""
from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import srd
from ..listener.numbers import normalize_numbers

Progress = Callable[[float, str], None]


@dataclass
class Line:
    page: int
    top: float
    x0: float
    text: str
    size: float
    bold: bool
    italic: bool
    boxed: bool = False


@dataclass
class Node:
    kind: str                     # chapter|section|room|read_aloud|statblock|npc|item|secret|hook|treasure|map|text
    title: str
    body: str = ""
    page_start: int = 1
    page_end: int = 1
    parent: int | None = None     # index into the node list
    data: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Page extraction
# ---------------------------------------------------------------------------
def _filled(r: dict) -> bool:
    c = r.get("non_stroking_color")
    if not r.get("fill") or c is None:
        return False
    vals = c if isinstance(c, (list, tuple)) else [c]
    try:
        vals = [float(v) for v in vals]
    except (TypeError, ValueError):
        return True
    if len(vals) == 4:  # CMYK: anything but pure white
        return any(v > 0.02 for v in vals)
    return any(v < 0.97 for v in vals)


def extract_pages(path: Path, image_dir: Path, progress: Progress) -> tuple[list[Line], list[dict], int]:
    import pdfplumber
    lines: list[Line] = []
    maps: list[dict] = []
    image_dir.mkdir(parents=True, exist_ok=True)
    with pdfplumber.open(str(path)) as pdf:
        n = len(pdf.pages)
        for pno, page in enumerate(pdf.pages, start=1):
            progress(0.05 + 0.55 * pno / n, f"Reading page {pno}/{n}")
            area = page.width * page.height
            boxes = [(r["x0"], r["top"], r["x1"], r["bottom"]) for r in page.rects
                     if _filled(r) and (r["x1"] - r["x0"]) * (r["bottom"] - r["top"]) > area * 0.02]
            words = page.extract_words(extra_attrs=["size", "fontname"], keep_blank_chars=False, use_text_flow=True)
            rows: dict[int, list[dict]] = {}
            for w in words:
                rows.setdefault(round(w["top"] / 2.5), []).append(w)
            for _, ws in sorted(rows.items()):
                ws.sort(key=lambda w: w["x0"])
                # split a visual row into columns where there is a wide gap
                groups, cur = [], [ws[0]]
                for w in ws[1:]:
                    if w["x0"] - cur[-1]["x1"] > 40:
                        groups.append(cur)
                        cur = [w]
                    else:
                        cur.append(w)
                groups.append(cur)
                for g in groups:
                    text = " ".join(w["text"] for w in g).strip()
                    if not text:
                        continue
                    size = max(w["size"] for w in g)
                    font = g[0]["fontname"].lower()
                    cx, cy = (g[0]["x0"] + g[-1]["x1"]) / 2, g[0]["top"] + 2
                    lines.append(Line(pno, g[0]["top"], g[0]["x0"], text, round(size, 1),
                                      "bold" in font or "black" in font or "heavy" in font,
                                      "italic" in font or "oblique" in font,
                                      any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes)))
            for im in page.images:
                w, h = im["x1"] - im["x0"], im["bottom"] - im["top"]
                if w * h > area * 0.25:
                    fn = image_dir / f"page{pno}_{len(maps)}.png"
                    try:
                        bbox = (max(0, im["x0"]), max(0, im["top"]), min(page.width, im["x1"]), min(page.height, im["bottom"]))
                        page.crop(bbox).to_image(resolution=110).original.save(fn)
                        maps.append({"page": pno, "file": fn.name, "bbox": bbox, "width": w, "height": h})
                    except Exception:
                        pass
    return lines, maps, n


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------
ROOM_RE = re.compile(r"^(?:(?:area|room|location)\s+)?([A-Z]?\d{1,3}[a-z]?)[.:)]\s+(\S.{1,60})$", re.I)
AREA_RE = re.compile(r"^(?:area|room)\s+([A-Z]?\d{1,3}[a-z]?)\b[.:]?\s*(.*)$", re.I)
SB_START = re.compile(r"^armou?r class\s+\d+", re.I)
NPC_RE = re.compile(r"\b([A-Z][a-z'’]+(?:\s+(?:[A-Z][a-z'’]+|of|the|von|van|de)){0,3}),\s+((?:a|an|the)\s+[A-Za-z][^,.;]{3,60}?)(?:[,.;]|\s+who\b)")
NOT_NPC = {"Chapter", "Area", "Room", "Treasure", "Development", "Hit", "Armor", "The", "When", "If", "This", "Each"}


def build_outline(lines: list[Line], maps: list[dict], version: str, progress: Progress) -> list[Node]:
    progress(0.62, "Finding chapters, rooms and read-aloud text")
    if not lines:
        return []
    body = Counter(round(ln.size) for ln in lines if len(ln.text) > 30).most_common(1)
    body_size = body[0][0] if body else statistics.median(ln.size for ln in lines)
    head_sizes = sorted({round(ln.size) for ln in lines if ln.size >= body_size + 1.5}, reverse=True)
    # title page = the single largest size; H1..H3 below that
    title_size = head_sizes[0] if head_sizes and sum(1 for ln in lines if round(ln.size) == head_sizes[0]) <= 2 and len(head_sizes) > 1 else None
    levels = [s for s in head_sizes if s != title_size][:3]

    nodes: list[Node] = []
    stack: dict[int, int] = {}      # heading level -> node index
    current: int | None = None
    paragraph: list[str] = []
    para_page = 1
    in_box: int | None = None       # node index of open read-aloud
    sb: int | None = None           # node index of open stat block

    def flush():
        nonlocal paragraph
        if paragraph and current is not None:
            text = _join(paragraph)
            n = nodes[current]
            n.body = (n.body + "\n\n" + text).strip() if n.body else text
            n.page_end = max(n.page_end, para_page)
            _paragraph_children(nodes, current, text, para_page)
        paragraph = []

    def open_node(kind, title, level, page):
        nonlocal current
        flush()
        parent = None
        for lv in sorted(stack, reverse=True):
            if lv < level:
                parent = stack[lv]
                break
        nodes.append(Node(kind, title, page_start=page, page_end=page, parent=parent))
        idx = len(nodes) - 1
        stack[level] = idx
        for lv in [x for x in stack if x > level]:
            del stack[lv]
        current = idx
        nonlocal lines_since_heading
        lines_since_heading = 0
        return idx

    prev_title_line = None
    prev_line_text, prev_line_bold = "", False
    lines_since_heading = 99
    prev_top, prev_page = None, None
    for ln in lines:
        lines_since_heading += 1
        # a vertical gap means a new paragraph
        if prev_page == ln.page and prev_top is not None and ln.top - prev_top > ln.size * 1.75 and paragraph:
            flush()
        prev_top, prev_page = ln.top, ln.page
        t = ln.text.strip()
        if re.fullmatch(r"\d{1,3}", t):  # page numbers
            continue
        size = round(ln.size)
        if title_size and size == title_size:
            flush()
            prev_title_line = t
            continue
        # stat block: "Name" (bold) followed by "Armor Class N"
        if SB_START.match(t):
            if current is not None and nodes[current].kind in ("room", "section") and lines_since_heading <= 2 \
                    and not nodes[current].body:
                # "Drowned Acolyte" / "Medium undead…" / "Armor Class 12": the heading was the creature's name
                sbn = nodes[current]
                type_line = " ".join(paragraph)
                paragraph = []
                sbn.kind, sbn.data = "statblock", {"lines": ([type_line] if type_line else []) + [t]}
                sb = current
                current = sbn.parent
            else:
                title = prev_line_text if prev_line_bold else "Stat block"
                if paragraph and paragraph[-1] == title:
                    paragraph.pop()
                flush()
                nodes.append(Node("statblock", title, page_start=ln.page, page_end=ln.page,
                                  parent=current, data={"lines": [t]}))
                sb = len(nodes) - 1
            prev_line_text, prev_line_bold = t, ln.bold
            continue
        if sb is not None:
            if (size in levels) or (ln.bold and ROOM_RE.match(t)) or len(nodes[sb].data["lines"]) > 60:
                _finish_statblock(nodes[sb])
                sb = None
            else:
                nodes[sb].data["lines"].append(t)
                nodes[sb].page_end = ln.page
                prev_line_text, prev_line_bold = t, ln.bold
                continue
        if size in levels:
            lvl = levels.index(size) + 1
            kind = "chapter" if lvl == 1 else "section" if lvl == 2 else "room"
            if ROOM_RE.match(t) or AREA_RE.match(t):
                kind = "room"
            open_node(kind, t, lvl, ln.page)
            in_box = None
        elif ln.bold and (ROOM_RE.match(t) or AREA_RE.match(t)) and len(t) < 70:
            open_node("room", t, len(levels) + 1, ln.page)
            in_box = None
        elif ln.boxed:
            if in_box is None:
                flush()
                nodes.append(Node("read_aloud", "Read aloud", page_start=ln.page, page_end=ln.page, parent=current))
                in_box = len(nodes) - 1
            nodes[in_box].body = _join([nodes[in_box].body, t]) if nodes[in_box].body else t
            nodes[in_box].page_end = ln.page
        else:
            in_box = None
            if current is None:
                nodes.append(Node("chapter", prev_title_line or "Introduction", page_start=ln.page, page_end=ln.page))
                current = len(nodes) - 1
                stack[1] = current
            if not paragraph:
                para_page = ln.page
            paragraph.append(t)
            if t.endswith((".", "!", "?", ":")) and len(t) < 0.6 * max(60, len(paragraph[0])):
                flush()
        prev_line_text, prev_line_bold = t, ln.bold
    if sb is not None:
        _finish_statblock(nodes[sb])
    flush()

    for m in maps:
        parent = max((i for i, n in enumerate(nodes) if n.kind in ("chapter", "section") and n.page_start <= m["page"]),
                     default=None)
        nodes.append(Node("map", f"Map (page {m['page']})", page_start=m["page"], page_end=m["page"], parent=parent, data=m))

    progress(0.7, "Linking monsters, items and areas")
    _link_monsters(nodes, version)
    _link_areas(nodes)
    return nodes


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if not p:
            continue
        if out.endswith("-") and p[:1].islower():
            out = out[:-1] + p
        else:
            out = (out + " " + p).strip()
    return out


def _paragraph_children(nodes: list[Node], parent: int, text: str, page: int) -> None:
    head = text[:40].lower()
    if head.startswith("treasure"):
        nodes.append(Node("treasure", "Treasure", text, page, page, parent))
    elif head.startswith(("secret", "hidden")) or re.search(r"\bsecret (?:door|passage|compartment)\b", text, re.I):
        nodes.append(Node("secret", "Secret", text, page, page, parent))
    elif head.startswith(("adventure hook", "hook", "rumor", "rumour")) or nodes[parent].title.lower().startswith(("adventure hook", "hooks")):
        nodes.append(Node("hook", text.split(".")[0][:80], text, page, page, parent))
    for m in NPC_RE.finditer(text):
        name, desc = m.group(1).strip(), m.group(2).strip()
        if name.split()[0] in NOT_NPC or len(name) < 3 or any(n.kind == "npc" and n.title == name for n in nodes):
            continue
        nodes.append(Node("npc", name, f"{name}, {desc}.", page, page, parent, {"description": desc}))
        if (name.split()[0] in ("The", "A", "An")) or any(w in desc.lower() for w in ("town", "city", "village", "chapel", "room")):
            nodes.pop()  # "Saltmere, a grey town" is a place, not a person


def _finish_statblock(n: Node) -> None:
    txt = "\n".join(n.data.pop("lines", []))
    n.body = txt
    g = lambda p: (re.search(p, txt, re.I | re.M) or [None, None])[1]  # noqa: E731
    sb = {"name": n.title, "ac": int(g(r"armou?r class\s+(\d+)") or 10), "hp": int(g(r"hit points\s+(\d+)") or 1),
          "hit_dice": g(r"hit points\s+\d+\s*\(([^)]+)\)") or "", "speed": g(r"speed\s+([^\n]+)") or "",
          "cr": g(r"challenge\s+([\d/]+)") or "0", "xp": int((g(r"challenge\s+[\d/]+\s*\(([\d,]+)\s*xp") or "0").replace(",", ""))}
    abil = re.search(r"STR\s+DEX\s+CON\s+INT\s+WIS\s+CHA\s*\n?\s*((?:\d+\s*\([+-−–]?\d+\)\s*){6})", txt)
    if abil:
        nums = re.findall(r"(\d+)\s*\(", abil.group(1))
        sb["abilities"] = dict(zip(["str", "dex", "con", "int", "wis", "cha"], map(int, nums)))
    actions = []
    for m in re.finditer(r"^([A-Z][A-Za-z' ()\-/0-9]{2,40})\.\s+(.+)$", txt, re.M):
        if not re.match(r"(Armor|Hit Points|Speed|Challenge|Senses|Languages|Skills|Saving)", m.group(1)):
            actions.append({"name": m.group(1).strip(), "desc": m.group(2).strip()})
    sb["actions"] = actions
    n.data = {"statblock": sb}


def _link_monsters(nodes: list[Node], version: str) -> None:
    names = {k: ("srd", v) for k, v in srd.name_index("monster", version).items() if len(k) >= 4}
    for n in nodes:
        if n.kind == "statblock":
            names[n.title.lower()] = ("adventure", n.title)
    alts = sorted(names, key=len, reverse=True)
    if not alts:
        return
    pat = re.compile(r"\b(?:(\d+|a|an|the|one|two|three|four|five|six|seven|eight|nine|ten)\s+)?(" +
                     "|".join(re.escape(a) for a in alts) + r")(?:e?s)?\b", re.I)
    for n in nodes:
        if n.kind not in ("room", "section", "chapter") or not n.body:
            continue
        found: dict[str, dict] = {}
        for m in pat.finditer(normalize_numbers(n.body)):
            key = m.group(2).lower()
            cnt = m.group(1)
            src, ref = names[key]
            if src == "srd" and not cnt:   # "guards the door" is a verb, "two guards" is a monster
                continue
            count = int(cnt) if cnt and cnt.isdigit() else 1
            prev = found.get(key)
            if not prev or count > prev["count"]:
                found[key] = {"name": m.group(2).title() if src == "srd" else ref, "count": count, "source": src, "ref": ref}
        if found:
            n.data["monsters"] = list(found.values())
            if n.kind == "room" or re.search(r"\b(attack|ambush|lurk|hostile|fight|guard)", n.body, re.I):
                n.data["encounter"] = True


def _link_areas(nodes: list[Node]) -> None:
    """'leads to area 3' → links between rooms, for the 'what's likely next' view."""
    ids = {}
    for i, n in enumerate(nodes):
        if n.kind == "room":
            m = ROOM_RE.match(n.title) or AREA_RE.match(n.title)
            if m:
                ids[m.group(1).upper()] = i
    for i, n in enumerate(nodes):
        if n.kind != "room" or not n.body:
            continue
        refs = re.findall(r"\b(?:area|room)s?\s+([A-Z]?\d{1,3}[a-z]?)", n.body, re.I)
        links = sorted({ids[r.upper()] for r in refs if r.upper() in ids and ids[r.upper()] != i})
        if links:
            n.data["links"] = links


def names_for_vocab(nodes: list[Node]) -> list[tuple[str, str]]:
    out = []
    for n in nodes:
        if n.kind == "npc":
            out.append((n.title, "npc"))
        elif n.kind == "statblock":
            out.append((n.title, "monster"))
        elif n.kind in ("chapter", "section", "room"):
            title = re.sub(r"^(?:chapter\s+\d+[:.]?\s*|(?:area|room)?\s*[A-Z]?\d{1,3}[a-z]?[.:)]\s*)", "", n.title, flags=re.I).strip()
            if 3 <= len(title) <= 40 and title[:1].isupper() and not re.match(
                    r"(appendix|adventure hooks?|hooks|introduction|background|creatures|running|conclusion|credits)", title, re.I):
                out.append((title, "place"))
        for m in n.data.get("monsters", []):
            out.append((m["name"], "monster"))
    seen, uniq = set(), []
    for t, c in out:
        if t.lower() not in seen:
            seen.add(t.lower())
            uniq.append((t, c))
    return uniq

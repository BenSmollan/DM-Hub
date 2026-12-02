"""Adventure PDF → structured outline (chapters, sections, rooms, encounters, NPCs, items, secrets,
read-aloud text, hooks, treasure, stat blocks, maps), every node linked to its source page.

Offline pass (always): layout analysis with pdfplumber — font sizes give the heading hierarchy, shaded
boxes give read-aloud text, large images are map candidates, "Armor Class/Hit Points" runs are stat blocks.
Optional Claude pass (heavy model): fills in NPCs, secrets, hooks and encounter details per chapter.
The DM reviews and corrects everything afterwards (edits are undoable events).
"""
from __future__ import annotations

import logging
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import srd
from ..listener.numbers import normalize_numbers

Progress = Callable[[float, str], None]
log = logging.getLogger(__name__)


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


def _union(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


# --- where things really are on the page -----------------------------------------------------------------
# Design tools (Canva, InDesign, Affinity) nest pictures inside groups with their own coordinate systems and
# crop them with clipping masks, so an image's own size says little about what you see. We walk the object
# tree, carry each group's transform down, and intersect every clip on the way: what's left is the visible box.
def _m_mul(m1, m2):
    a, b, c, d, e, f = m1
    A, B, C, D, E, F = m2
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)


def _m_box(m, box):
    a, b, c, d, e, f = m
    pts = [(a * x + c * y + e, b * x + d * y + f) for x in (box[0], box[2]) for y in (box[1], box[3])]
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _intersect(a, b):
    if a is None or b is None:
        return a if b is None else b
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return r if r[2] > r[0] and r[3] > r[1] else None


def _clip_box(raw, obj):
    import ctypes
    cp = raw.FPDFPageObj_GetClipPath(obj)
    if not cp:
        return None
    box = None
    for i in range(raw.FPDFClipPath_CountPaths(cp)):
        xs, ys = [], []
        for j in range(raw.FPDFClipPath_CountPathSegments(cp, i)):
            seg = raw.FPDFClipPath_GetPathSegment(cp, i, j)
            x, y = ctypes.c_float(), ctypes.c_float()
            if raw.FPDFPathSegment_GetPoint(seg, x, y):
                xs.append(x.value)
                ys.append(y.value)
        if xs:
            b = (min(xs), min(ys), max(xs), max(ys))
            box = b if box is None else (_intersect(box, b) or (0, 0, 0, 0))
    return box


def _bounds(raw, obj):
    import ctypes
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    if not raw.FPDFPageObj_GetBounds(obj, l, b, r, t):
        return None
    return (l.value, b.value, r.value, t.value)


def _opaque_fraction(pdfium, raw, doc, page, obj) -> float:
    """Share of the picture that isn't see-through: cut-out portraits are mostly transparent around the
    figure, maps are solid rectangles (maybe with rounded corners)."""
    try:
        bm = raw.FPDFImageObj_GetRenderedBitmap(doc.raw, page.raw, obj)
        if not bm:
            return 1.0
        im = pdfium.PdfBitmap.from_raw(bm).to_pil()
        if im.mode != "RGBA":
            return 1.0
        im.thumbnail((160, 160))
        hist = im.getchannel("A").histogram()
        return sum(hist[128:]) / max(1, sum(hist))
    except Exception:
        return 1.0


def _opacity(path: Path, wanted: list[tuple[int, tuple]]) -> dict[tuple[int, tuple], float]:
    """Opaque share for a few chosen images, found again by (page, position in the object tree)."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    out = {}
    doc = pdfium.PdfDocument(str(path))
    try:
        for pno, at in wanted:
            page = doc[pno - 1]
            o = raw.FPDFPage_GetObject(page.raw, at[0])
            for k in at[1:]:
                o = raw.FPDFFormObj_GetObject(o, k)
            out[(pno, at)] = _opaque_fraction(pdfium, raw, doc, page, o) if o else 1.0
    finally:
        doc.close()
    return out


def _inventory(path: Path) -> list[dict]:
    """Per page: every image's visible box (top-left origin, like pdfplumber), its pixel size, how much of it
    is opaque, and the drawn-path boxes (for vector maps)."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    doc = pdfium.PdfDocument(str(path))
    out = []
    try:
        for i in range(len(doc)):
            page = doc[i]
            w, h = page.get_size()
            imgs, paths = [], []

            def walk(objs, m, clip, depth=0, at=()):
                for idx, o in enumerate(objs):
                    typ = raw.FPDFPageObj_GetType(o)
                    cb = _clip_box(raw, o)
                    c = clip if cb is None else _intersect(_m_box(m, cb), clip)
                    if c is None:
                        continue
                    if typ == raw.FPDF_PAGEOBJ_FORM and depth < 12:
                        fm = raw.FS_MATRIX()
                        raw.FPDFPageObj_GetMatrix(o, fm)
                        walk([raw.FPDFFormObj_GetObject(o, k) for k in range(raw.FPDFFormObj_CountObjects(o))],
                             _m_mul((fm.a, fm.b, fm.c, fm.d, fm.e, fm.f), m), c, depth + 1, at + (idx,))
                        continue
                    if typ not in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH):
                        continue
                    bb = _bounds(raw, o)
                    vis = _intersect(_m_box(m, bb), c) if bb else None
                    if vis is None or vis[2] - vis[0] <= 1 or vis[3] - vis[1] <= 1:
                        continue
                    box = (vis[0], h - vis[3], vis[2], h - vis[1])
                    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
                    if typ == raw.FPDF_PAGEOBJ_IMAGE:
                        import ctypes
                        pw, ph = ctypes.c_uint(), ctypes.c_uint()
                        raw.FPDFImageObj_GetImagePixelSize(o, pw, ph)
                        imgs.append({"bbox": box, "px": (pw.value, ph.value), "frac": frac, "at": at + (idx,)})
                    elif frac < 0.85:                                   # ignore page-sized frames
                        paths.append(box)

            walk([raw.FPDFPage_GetObject(page.raw, k) for k in range(raw.FPDFPage_CountObjects(page.raw))],
                 (1, 0, 0, 1, 0, 0), (0, 0, w, h))
            out.append({"w": w, "h": h, "imgs": imgs, "paths": paths})
    finally:
        doc.close()
    return out


def _render_crop(path: Path, pno: int, bbox, out: Path, px_width: int = 0) -> None:
    """Render just this part of the page (so printed labels on top of a map come along), sharp enough to read."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[pno - 1]
        w, h = page.get_size()
        pad = 1
        l, t, r, b = max(0, bbox[0] - pad), max(0, bbox[1] - pad), min(w, bbox[2] + pad), min(h, bbox[3] + pad)
        scale = min(8.0, max(2.5, 1.2 * px_width / max(1, r - l)))
        scale = min(scale, 3000 / max(1, r - l), 3000 / max(1, b - t))
        img = page.render(scale=scale, crop=(l, h - b, w - r, t)).to_pil()
        img.save(out)
    finally:
        doc.close()


def _order_columns(rows: list[dict], width: float) -> list[dict]:
    """Reading order for one- or two-column pages: bands split by full-width lines, left column then right."""
    mid = width / 2
    body = [r for r in rows if len(r["text"]) > 3]
    left = sum(1 for r in body if r["x1"] < mid + 10)
    right = sum(1 for r in body if r["x0"] > mid - 10)
    if not body or left < 0.2 * len(body) or right < 0.2 * len(body):
        return sorted(rows, key=lambda r: (round(r["top"]), r["x0"]))
    out, band = [], []

    def flush():
        out.extend(sorted([r for r in band if r["x0"] < mid - 10], key=lambda r: r["top"]))
        out.extend(sorted([r for r in band if r["x0"] >= mid - 10], key=lambda r: r["top"]))
        band.clear()
    for r in sorted(rows, key=lambda r: (r["top"], r["x0"])):
        if r["x0"] < mid - 20 and r["x1"] > mid + 20:            # spans both columns: chapter title, wide box…
            flush()
            out.append(r)
        else:
            band.append(r)
    flush()
    return out


def _read_page_range(path: str, first: int, last: int) -> list[list[dict]]:
    """Text rows (with size, font, boxed, edge) for pages first..last (1-based, inclusive). Module-level so worker
    processes can run it: the PDF parser is pure Python and single-threaded, so long books read in parallel."""
    import pdfplumber
    out: list[list[dict]] = []
    with pdfplumber.open(path) as pdf:
        for pno in range(first, last + 1):
            page = pdf.pages[pno - 1]
            area = page.width * page.height
            boxes = [(r["x0"], r["top"], r["x1"], r["bottom"]) for r in page.rects
                     if _filled(r) and 0.02 * area < (r["x1"] - r["x0"]) * (r["bottom"] - r["top"]) < 0.6 * area]
            # a big panel holding smaller boxes is page decoration, not a read-aloud box
            boxes = [b for b in boxes if not any(o != b and b[0] - 1 <= o[0] and b[1] - 1 <= o[1] and o[2] <= b[2] + 1
                                                 and o[3] <= b[3] + 1 and (o[2] - o[0]) * (o[3] - o[1]) < 0.9 * (b[2] - b[0]) * (b[3] - b[1])
                                                 for o in boxes)]
            words = page.extract_words(extra_attrs=["size", "fontname"], keep_blank_chars=False, use_text_flow=False)
            rowmap: dict[int, list[dict]] = {}
            for w in words:
                rowmap.setdefault(round(w["top"] / 2.5), []).append(w)
            rows = []
            for _, ws in sorted(rowmap.items()):
                ws.sort(key=lambda w: w["x0"])
                groups, cur = [], [ws[0]]
                for w in ws[1:]:
                    if w["x0"] - cur[-1]["x1"] > 18:              # a column gutter
                        groups.append(cur)
                        cur = [w]
                    else:
                        cur.append(w)
                groups.append(cur)
                for g in groups:
                    text = " ".join(w["text"] for w in g).strip()
                    if not text:
                        continue
                    font = g[0]["fontname"].lower()
                    cx, cy = (g[0]["x0"] + g[-1]["x1"]) / 2, g[0]["top"] + 2
                    rows.append({"page": pno, "top": g[0]["top"], "x0": g[0]["x0"], "x1": g[-1]["x1"], "text": text,
                                 "size": round(max(w["size"] for w in g), 1), "font": font,
                                 "bold": any(k in font for k in ("bold", "black", "heavy", "semibold")),
                                 "italic": "italic" in font or "oblique" in font,
                                 "boxed": any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes),
                                 "edge": g[0]["top"] < page.height * 0.07 or g[0]["top"] > page.height * 0.93})
            out.append(_order_columns(rows, page.width))
    return out


def _read_all_pages(path: Path, n: int, progress: Progress) -> list[list[dict]]:
    import os
    workers = min(6, (os.cpu_count() or 1) - 1)
    if n < 24 or workers < 2:
        out = []
        for a in range(1, n + 1, 4):
            out += _read_page_range(str(path), a, min(n, a + 3))
            progress(0.06 + 0.5 * min(n, a + 3) / n, f"Reading page {min(n, a + 3)}/{n}")
        return out
    import concurrent.futures as cf
    import multiprocessing as mp
    size = max(4, -(-n // (workers * 3)))                 # small chunks keep the progress bar moving
    chunks = [(a, min(n, a + size - 1)) for a in range(1, n + 1, size)]
    results: dict[int, list[list[dict]]] = {}
    try:
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
            futs = {ex.submit(_read_page_range, str(path), a, b): a for a, b in chunks}
            for f in cf.as_completed(futs):
                results[futs[f]] = f.result()
                done = sum(len(v) for v in results.values())
                progress(0.06 + 0.5 * done / n, f"Reading pages ({done}/{n})")
    except Exception as e:                                # no worker processes here: read in this one
        log.warning("parallel page reading unavailable (%s); reading pages one by one", e)
        return _read_page_range(str(path), 1, n)
    return [pg for a, _ in chunks for pg in results[a]]


def extract_pages(path: Path, image_dir: Path, progress: Progress) -> tuple[list[Line], list[dict], int]:
    image_dir.mkdir(parents=True, exist_ok=True)
    progress(0.04, "Looking for maps and illustrations")
    inv = _inventory(path)
    n = len(inv)
    # Backgrounds: a full-page image whose pixel size repeats across many pages (parchment, borders)
    big = Counter(im["px"] for pg in inv for im in pg["imgs"] if im["frac"] >= 0.5)
    bg_px = {px for px, c in big.items() if c >= max(3, 0.3 * n)}

    raw_pages = _read_all_pages(path, n, progress)

    # Running headers/footers: short edge lines that repeat (digits ignored) on many pages
    norm = lambda t: re.sub(r"\d+", "#", t.lower()).strip()  # noqa: E731
    edge_counts = Counter(norm(r["text"]) for rows in raw_pages for r in rows if r["edge"])
    furniture = {t for t, c in edge_counts.items() if c >= max(2, 0.25 * n)}
    lines: list[Line] = []
    for rows in raw_pages:
        for r in rows:
            if r["edge"] and (norm(r["text"]) in furniture or re.fullmatch(r"[#\s|•·-]*(?:page\s*)?#?", norm(r["text"]))):
                continue
            lines.append(Line(r["page"], r["top"], r["x0"], r["text"], r["size"], r["bold"], r["italic"], r["boxed"]))

    progress(0.58, "Cutting out maps")
    maps = _find_maps(path, inv, raw_pages, bg_px, image_dir)
    return lines, maps, n


def _text_inside(rows: list[dict], box) -> tuple[int, int, float]:
    """(characters, longest line, share of the area covered by text) printed inside a box: maps carry a few
    short labels, panels and backgrounds carry prose or tables."""
    chars, longest, ink = 0, 0, 0.0
    for r in rows:
        cx, cy = (r["x0"] + r["x1"]) / 2, r["top"] + 3
        if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
            chars += len(r["text"])
            longest = max(longest, len(r["text"]))
            ink += (r["x1"] - r["x0"]) * r["size"] * 1.2
    area = max(1.0, (box[2] - box[0]) * (box[3] - box[1]))
    return chars, longest, ink / area


def _merge_tiles(cands: list[dict]) -> list[dict]:
    """Some books slice one map into strips or tiles; glue pieces that touch edge to edge."""
    out = [dict(c) for c in cands]
    merged = True
    while merged:
        merged = False
        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                a, b = out[i]["bbox"], out[j]["bbox"]
                same_cols = abs(a[0] - b[0]) < 3 and abs(a[2] - b[2]) < 3 and min(abs(a[3] - b[1]), abs(b[3] - a[1])) < 3
                same_rows = abs(a[1] - b[1]) < 3 and abs(a[3] - b[3]) < 3 and min(abs(a[2] - b[0]), abs(b[2] - a[0])) < 3
                if same_cols or same_rows:
                    out[i] = {**out[i], "bbox": _union([a, b]), "px": (max(out[i]["px"][0], out[j]["px"][0]),
                                                                       max(out[i]["px"][1], out[j]["px"][1]))}
                    del out[j]
                    merged = True
                    break
            if merged:
                break
    return out


def _find_maps(path: Path, inv: list[dict], raw_pages: list[list[dict]], bg_px: set, image_dir: Path) -> list[dict]:
    """Every picture that could be a map, cut out on its own (several per page if need be).
    Skipped: backgrounds and text panels (prose printed over them), small icons and avatars, cut-out character
    art (mostly transparent). Claude, when available, then confirms each one and reads its labels."""
    maps = []
    for pno, pg in enumerate(inv, start=1):
        rows = raw_pages[pno - 1]
        W, H = pg["w"], pg["h"]
        cands = []
        for im in pg["imgs"]:
            x0, y0, x1, y1 = im["bbox"]
            if im["px"] in bg_px or im["frac"] < 0.025 or min(x1 - x0, y1 - y0) < 90:
                continue                                     # icons, avatars, decorative strips
            if min(im["px"]) and min(im["px"]) < 120:
                continue
            chars, longest, ink = _text_inside(rows, im["bbox"])
            page_chars = sum(len(r["text"]) for r in rows)
            if chars > 260 or longest > 55 or ink > 0.08:
                continue                                     # a background or a panel with prose/tables on it
            if im["frac"] > 0.85 and page_chars - chars > 600:
                continue                                     # a full-page backdrop behind the page's text
            w_, h_ = x1 - x0, y1 - y0
            if max(w_, h_) / max(1, min(w_, h_)) > 3.2:
                continue                                     # a banner or divider strip
            if any(_iou(im["bbox"], c["bbox"]) > 0.85 for c in cands):
                continue                                     # the same picture placed twice
            cands.append({"bbox": im["bbox"], "px": im["px"], "kind": "image", "labels": chars, "at": im["at"]})
        if cands:                                            # cut-out character art is mostly see-through
            op = _opacity(path, [(pno, c["at"]) for c in cands])
            cands = [c for c in cands if op[(pno, c["at"])] >= 0.8]
        cands = _merge_tiles(cands)
        if not cands and len(pg["paths"]) >= 25:             # vector-drawn maps
            pb = _union(pg["paths"])
            cover = (pb[2] - pb[0]) * (pb[3] - pb[1]) / (W * H)
            if cover >= 0.2 and sum(len(r["text"]) for r in rows) < 800:
                cands.append({"bbox": pb, "px": (0, 0), "kind": "vector", "labels": 0})
        for k, c in enumerate(sorted(cands, key=lambda c: (c["bbox"][1], c["bbox"][0]))):
            if pno == 1 and len(cands) == 1 and c["bbox"][2] - c["bbox"][0] > 0.8 * W and not _caption(rows, c["bbox"]):
                continue                                     # page-1 art is the cover
            fn = image_dir / (f"map_p{pno}.png" if k == 0 else f"map_p{pno}_{k + 1}.png")
            try:
                _render_crop(path, pno, c["bbox"], fn, c["px"][0])
            except Exception as e:
                log.warning("map crop failed on page %s: %s", pno, e)
                continue
            if c["kind"] == "image" and _plain(fn):
                fn.unlink(missing_ok=True)                   # parchment, paper edges, a flat colour
                continue
            caption = _caption(rows, c["bbox"])
            b = c["bbox"]
            maps.append({"page": pno, "file": fn.name, "bbox": b, "kind": c["kind"], "caption": caption,
                         "likely": bool(caption) or c["labels"] > 0, "width": b[2] - b[0], "height": b[3] - b[1]})
    return maps


def _plain(png: Path) -> bool:
    """Almost no detail: a texture or flat fill rather than a picture."""
    from PIL import Image, ImageFilter, ImageStat
    im = Image.open(png).convert("L")
    im.thumbnail((256, 256))
    edges = ImageStat.Stat(im.filter(ImageFilter.FIND_EDGES)).mean[0]
    return ImageStat.Stat(im).stddev[0] < 14 or edges < 4


def _iou(a, b) -> float:
    i = _intersect(a, b)
    if not i:
        return 0.0
    ia = (i[2] - i[0]) * (i[3] - i[1])
    return ia / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - ia)


def _caption(rows: list[dict], box) -> str:
    """A nearby line that names the map: 'Map 2: The Sunken Chapel', or a short title right above it."""
    near = [r for r in rows if box[1] - 40 <= r["top"] <= box[3] + 25 and r["x1"] > box[0] - 10 and r["x0"] < box[2] + 10]
    for r in near:
        if re.search(r"\bmap\b", r["text"], re.I) and len(r["text"]) < 90:
            return r["text"].strip()
    return ""


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------
ROOM_RE = re.compile(r"^(?:(?:area|room|location)\s+)?([A-Z]?\d{1,3}[a-z]?)[.:)]\s+(\S.{1,60})$", re.I)
AREA_RE = re.compile(r"^(?:area|room)\s+([A-Z]?\d{1,3}[a-z]?)\b[.:]?\s*(.*)$", re.I)
SB_START = re.compile(r"^armou?r class\s+\d+", re.I)
NPC_RE = re.compile(r"\b([A-Z][a-z'’]+(?:\s+(?:[A-Z][a-z'’]+|of|the|von|van|de)){0,3}),\s+((?:a|an|the)\s+[A-Za-z][^,.;]{3,60}?)(?:[,.;]|\s+who\b)")
PERSON_RE = re.compile(r"\b(?:man|woman|men|women|boy|girl|child|elf|elven|dwarf|dwarven|halfling|gnome|human|orc|"
                       r"tiefling|dragonborn|priest(?:ess)?|merchant|guard|captain|keeper|elder|widow(?:er)?|farmer|"
                       r"innkeeper|barkeep|smith|wizard|mage|witch|knight|lord|lady|king|queen|prince(?:ss)?|noble|"
                       r"thief|bandit|hunter|soldier|sergeant|mother|father|son|daughter|brother|sister|grand\w+|"
                       r"wife|husband|friend|apprentice|scholar|sage|druid|cleric|paladin|ranger|bard|monk|old|young)\b", re.I)
PLACE_RE = re.compile(r"\b(?:town|city|village|hamlet|chapel|church|room|keep|castle|fort|forest|wood|inn|tavern|"
                      r"island|river|lake|fen|marsh|swamp|ruin|temple|shrine|tower|dungeon|cave|valley|region|kingdom|"
                      r"building|house|farm|mill|road|bridge|port|harbou?r)s?\b", re.I)
NOT_NPC = {"Chapter", "Area", "Room", "Treasure", "Development", "Hit", "Armor", "The", "When", "If", "This", "Each"}


def heading_key(page: int, text: str) -> tuple[int, str]:
    return page, re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()[:60]


GM_NOTE = re.compile(r"^(?:gm|dm)\s*note\b|^minimum player knowledge\b", re.I)


def _is_cover(lines: list[Line]) -> bool:
    page1 = [ln for ln in lines if ln.page == 1]
    return bool(page1) and len(page1) <= 12 and sum(len(ln.text) for ln in page1) < 350


def _plan_headings(lines: list[Line]) -> tuple[list[int], set[int]]:
    """Heading level per line (0 = body text) and the indexes of title lines.

    Sizes are judged against each page's own body text (designed PDFs scale pages differently), heading-like
    lines are those set clearly larger, or bold and a little larger, that read like titles rather than
    sentences; their sizes are then grouped into up to three levels."""
    by_page: dict[int, Counter] = {}
    for ln in lines:
        if len(ln.text) > 30:
            by_page.setdefault(ln.page, Counter())[round(ln.size * 2) / 2] += len(ln.text)
    overall = Counter()
    for c in by_page.values():
        overall.update(c)
    default = overall.most_common(1)[0][0] if overall else statistics.median(ln.size for ln in lines)
    body = {p: c.most_common(1)[0][0] for p, c in by_page.items()}
    ratio = [ln.size / (body.get(ln.page) or default) for ln in lines]
    cand = []
    cover = _is_cover(lines)                                 # a cover page is handled separately
    for i, ln in enumerate(lines):
        t = ln.text.strip()
        if cover and ln.page == 1:
            continue
        if not (2 <= len(t) <= 70) or not re.search(r"[A-Za-z]", t) or GM_NOTE.match(t):
            continue
        if re.match(r"^[\"“‘'(\-–—•*]", t) or re.search(r"[.,;:!?\"”’)]$", t) or re.fullmatch(r"[\d\s./-]+", t):
            continue
        if t[:1].islower() or (re.match(r"^[A-Z][A-Za-z'’ ]{0,25}:\s", t)
                               and not re.match(r"(?:chapter|part|book|act|appendix|map|area|room|level)\b", t, re.I)):
            continue                                   # a continuation, or "Martha: Hello…" dialogue
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        if nxt and nxt.page == ln.page and abs(nxt.size - ln.size) < 0.2 and nxt.bold == ln.bold \
                and nxt.text[:1].islower():
            continue                                   # a sentence that wraps onto the next line
        if ratio[i] >= 1.18 or (ln.bold and ratio[i] >= 1.08 and len(t) <= 45):
            cand.append(i)
    levels = [0] * len(lines)
    if not cand:
        return levels, set()
    # group sizes: a new group starts when the size drops by more than ~12%
    # (by printed size: which lines count as headings is judged per page, but a chapter title is set at the
    # same size on every page, so levels come from the absolute size)
    sz = {i: round(lines[i].size, 1) for i in cand}
    sizes = sorted(set(sz.values()), reverse=True)
    groups: list[list[float]] = [[sizes[0]]]
    for r in sizes[1:]:
        (groups[-1].append(r) if groups[-1][-1] / r <= 1.12 else groups.append([r]))
    group_of = {r: g for g, rs in enumerate(groups) for r in rs}
    titles: set[int] = set()
    first = [i for i in cand if group_of[sz[i]] == 0]
    shift = 0
    if len(groups) > 1 and len(first) == 1 and lines[first[0]].page == 1 and len([i for i in cand if lines[i].page == 1]) > 1:
        titles = set(first)                            # the book's title, set larger than anything else
        shift = 1
    for i in cand:
        if i not in titles:
            levels[i] = min(3, group_of[sz[i]] - shift + 1)
    return levels, titles


def build_outline(lines: list[Line], maps: list[dict], version: str, progress: Progress,
                  headings: dict[tuple[int, str], int] | None = None) -> list[Node]:
    """headings: optional {(page, normalised text): level 1-3} from Claude; overrides the font-size guess."""
    headings = headings or {}
    progress(0.62, "Finding chapters, rooms and read-aloud text")
    if not lines:
        return []
    hl, title_idx = _plan_headings(lines)
    gaps: dict[int, list[float]] = {}
    for a, b in zip(lines, lines[1:]):
        if a.page == b.page and 0 < b.top - a.top < 3 * a.size and abs(a.size - b.size) < 0.5:
            gaps.setdefault(a.page, []).append(b.top - a.top)
    step = {pg: statistics.median(g) for pg, g in gaps.items() if len(g) >= 3}
    n_levels = max(hl) if any(hl) else 0
    page1 = [ln for ln in lines if ln.page == 1]
    cover = _is_cover(lines)                       # a cover page: big title, maybe a subtitle
    title_size = round(max(ln.size for ln in page1)) if cover and page1 else None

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
    recent: list[Line] = []
    for li, ln in enumerate(lines):
        lines_since_heading += 1
        recent = (recent + [ln])[-4:]
        if cover and ln.page == 1:
            t = ln.text.strip()
            if round(ln.size) == title_size and not prev_title_line:
                prev_title_line = t
                open_node("chapter", t, 1, 1)
                nodes[-1].data["cover"] = True
            elif prev_title_line:
                paragraph.append(t)
                para_page = 1
            continue
        # a vertical gap (clearly more than this page's normal line spacing) means a new paragraph
        if prev_page == ln.page and prev_top is not None and paragraph \
                and ln.top - prev_top > max(ln.size * 1.75, step.get(ln.page, 0) * 1.3):
            flush()
        prev_top, prev_page = ln.top, ln.page
        t = ln.text.strip()
        if re.fullmatch(r"\d{1,3}", t):  # page numbers
            continue
        level = hl[li]
        if li in title_idx:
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
                named = [r for r in recent[:-1] if (r.bold or r.size > ln.size + 1) and len(r.text) < 50
                         and not SB_START.match(r.text)]
                title = named[-1].text if named else (prev_line_text if prev_line_bold else "Stat block")
                if title in paragraph:
                    paragraph.remove(title)
                if paragraph and paragraph[-1] == title:
                    paragraph.pop()
                flush()
                nodes.append(Node("statblock", title, page_start=ln.page, page_end=ln.page,
                                  parent=current, data={"lines": [t]}))
                sb = len(nodes) - 1
            prev_line_text, prev_line_bold = t, ln.bold
            continue
        if sb is not None:
            if level or (ln.bold and ROOM_RE.match(t)) or len(nodes[sb].data["lines"]) > 60:
                _finish_statblock(nodes[sb])
                sb = None
            else:
                nodes[sb].data["lines"].append(t)
                nodes[sb].page_end = ln.page
                prev_line_text, prev_line_bold = t, ln.bold
                continue
        forced = headings.get(heading_key(ln.page, t)) if headings else None
        if headings and forced is None and level and not (ROOM_RE.match(t) or AREA_RE.match(t)):
            level = 0                                # Claude says this isn't a heading (e.g. a big quote)
        if forced or level:
            lvl = forced or level
            # rooms are keyed ("1. Flooded Nave", "Area A3"); other headings are sections
            kind = "room" if (ROOM_RE.match(t) or AREA_RE.match(t)) else "chapter" if lvl == 1 else "section"
            open_node(kind, t, lvl, ln.page)
            nodes[current].data["y"] = ln.top
            in_box = None
        elif ln.bold and (ROOM_RE.match(t) or AREA_RE.match(t)) and len(t) < 70:
            open_node("room", t, n_levels + 1, ln.page)
            in_box = None
        elif ln.boxed and not GM_NOTE.match(t) and not (in_box is None and paragraph and GM_NOTE.match(paragraph[0])
                                                       and not paragraph[-1].endswith((".", "!", "?", ":"))):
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
            if GM_NOTE.match(t) and paragraph:
                flush()                              # each GM note is its own paragraph
            if not paragraph:
                para_page = ln.page
            paragraph.append(t)
            if t.endswith((".", "!", "?", ":")) and len(t) < 0.6 * max(60, len(paragraph[0])):
                flush()
        prev_line_text, prev_line_bold = t, ln.bold
    if sb is not None:
        _finish_statblock(nodes[sb])
    flush()

    for n in nodes:                                  # "Total 5-6 hrs Part 1A Part 1B": labels in a box, not prose
        if n.kind == "read_aloud" and not re.search(r"[a-z]{2}[.!?…]", n.body):
            n.kind = "text"
    _npc_profiles(nodes)
    nodes = _prune_empty(nodes)

    for m in maps:
        # the place a map belongs to: the last heading printed before it (same page above it, or earlier)
        at = (m["page"], (m.get("bbox") or (0, 0, 0, 0))[1] + 20)
        parent = max((i for i, n in enumerate(nodes) if n.kind in ("chapter", "section", "room")
                      and (n.page_start, n.data.get("y", 0)) <= at), default=None,
                     key=lambda i: (nodes[i].page_start, nodes[i].data.get("y", 0), i))
        place = re.sub(r"^(?:chapter\s+\d+[:.]?\s*|part\s+\d+[:.]?\s*)", "", nodes[parent].title, flags=re.I) if parent is not None else ""
        title = m.get("caption") or (f"{place} map" if len(place) > 2 else f"Map (page {m['page']})")
        nodes.append(Node("map", title, page_start=m["page"], page_end=m["page"], parent=parent, data=m))
    for n in nodes:
        n.data.pop("y", None)

    progress(0.7, "Linking monsters, items and areas")
    _link_monsters(nodes, version)
    _link_areas(nodes)
    return nodes


PROFILE_RE = re.compile(r"^(?:species|race|profession|personality|alignment|class|occupation|role)\b[^:]{0,40}:", re.I | re.M)


def _npc_profiles(nodes: list[Node]) -> None:
    """A heading followed by 'Species / Profession: …', 'Personality: …' is a character profile."""
    for n in nodes:
        if n.kind in ("section", "room") and n.body and PROFILE_RE.search(n.body[:400]) and len(n.title) <= 40:
            n.kind = "npc"
            first = re.search(r"(?:species|race|profession)[^:]{0,40}:\s*([^\n]+?)(?=\s+personality:|\n|$)", n.body, re.I)
            n.data["description"] = (first.group(1).strip() if first else n.body[:200])[:200]
            for key, label in (("wants", r"(?:wants|goals?|motivation)"), ("secret", r"secrets?"),
                               ("voice", r"(?:quirks(?: and traits)?|voice|mannerisms)")):
                mm = re.search("(?i:" + label + r")\s*:\s*(.+?)(?=\s+(?:[A-Z][a-z]+(?: and [A-Z]?[a-z]+)?):\s|$)", n.body, re.S)
                if mm:
                    n.data[key] = mm.group(1).strip()[:400]
    for i, n in enumerate(nodes):                     # profile children that just repeat a label
        if n.kind == "hook" and n.parent is not None and nodes[n.parent].kind == "npc":
            n.kind = "text"


def _prune_empty(nodes: list[Node]) -> list[Node]:
    """Drop headings with nothing under them (contents pages, card labels), re-parenting nothing."""
    drop = {i for i, n in enumerate(nodes) if n.kind == "text"}
    while True:                                       # a heading whose only children were dropped goes too
        has_kids = {n.parent for i, n in enumerate(nodes) if n.parent is not None and i not in drop}
        more = {i for i, n in enumerate(nodes) if i not in drop and n.kind in ("section", "room") and not n.body.strip()
                and i not in has_kids and not (n.data.keys() - {"y"})}
        if not more:
            break
        drop |= more
    if not drop:
        return nodes
    remap, out = {}, []
    for i, n in enumerate(nodes):
        if i in drop:
            continue
        remap[i] = len(out)
        out.append(n)
    for n in out:
        p = n.parent
        while p is not None and p in drop:
            p = nodes[p].parent
        n.parent = remap.get(p) if p is not None else None
        if "links" in n.data:
            n.data["links"] = [remap[j] for j in n.data["links"] if j in remap]
    return out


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
    elif len(text) > 30 and (head.startswith(("adventure hook", "hook", "rumor", "rumour"))
                             or nodes[parent].title.lower().startswith(("adventure hook", "hooks"))):
        nodes.append(Node("hook", text.split(".")[0][:80], text, page, page, parent))
    for m in NPC_RE.finditer(text):
        name, desc = m.group(1).strip(), m.group(2).strip()
        if name.split()[0] in NOT_NPC or len(name) < 3 or any(n.kind == "npc" and n.title == name for n in nodes):
            continue
        if re.search(r"\b(?:says?|said|asks?|asked|replies|replied|whispers?|shouts?|mutters?|adds?|continues?)\b", desc):
            continue                                 # "Raltar, the man says flatly": a speech tag, not a description
        if not PERSON_RE.search(desc) and not re.match(r"^[A-Z]\w+\s+[A-Z]\w+", name):
            continue                                 # "Chamber, a shield against…" describes a thing
        before = text[:m.start()].rstrip()
        if " " not in name and (not before or before[-1] in ".!?:\"”"):
            continue                                 # "Inside, the altar…": a sentence opener, not a person
        nodes.append(Node("npc", name, f"{name}, {desc}.", page, page, parent, {"description": desc}))
        if (name.split()[0] in ("The", "A", "An")) or PLACE_RE.search(desc):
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
    for k in list(names):                               # irregular plurals: wolves, harpies, mermen…
        for pl in (re.sub(r"fe?$", "ves", k), re.sub(r"(?<=[^aeiou])y$", "ies", k), re.sub(r"man$", "men", k)):
            if pl != k and pl not in names:
                names[pl] = names[k]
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
            prev = found.get(ref)
            if not prev or (cnt and cnt.isdigit() and not prev.get("numbered")):
                found[ref] = {"name": (ref.replace("-", " ").title() if src == "srd" else ref), "count": count,
                              "source": src, "ref": ref, "numbered": bool(cnt and cnt.isdigit())}
        if found:
            n.data["monsters"] = [{k: v for k, v in f.items() if k != "numbered"} for f in found.values()]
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

"""Maps (Phase 5): the adventure's extracted maps plus maps the DM uploads; crop/rotate without losing the original.

Map ids: "a{adventure}-n{node}" for maps found in an adventure PDF, "u{n}" for uploaded images.
Pins, grid and the party marker are game state (events), so they are undoable.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .config import env

if TYPE_CHECKING:
    from .core import Copilot

ROOM_KEY = re.compile(r"^(?:(?:area|room)\s+)?([A-Z]?\d{1,3}[a-z]?)[.:)]", re.I)


def maps_dir() -> Path:
    d = env.data_dir / "maps"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Maps:
    def __init__(self, cp: "Copilot"):
        self.cp = cp

    def _uploads(self) -> list[dict]:
        f = maps_dir() / "index.json"
        return json.loads(f.read_text()) if f.exists() else []

    def list(self) -> list[dict]:
        st = self.cp.log.state
        out = []
        adv = self.cp.adventures
        for a in adv.list():
            if a["status"] != "ready":
                continue
            for n in adv.nodes(a["id"]):
                if n["kind"] == "map" and not n.get("hidden") and n["data"].get("file"):
                    mid = f"a{a['id']}-n{n['id']}"
                    out.append({"id": mid, "title": st.get("maps", {}).get(mid, {}).get("title") or n["title"],
                                "adventure_id": a["id"], "adventure": a["title"], "page": n["page_start"],
                                "areas": n["data"].get("areas", []), "checked": n["data"].get("checked", False)})
        for u in self._uploads():
            out.append({"id": u["id"], "title": st.get("maps", {}).get(u["id"], {}).get("title") or u["title"],
                        "adventure_id": None, "adventure": "", "page": None, "areas": [], "checked": True})
        return out

    def original(self, mid: str) -> Path:
        m = re.fullmatch(r"a(\d+)-n(\d+)", mid)
        if m:
            from .adventure.service import adv_dir
            node = next((n for n in self.cp.adventures.nodes(int(m.group(1))) if n["id"] == int(m.group(2))), None)
            if not node or not node["data"].get("file"):
                raise FileNotFoundError(mid)
            return adv_dir(int(m.group(1))) / "images" / node["data"]["file"]
        if re.fullmatch(r"u\d+", mid):
            return maps_dir() / f"{mid}.png"
        raise FileNotFoundError(mid)

    def image(self, mid: str) -> Path:
        override = self.cp.log.state.get("maps", {}).get(mid, {}).get("image")
        if override and re.fullmatch(r"[\w-]+\.png", override) and (maps_dir() / override).exists():
            return maps_dir() / override
        return self.original(mid)

    def upload(self, data: bytes, title: str) -> str:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(data)).convert("RGB")      # validates it's an image
        im.thumbnail((4000, 4000))
        ups = self._uploads()
        mid = f"u{max([int(u['id'][1:]) for u in ups] + [0]) + 1}"
        im.save(maps_dir() / f"{mid}.png")
        ups.append({"id": mid, "title": title or f"Map {mid[1:]}", "created": time.time()})
        (maps_dir() / "index.json").write_text(json.dumps(ups))
        return mid

    def derive(self, mid: str, crop: list[float] | None, rotate: int) -> str:
        """Crop (percent x, y, w, h of the *current* image) and/or rotate; returns the new image file name."""
        from PIL import Image
        im = Image.open(self.image(mid)).convert("RGB")
        if crop:
            x, y, w, h = crop
            W, H = im.size
            box = (int(W * x / 100), int(H * y / 100), int(W * min(100, x + w) / 100), int(H * min(100, y + h) / 100))
            if box[2] - box[0] < 20 or box[3] - box[1] < 20:
                raise ValueError("Crop area too small")
            im = im.crop(box)
        if rotate % 360:
            im = im.rotate(-(rotate % 360), expand=True)
        name = f"{mid}-{int(time.time() * 1000)}.png"
        im.save(maps_dir() / name)
        return name


def pins_from_areas(map_id: str, areas: list[dict], rooms: dict[str, int],
                    places: list[tuple[int, str]] | None = None) -> list[dict]:
    """Claude's labelled areas → pins linked to keyed rooms ("1" ↔ "1. Flooded Nave"), or by name to the
    adventure's places ("The Tavern" ↔ "The Tavern", "residential area" ↔ "The Residential Area")."""
    from .listener.places import match_place
    pins = []
    for i, a in enumerate(areas):
        label = str(a.get("label", "")).strip()
        node = rooms.get(label.upper())
        if node is None and places:
            hit = match_place(f"{label} {a.get('name') or ''}", places)
            node = hit[0] if hit and hit[2] >= 0.99 else None
        pins.append({"id": f"auto{i}", "x": float(a["x"]), "y": float(a["y"]),
                     "label": (f"{label} {a['name']}".strip() if a.get("name") else label) or "?",
                     "kind": "room", "node_id": node, "revealed": False, "auto": True})
    return pins


def room_keys(nodes: list[dict]) -> dict[str, int]:
    out = {}
    for n in nodes:
        if n["kind"] == "room":
            m = ROOM_KEY.match(n["title"])
            if m:
                out.setdefault(m.group(1).upper(), n["id"])
    return out

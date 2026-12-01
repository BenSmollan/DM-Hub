"""Character importers. Every importer returns a CharacterSheet-shaped dict for the DM to review
and edit before saving; nothing is applied automatically.

* native JSON  — DM Copilot's own sheet format (also what /api/export emits for characters)
* PDF          — the official fillable 5e character sheet (form fields)
* D&D Beyond   — OPTIONAL, best-effort. D&D Beyond has no public API; this uses the same character
                 JSON the site loads for a character the user can already see (public link, or the
                 user's own session token). It may break whenever D&D Beyond changes; failures are
                 reported clearly and never affect the rest of the app.
"""
from __future__ import annotations

import io
import re
from typing import Protocol

from .events.play_tools import mod

ABILS = ["str", "dex", "con", "int", "wis", "cha"]
ABIL_NAMES = {"strength": "str", "dexterity": "dex", "constitution": "con", "intelligence": "int", "wisdom": "wis",
              "charisma": "cha"}
SKILLS = {"acrobatics": "dex", "animal handling": "wis", "arcana": "int", "athletics": "str", "deception": "cha",
          "history": "int", "insight": "wis", "intimidation": "cha", "investigation": "int", "medicine": "wis",
          "nature": "int", "perception": "wis", "performance": "cha", "persuasion": "cha", "religion": "int",
          "sleight of hand": "dex", "stealth": "dex", "survival": "wis"}


class ImportError_(ValueError):
    """Shown to the DM verbatim."""


class Importer(Protocol):
    name: str

    def parse(self, data) -> dict: ...


def _int(v, default=None):
    try:
        return int(str(v).strip().replace("+", ""))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Native JSON
# ---------------------------------------------------------------------------
class NativeJSON:
    name = "json"

    def parse(self, data) -> dict:
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict) and "stats" in data["data"]:
            return DDBImporter().parse(data)
        if isinstance(data, dict) and "stats" in data and "classes" in data and "baseHitPoints" in data:
            return DDBImporter().parse({"data": data})
        if not isinstance(data, dict) or "name" not in data:
            raise ImportError_("This JSON doesn't look like a character (no name).")
        out = {k: v for k, v in data.items() if k not in ("id", "level", "prof_bonus")}
        out.setdefault("max_hp", _int(data.get("hp")) or 1)
        out["source"] = "json"
        return out


# ---------------------------------------------------------------------------
# Official fillable PDF sheet
# ---------------------------------------------------------------------------
class PDFSheet:
    name = "pdf"

    def parse(self, data: bytes) -> dict:
        from pypdf import PdfReader
        try:
            fields = PdfReader(io.BytesIO(data)).get_fields() or {}
        except Exception as e:
            raise ImportError_(f"Couldn't read the PDF: {e}") from e
        vals = {re.sub(r"\s+", " ", k).strip().lower(): (str(v.get("/V") or "").strip() if isinstance(v, dict) else "")
                for k, v in fields.items()}
        if not vals.get("charactername") and not vals.get("character name"):
            raise ImportError_("No form fields found. Only the fillable 5e character sheet is supported; "
                               "for other PDFs enter the character by hand.")
        return self.from_fields(vals)

    def from_fields(self, f: dict[str, str]) -> dict:
        g = lambda *names: next((f[n] for n in names if f.get(n)), "")  # noqa: E731
        classes = []
        for part in re.split(r"[/,]", g("classlevel", "class & level", "class level")):
            m = re.match(r"\s*([A-Za-z ]+?)\s*(\d+)\s*$", part)
            if m:
                classes.append({"name": m.group(1).strip().title(), "level": int(m.group(2))})
        abilities = {a: _int(g(a, a + "score", a.upper()), 10) for a in ABILS}
        saves = {}
        for full, a in ABIL_NAMES.items():
            v = _int(g(f"st {full}", f"{full} save"))
            if v is not None:
                saves[a] = v
        skills = {}
        for sk in SKILLS:
            v = _int(g(sk, sk.replace(" ", ""), f"{sk} skill"))
            if v is not None:
                skills[sk] = v
        slots = {}
        for lvl in range(1, 10):
            v = _int(g(f"slotstotal {18 + lvl}", f"slots total {lvl}"))
            if v:
                slots[str(lvl)] = v
        return {"name": g("charactername", "character name"), "race": g("race", "race "), "classes": classes,
                "max_hp": _int(g("hpmax", "hp max", "hit point maximum"), 1) or 1, "ac": _int(g("ac", "armor class"), 10),
                "speed": g("speed") or "30 ft.", "abilities": abilities, "saves": saves, "skills": skills,
                "init_bonus": _int(g("initiative")), "passive_perception": _int(g("passive", "passive perception")),
                "spell_slots": slots, "spell_save_dc": _int(g("spellsavedc", "spell save dc")),
                "features": [x.strip() for x in g("features and traits", "features & traits").splitlines() if x.strip()][:30],
                "source": "pdf"}


# ---------------------------------------------------------------------------
# D&D Beyond (optional, best-effort)
# ---------------------------------------------------------------------------
DDB_URL = re.compile(r"(?:dndbeyond\.com/(?:profile/[^/]+/)?characters/|^)(\d{5,12})")


class DDBImporter:
    name = "dndbeyond"
    endpoint = "https://character-service.dndbeyond.com/character/v5/character/{id}"
    token_endpoint = "https://auth-service.dndbeyond.com/v1/cobalt-token"

    async def fetch(self, url: str, cobalt_session: str | None = None) -> dict:
        import httpx

        m = DDB_URL.search(url.strip())
        if not m:
            raise ImportError_("That doesn't look like a D&D Beyond character link (…dndbeyond.com/characters/12345678).")
        headers = {"Accept": "application/json", "User-Agent": "DM-Copilot character import"}
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
                if cobalt_session:  # the user's own login: exchange their session cookie for a short-lived token
                    t = await c.post(self.token_endpoint, cookies={"CobaltSession": cobalt_session}, headers=headers)
                    if t.status_code == 200 and t.json().get("token"):
                        headers["Authorization"] = f"Bearer {t.json()['token']}"
                r = await c.get(self.endpoint.format(id=m.group(1)), headers=headers)
        except httpx.HTTPError as e:
            raise ImportError_(f"Couldn't reach D&D Beyond ({type(e).__name__}). Export the character as JSON/PDF instead.") from e
        if r.status_code in (401, 403, 404):
            raise ImportError_("D&D Beyond refused (the character may be private). Make it public, add your session "
                               "token, or upload a PDF/JSON export instead.")
        if r.status_code != 200:
            raise ImportError_(f"D&D Beyond answered {r.status_code}. This unofficial import may have changed; use a file instead.")
        return self.parse(r.json())

    def parse(self, payload: dict) -> dict:
        d = payload.get("data", payload)
        try:
            return self._parse(d)
        except Exception as e:
            raise ImportError_(f"D&D Beyond's character format wasn't recognised ({type(e).__name__}). Use a file import.") from e

    def _mods(self, d: dict) -> list[dict]:
        return [m for group in (d.get("modifiers") or {}).values() if isinstance(group, list) for m in group]

    def _parse(self, d: dict) -> dict:
        mods = self._mods(d)
        scores = {}
        for i, a in enumerate(ABILS, start=1):
            base = next((s["value"] for s in d.get("stats", []) if s.get("id") == i), 10) or 10
            bonus = next((s["value"] for s in d.get("bonusStats", []) if s.get("id") == i and s.get("value")), 0) or 0
            over = next((s["value"] for s in d.get("overrideStats", []) if s.get("id") == i and s.get("value")), None)
            racial = sum(m.get("value") or 0 for m in mods if m.get("type") == "bonus"
                         and m.get("subType") == f"{[k for k, v in ABIL_NAMES.items() if v == a][0]}-score")
            scores[a] = over or base + bonus + racial
        classes = [{"name": c["definition"]["name"], "level": c.get("level", 1),
                    "subclass": (c.get("subclassDefinition") or {}).get("name", "")} for c in d.get("classes", [])]
        level = sum(c["level"] for c in classes) or 1
        pb = 2 + (level - 1) // 4
        con = mod(scores["con"])
        per_level = sum(m.get("value") or 0 for m in mods if m.get("subType") == "hit-points-per-level")
        max_hp = d.get("overrideHitPoints") or (d.get("baseHitPoints", 0) + (d.get("bonusHitPoints") or 0)
                                                + (con + per_level) * level)

        def prof(sub):
            kinds = {m.get("type") for m in mods if m.get("subType") == sub}
            return 2 if "expertise" in kinds else 1 if "proficiency" in kinds else 0
        saves = {a: mod(scores[a]) + pb * prof(f"{full}-saving-throws") for full, a in ABIL_NAMES.items()
                 if prof(f"{full}-saving-throws")}
        skills = {sk: mod(scores[a]) + pb * prof(sk.replace(" ", "-")) for sk, a in SKILLS.items()}
        # Armour class: best effort from equipped armour and shields + flat bonuses
        dex = mod(scores["dex"])
        ac, shield = 10 + dex, 0
        for it in d.get("inventory", []):
            df = it.get("definition") or {}
            if not it.get("equipped") or not df.get("armorClass"):
                continue
            t = df.get("armorTypeId")
            if t == 4:
                shield = max(shield, df["armorClass"])
            elif t in (1, 2, 3):
                ac = df["armorClass"] + (dex if t == 1 else min(dex, 2) if t == 2 else 0)
        ac += shield + sum(m.get("value") or 0 for m in mods if m.get("type") == "bonus" and m.get("subType") == "armor-class")
        slots = {str(s["level"]): s.get("available", 0) for s in d.get("spellSlots", []) if s.get("available")}
        pact = {str(s["level"]): s.get("available", 0) for s in d.get("pactMagic", []) if s.get("available")}
        resources = {}
        for group in (d.get("actions") or {}).values():
            for a in group or []:
                lu = a.get("limitedUse") or {}
                if lu.get("maxUses"):
                    resources[a["name"]] = {"max": lu["maxUses"], "recharge": "short" if lu.get("resetType") == 1 else "long"}
        speed = (((d.get("race") or {}).get("weightSpeeds") or {}).get("normal") or {}).get("walk")
        return {"name": d.get("name", "Unnamed"), "race": (d.get("race") or {}).get("fullName", ""), "classes": classes,
                "max_hp": max(1, int(max_hp)), "ac": ac, "speed": f"{speed} ft." if speed else "30 ft.",
                "abilities": scores, "saves": saves, "skills": skills, "init_bonus": dex,
                "passive_perception": 10 + skills["perception"], "spell_slots": pact or slots, "pact_magic": bool(pact),
                "resources": resources,
                "resistances": sorted({m["subType"] for m in mods if m.get("type") == "resistance"}),
                "immunities": sorted({m["subType"] for m in mods if m.get("type") == "immunity"}),
                "notes": "Imported from D&D Beyond (unofficial). Armour class is computed approximately: please check it.",
                "source": "dndbeyond"}


def parse_file(filename: str, data: bytes) -> dict:
    import json
    if filename.lower().endswith(".pdf") or data[:5] == b"%PDF-":
        return PDFSheet().parse(data)
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ImportError_("Unsupported file: upload the fillable 5e PDF sheet or a JSON export.") from e
    return NativeJSON().parse(payload)

"""5e SRD reference data: loading, normalising and full-text search with citations.

Data: the System Reference Document 5.1 (2014) and 5.2 (2024) by Wizards of the Coast,
CC-BY-4.0, via the open dnd5eapi.co project. Snapshot in app/srd/data/<version>/*.json.gz
(refresh with scripts/fetch_srd.py). Rules versions coexist: every entry carries `version`.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text

from ..db import engine

log = logging.getLogger(__name__)
DATA = Path(__file__).parent / "data"
VERSIONS = ("2014", "2024")
SOURCE = {"2014": "SRD 5.1 (CC-BY-4.0)", "2024": "SRD 5.2 (CC-BY-4.0)"}
KIND_FILES = {"condition": "conditions", "damage_type": "damage-types", "rule": "rules", "spell": "spells",
              "monster": "monsters", "magic_item": "magic-items", "equipment": "equipment"}


def _load(version: str, kind: str) -> list[dict]:
    p = DATA / version / f"{KIND_FILES[kind]}.json.gz"
    return json.loads(gzip.decompress(p.read_bytes())) if p.exists() else []


def _desc(x: dict) -> str:
    d = x.get("desc", x.get("description", ""))
    return "\n".join(d) if isinstance(d, list) else (d or "")


def _ordinal(n: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


# ---------------------------------------------------------------------------
# Normalisers
# ---------------------------------------------------------------------------
def _names(lst) -> list[str]:
    out = []
    for x in lst or []:
        out.append(x.get("name", x.get("index", "")) if isinstance(x, dict) else str(x))
    return [o.lower() for o in out if o]


def _usage(a: dict) -> dict:
    u = a.get("usage") or {}
    m = re.search(r"\(Recharge (\d)(?:[–-]6)?\)", a.get("name", ""))
    if u.get("type") == "recharge on roll" or m:
        return {"recharge": int(u.get("min_value") or (m and m.group(1)) or 6)}
    if u.get("type") == "per day":
        return {"per_day": int(u.get("times", 1))}
    return {}


def _actions(lst) -> list[dict]:
    out = []
    for a in lst or []:
        name = re.sub(r"\s*\(Recharge [^)]*\)", "", a.get("name", "")).strip()
        cost = re.search(r"\(Costs (\d) Actions\)", name)
        item = {"name": re.sub(r"\s*\(Costs \d Actions\)", "", name), "desc": _desc(a), **_usage(a)}
        if a.get("attack_bonus") is not None:
            item["attack_bonus"] = a["attack_bonus"]
        if cost:
            item["cost"] = int(cost.group(1))
        out.append(item)
    return out


def normalize_monster(m: dict, version: str) -> dict:
    ac = (m.get("armor_class") or [{}])[0]
    saves, skills = {}, {}
    for p in m.get("proficiencies", []):
        idx = p["proficiency"]["index"]
        if idx.startswith("saving-throw-"):
            saves[idx.removeprefix("saving-throw-")] = p["value"]
        elif idx.startswith("skill-"):
            skills[idx.removeprefix("skill-")] = p["value"]
    traits = _actions(m.get("special_abilities"))
    lr = next((t.get("per_day", 3) for t in traits if t["name"].startswith("Legendary Resistance")), 0)
    speed = ", ".join(f"{k} {v}" if k != "walk" else v for k, v in (m.get("speed") or {}).items() if isinstance(v, str))
    senses = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in (m.get("senses") or {}).items())
    legendary = _actions(m.get("legendary_actions"))
    return {
        "key": m["index"], "name": m["name"], "version": version, "size": m.get("size", ""), "type": m.get("type", ""),
        "alignment": m.get("alignment", ""), "ac": ac.get("value", 10), "ac_note": ac.get("type", ""),
        "hp": m.get("hit_points", 1), "hit_dice": m.get("hit_points_roll") or m.get("hit_dice", ""),
        "speed": speed, "abilities": {k[:3]: m.get(k, 10) for k in
                                      ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")},
        "saves": saves, "skills": skills, "senses": senses, "languages": m.get("languages", ""),
        "resistances": _names(m.get("damage_resistances")), "vulnerabilities": _names(m.get("damage_vulnerabilities")),
        "immunities": _names(m.get("damage_immunities")), "condition_immunities": _names(m.get("condition_immunities")),
        "cr": m.get("challenge_rating", 0), "xp": m.get("xp", 0), "pb": m.get("proficiency_bonus", 2),
        "traits": traits, "actions": _actions(m.get("actions")), "bonus_actions": _actions(m.get("bonus_actions")),
        "reactions": _actions(m.get("reactions")), "legendary_actions": legendary,
        "legendary_per_round": 3 if legendary else 0, "legendary_resistance": lr,
        "init_bonus": (m.get("dexterity", 10) - 10) // 2,
        "source": SOURCE[version],
    }


def monster_text(s: dict) -> str:
    ab = " ".join(f"{k.upper()} {v}" for k, v in s["abilities"].items())
    parts = [f"{s['size']} {s['type']}, {s['alignment']}. AC {s['ac']}, HP {s['hp']} ({s['hit_dice']}), "
             f"Speed {s['speed']}. {ab}. CR {s['cr']} ({s['xp']} XP)."]
    for label, key in (("Resistances", "resistances"), ("Vulnerabilities", "vulnerabilities"),
                       ("Immunities", "immunities"), ("Condition immunities", "condition_immunities")):
        if s[key]:
            parts.append(f"{label}: {', '.join(s[key])}.")
    for sec in ("traits", "actions", "bonus_actions", "reactions", "legendary_actions"):
        for a in s[sec]:
            parts.append(f"{a['name']}. {a['desc']}")
    return "\n".join(parts)


def spell_text(s: dict) -> tuple[str, dict]:
    lvl = s.get("level", 0)
    school = (s.get("school") or {}).get("name", "")
    head = f"{school} cantrip" if lvl == 0 else f"{_ordinal(lvl)}-level {school.lower()}"
    if s.get("ritual"):
        head += " (ritual)"
    comps = ", ".join(s.get("components", [])) + (f" ({s['material']})" if s.get("material") else "")
    body = (f"{head}. Casting time: {s.get('casting_time', '')}. Range: {s.get('range', '')}. Components: {comps}. "
            f"Duration: {'Concentration, ' if s.get('concentration') else ''}{s.get('duration', '')}.\n{_desc(s)}")
    hl = s.get("higher_level")
    if hl:
        body += "\nAt higher levels: " + ("\n".join(hl) if isinstance(hl, list) else hl)
    data = {"level": lvl, "school": school, "concentration": bool(s.get("concentration")),
            "casting_time": s.get("casting_time", ""), "range": s.get("range", ""), "duration": s.get("duration", ""),
            "ritual": bool(s.get("ritual")), "classes": _names(s.get("classes"))}
    return body, data


def iter_entries(version: str):
    for c in _load(version, "condition"):
        yield "condition", c["index"], c["name"], _desc(c), {}
    for c in _load(version, "damage_type"):
        yield "damage_type", c["index"], c["name"], _desc(c), {}
    for r in _load(version, "rule"):
        for key, name, body, parent in split_rule(r):
            yield "rule", key, name, body, {"parent": parent}
    for s in _load(version, "spell"):
        body, data = spell_text(s)
        yield "spell", s["index"], s["name"], body, data
    for m in _load(version, "monster"):
        sb = normalize_monster(m, version)
        yield "monster", m["index"], m["name"], monster_text(sb), sb
    for i in _load(version, "magic_item"):
        rarity = (i.get("rarity") or {}).get("name", "")
        yield "magic_item", i["index"], i["name"], (f"{rarity}. " if rarity else "") + _desc(i), {"rarity": rarity}
    for e in _load(version, "equipment"):
        cost = e.get("cost") or {}
        cat = (e.get("equipment_category") or {}).get("name", "")
        body = f"{cat}. Cost {cost.get('quantity', '')} {cost.get('unit', '')}. {_desc(e)}".strip()
        yield "equipment", e["index"], e["name"], body, {"category": cat}


def split_rule(r: dict):
    """Split a rule section at its markdown headings so 'Concentration' or 'Grappling' are their own entries."""
    desc = _desc(r)
    if not desc.strip():
        return
    parent = (r.get("parent") or {}).get("name", "")
    chunks = re.split(r"^#{2,6}\s+(.+)$", desc, flags=re.M)
    intro = chunks[0].strip()
    if intro:
        yield r["index"], r["name"], intro, parent
    for i in range(1, len(chunks), 2):
        head, body = chunks[i].strip(), chunks[i + 1].strip()
        if body:
            slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-")
            yield f"{r['index']}#{slug}", head, body, r["name"]


def snapshot_hash() -> str:
    h = hashlib.sha256()
    for p in sorted(DATA.rglob("*.json.gz")):
        h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()[:16]


def ensure_indexed(force: bool = False) -> int:
    """(Re)build srd_entries + FTS index when the bundled snapshot changed. Returns entry count."""
    want = snapshot_hash()
    with engine().begin() as c:
        have = c.execute(text("SELECT value FROM settings WHERE key='_srd_hash'")).scalar()
        if have and json.loads(have) == want and not force:
            return c.execute(text("SELECT count(*) FROM srd_entries")).scalar()
        rows = [{"version": v, "kind": k, "key": key, "name": name, "body": body, "data": json.dumps(data)}
                for v in VERSIONS for k, key, name, body, data in iter_entries(v)]
        if not rows:  # never block startup: the app still works as a tracker without rules data
            log.error("SRD data files are missing from %s: rules search and monster stat blocks are unavailable", DATA)
            return 0
        c.execute(text("DELETE FROM srd_entries"))
        c.execute(text("INSERT INTO srd_entries(version, kind, key, name, body, data) "
                       "VALUES (:version, :kind, :key, :name, :body, :data)"), rows)
        c.execute(text("INSERT INTO srd_fts(srd_fts) VALUES ('rebuild')"))
        c.execute(text("INSERT OR REPLACE INTO settings(key, value) VALUES ('_srd_hash', :v)"), {"v": json.dumps(want)})
        get_entry.cache_clear()
        name_index.cache_clear()
        return len(rows)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
STOP = set("a an the and or of to in on at is are was be can i you he she it we they do does did how what when "
           "which who why with my your his her its our their if for from that this there as by me us work works working "
           "happen happens rule rules mean means use using get gets got would could should will just still then "
           "like okay ok so again any some".split())


QUESTION = re.compile(r"^\s*(?:wait,?\s*|so,?\s*|hold on,?\s*)?(?:can|could|does|do|how|what|is|are|when|if|would|should|may)\b", re.I)


def _fts_query(q: str) -> str:
    toks = [t for t in re.findall(r"[a-z0-9']+", q.lower()) if t not in STOP and len(t) > 1]
    return " OR ".join(f'"{t}"*' for t in toks[:12])


def _row(r, version: str) -> dict:
    return {"kind": r.kind, "key": r.key, "name": r.name, "text": r.body, "version": r.version,
            "data": json.loads(r.data), "source": SOURCE[r.version],
            "version_note": "" if r.version == version else f"{r.version} rules text: the {version} rules may differ"}


def search(q: str, *, version: str = "2014", kinds: list[str] | None = None, limit: int = 8) -> list[dict]:
    """Ranked full-text search. Exact name matches first; prefers the campaign's rules version,
    falling back to the other version (flagged) when a kind has no entries in it."""
    q = q.strip()
    if not q:
        return []
    kind_sql = f"AND e.kind IN ({','.join(repr(k) for k in kinds)})" if kinds else ""
    out: dict[tuple, dict] = {}
    with engine().connect() as c:
        exact = c.execute(text(f"SELECT e.* FROM srd_entries e WHERE lower(e.name) = :n {kind_sql} "
                               "ORDER BY e.version = :v DESC"), {"n": q.lower(), "v": version}).all()
        for r in exact:
            out.setdefault((r.kind, r.key), _row(r, version))
        fq = _fts_query(q)
        if fq:
            rows = c.execute(text(
                f"SELECT e.*, bm25(srd_fts, 8.0, 1.0) AS score FROM srd_fts JOIN srd_entries e ON e.id = srd_fts.rowid "
                f"WHERE srd_fts MATCH :q {kind_sql} ORDER BY score LIMIT 80"), {"q": fq, "v": version}).all()
            have_version = {r.kind for r in rows if r.version == version}
            # bm25 scores are negative (lower = better). Rules questions should land on rules/conditions,
            # not on an item or monster that happens to share a word.
            penalty = {"rule": 0, "condition": 0, "spell": 1.5, "damage_type": 1, "monster": 7, "magic_item": 9,
                       "equipment": 10}
            if QUESTION.match(q):  # "can I…", "how does…": the answer is almost always a rule
                penalty |= {"rule": -2, "condition": 0, "spell": 4}
            for r in sorted(rows, key=lambda r: (r.score + (0 if r.version == version else 5)
                                                 + (0 if kinds else penalty.get(r.kind, 3)))):
                if r.version != version and r.kind in have_version:
                    continue
                out.setdefault((r.kind, r.key), _row(r, version))
    return list(out.values())[:limit]


@lru_cache(maxsize=4096)
def get_entry(kind: str, key: str, version: str = "2014") -> dict | None:
    with engine().connect() as c:
        r = c.execute(text("SELECT * FROM srd_entries WHERE kind=:k AND key=:key ORDER BY version = :v DESC LIMIT 1"),
                      {"k": kind, "key": key, "v": version}).first()
        return _row(r, version) if r else None


@lru_cache(maxsize=4)
def name_index(kind: str, version: str) -> dict[str, str]:
    """lowercase name -> key, for spotting spell/monster/condition names in speech."""
    with engine().connect() as c:
        rows = c.execute(text("SELECT key, name, version FROM srd_entries WHERE kind=:k ORDER BY version = :v"),
                         {"k": kind, "v": version}).all()
    return {r.name.lower(): r.key for r in rows}  # preferred version wins (sorted last)


def find_monster(name: str, version: str = "2014") -> dict | None:
    """Exact name match only (case, a leading "the" and plurals ignored). A near miss like "Reef Shark Swarm" must
    not silently become "Reef Shark": unknown creatures get a custom stat block instead."""
    idx = name_index("monster", version)
    low = re.sub(r"^the\s+", "", name.strip().lower())
    cands = [low]
    if low.endswith("ies"):
        cands.append(low[:-3] + "y")
    if low.endswith("es"):
        cands.append(low[:-2])
    if low.endswith("s"):
        cands.append(low[:-1])
    key = next((idx[c] for c in cands if c in idx), None)
    if not key:
        return None
    e = get_entry("monster", key, version)
    return e["data"] if e else None

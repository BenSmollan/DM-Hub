"""Offline, rule-based event extraction: explicit table phrasings only.

Works with no network and no API key, and is the fallback when the LLM is down.
Principle: rely on *what* was said first and *who* said it second; a pronoun or an
unknown speaker lowers confidence so the result becomes a suggestion, not an action.
"""
from __future__ import annotations

import difflib
import logging
import re
from dataclasses import dataclass, field

from .. import srd
from ..events.play_state import _rec, turn_order
from ..events.play_tools import CONDITIONS
from ..events.memory import MONEY_RE
from .numbers import normalize_numbers
from .places import ARRIVE, match_place, travel_intent

log = logging.getLogger(__name__)
DTYPES = ["acid", "bludgeoning", "cold", "fire", "force", "lightning", "necrotic", "piercing", "poison", "psychic",
          "radiant", "slashing", "thunder"]
DT = "|".join(DTYPES)
CONDS = "|".join(CONDITIONS + ["knocked prone", "knocked unconscious"])
PRONOUNS = {"it", "him", "her", "them", "he", "she", "they"}


@dataclass
class Candidate:
    tool: str
    params: dict
    confidence: float
    line_ids: list[int]
    reason: str
    options: list[dict] = field(default_factory=list)  # alternatives for ambiguous targets


@dataclass
class Card:
    kind: str          # rule | spell | condition | npc
    title: str
    body: str
    source: str
    line_id: int | None = None
    version_note: str = ""
    key: str = ""
    extra: list[dict] = field(default_factory=list)


def _names(st: dict) -> list[str]:
    names = set()
    for ch in st["characters"].values():
        names.add(ch["name"])
        names.update(w for w in ch["name"].split() if len(w) >= 3 and w.lower() not in {"brother", "sister", "sir"})
        pl = st["people"].get(ch.get("player") or "")
        if pl:
            names.add(pl["name"])
    for c in st["combat"]["combatants"].values():
        names.add(c["name"])
        if c.get("base"):
            names.add(c["base"])
    return sorted((n for n in names if n), key=len, reverse=True)


class Extractor:
    def __init__(self, state: dict, version: str, auto_threshold: float = 0.85, recent_targets: list[str] | None = None,
                 scenes: list[tuple[int, str]] | None = None):
        self.st = state
        self.scenes = scenes or []
        self.npc_mentions: list[str] = []
        self.recent_targets = recent_targets or []   # creature ids most recently acted on, newest first
        self.version = version
        names = _names(state)
        alt = "|".join(re.escape(n) for n in names) or "(?!x)x"
        ordinal = r"(?:first|second|third|fourth|fifth|last|other|remaining|closest|nearest|big|small|wounded)\s+"
        # a creature reference: a known name, "the goblin 2", "the second goblin", or a pronoun
        self.NAME = (rf"(?:(?:the\s+)?(?:{ordinal})?(?:{alt})\b(?:\s+\d+\b)?|(?:the\s+)?(?:first|second|third|fourth|other|last|remaining|"
                     rf"closest|nearest|wounded)\s+one|the\s+(?:{ordinal})?[a-z][a-z-]+(?:\s+\d+)?|I|me|myself|you|it|him|her|them|he|she|they)")
        self.monster_names = srd.name_index("monster", version)
        self.known_words = _known_words(state)
        self.spell_names = srd.name_index("spell", version)

    # ---------------------------------------------------------------- helpers
    def speaker_char(self, line: dict) -> str | None:
        pid = line.get("speaker_id")
        return next((cid for cid, ch in self.st["characters"].items() if ch.get("player") and ch["player"] == pid), None)

    def is_dm(self, line: dict) -> bool:
        p = self.st["people"].get(line.get("speaker_id") or "")
        return bool(p) and p["role"] == "dm"

    def target(self, ref: str, line: dict, context: list[dict]) -> tuple[str | None, float]:
        """Resolve a spoken reference to a target string for the tools, with a confidence multiplier."""
        r = ref.strip().lower()
        if r in ("i", "me", "myself"):
            c = self.speaker_char(line)
            return (c, 1.0) if c else (None, 0)
        if r == "you":
            m = re.match(rf"^\s*({self.NAME})\s*,", normalize_numbers(line["text"]), re.I)  # "Lia, you take 6"
            if m and m.group(1).lower() not in ("you", "i"):
                return m.group(1), 0.95
            for prev in reversed(context):  # the last player who spoke is probably being addressed
                c = self.speaker_char(prev)
                if c and prev["id"] != line["id"]:
                    return c, 0.7
            return None, 0
        if r in PRONOUNS:
            last = self.last_mentioned(context + [line], exclude_line=line["id"])
            return (last, 0.75) if last else (None, 0)
        oth = re.fullmatch(r"(?:the\s+)?other\s+(?:one|(?P<base>[a-z][a-z -]+))", r)
        if oth and self.recent_targets:  # "the other one": not the creature that was just acted on
            base = oth.group("base") or self.last_monster_base(context + [line]) or ""
            pool = [c for c in self.st["combat"]["combatants"].values() if c.get("kind") == "monster"
                    and not c.get("defeated") and base.rstrip("s").lower() in c["name"].lower()]
            rest = [c for c in pool if c["id"] != self.recent_targets[0]]
            if len(pool) == 2 and len(rest) == 1:
                return rest[0]["name"], 1.0
        rel = re.fullmatch(r"(?:the\s+)?(first|second|third|fourth|other|last|remaining|closest|nearest|wounded)\s+one", r)
        if rel:  # "the first one" → "first <monster mentioned most recently>"
            base = self.last_monster_base(context + [line])
            return (f"{rel.group(1)} {base}", 0.92) if base else (None, 0)
        return ref, 1.0

    def last_monster_base(self, lines: list[dict]) -> str | None:
        bases = {c.get("base", ""): c for c in self.st["combat"]["combatants"].values() if c.get("kind") == "monster"}
        bases.pop("", None)
        if len(bases) == 1:
            return next(iter(bases))
        for ln in reversed(lines):
            low = ln["text"].lower()
            for b in sorted(bases, key=len, reverse=True):
                if b.lower() in low or b.lower().rstrip("s") in low:
                    return b
        return None

    def last_mentioned(self, lines: list[dict], exclude_line: int | None = None) -> str | None:
        alt = "|".join(re.escape(n) for n in _names(self.st))
        if not alt:
            return None
        for ln in reversed(lines):
            if ln["id"] == exclude_line:
                continue
            ms = list(re.finditer(rf"\b({alt})(?:\s+\d+)?\b", normalize_numbers(ln["text"]), re.I))
            if ms:
                return ms[-1].group(0)
        return None

    def canon(self, text: str) -> str:
        """Snap misheard proper nouns to names we know ("Sahuajan" → "Sahuagin", "19.4 Thorin" → "19 for Thorin")."""
        text = re.sub(r"\b(\d+)\.4\s+(?=[A-Za-z])", r"\1 for ", text)   # Whisper hears "nineteen for X" as "19.4 X"
        text = re.sub(r"\b([A-Za-z]{4,})(\d{1,2})\b", r"\1 \2", text)    # "Sahuagin1" → "Sahuagin 1"
        toks = list(re.finditer(r"[A-Za-z][A-Za-z'’-]*", text))
        out, last, i = [], 0, 0
        while i < len(toks):
            done = False
            for n in (2, 1):  # try "sahuad in" as one word first
                if i + n > len(toks):
                    continue
                span = toks[i:i + n]
                if n == 2 and span[1].start() - span[0].end() > 1:
                    continue
                word = "".join(re.sub(r"[^A-Za-z]", "", t.group(0)) for t in span)
                if n == 2 and re.sub(r"[^a-z]", "", span[0].group(0).lower()) in self.known_words:
                    continue
                # a split name has a stub ("sahuad in") or starts with a capital; "north farm" is two real words
                if n == 2 and min(len(t.group(0)) for t in span) > 3 and not span[0].group(0)[0].isupper():
                    continue
                best = self._closest(word, capitalised=span[0].group(0)[0].isupper(), joined=n == 2)
                if best:
                    out += [text[last:span[0].start()], best]
                    last, i, done = span[-1].end(), i + n, True
                    break
            if not done:
                i += 1
        out.append(text[last:])
        return "".join(out)

    def _closest(self, word: str, capitalised: bool, joined: bool = False) -> str | None:
        low = word.lower()
        if len(low) < 5 or low in self.known_words or low in COMMON or (not capitalised and len(low) < 6):
            return None
        best, score = None, 0.0
        for k, canon in self.known_words.items():
            if k[:2] != low[:2] or abs(len(k) - len(low)) > (1 if joined else 3):
                continue
            r = difflib.SequenceMatcher(None, low, k).ratio()
            if r > score:
                best, score = canon, r
        return best if score >= 0.7 else None

    # ---------------------------------------------------------------- main
    def extract(self, new_lines: list[dict], context: list[dict]) -> tuple[list[Candidate], list[Card]]:
        new_lines = [ln | {"text": self.canon(ln["text"]), "heard": ln["text"]} for ln in new_lines]
        context = [ln | {"text": self.canon(ln["text"])} for ln in context]
        cands: list[Candidate] = []
        cards: list[Card] = []
        seen_ctx = list(context)
        for ln in new_lines:
            t = normalize_numbers(ln["text"]).strip()
            low = t.lower()
            if "miss" in low and "damage" not in low:
                seen_ctx.append(ln)
                continue
            for fn in (self._roll_initiative, self._initiative, self._damage, self._heal, self._hp_set, self._temp,
                       self._conditions, self._spells, self._concentration, self._death_save, self._turn,
                       self._inspiration, self._rest, self._end, self._scene, self._travel, self._npcs, self._money, self._items,
                       self._promises):
                try:
                    cands += fn(ln, t, low, seen_ctx)
                except Exception:  # one broken rule must never cost the others
                    log.exception("listener rule %s failed", fn.__name__)
            cards += self._cards(ln, t, low)
            seen_ctx.append(ln)
        return _dedupe(cands), cards

    def _c(self, tool, params, conf, ln, reason, mult=1.0) -> Candidate:
        return Candidate(tool, params, round(conf * mult, 2), [ln["id"]], reason)

    # ---------------------------------------------------------------- initiative / combat start
    def _roll_initiative(self, ln, t, low, ctx):
        if not re.search(r"\broll(?:\s+for)?\s+initiative\b", low) or self.st["combat"]["active"]:
            return []
        monsters = self.monsters_in(" ".join(x["text"] for x in ctx[-2:] if self.is_dm(x)) + " " + t)
        return [self._c("start_combat", {"monsters": monsters}, 0.92 if self.is_dm(ln) else 0.7, ln,
                        "the DM called for initiative")]

    def monsters_in(self, text: str) -> list[str]:
        text = normalize_numbers(text).lower()
        found = []
        for name in sorted(self.monster_names, key=len, reverse=True):
            if len(name) < 4:
                continue
            plural = name + ("es" if name.endswith(("s", "sh", "ch")) else "s")
            m = re.search(rf"\b(?:(\d+|a|an|the)\s+)?(?:{re.escape(plural)}|{re.escape(name)})\b", text)
            if m:
                n = m.group(1)
                count = int(n) if n and n.isdigit() else 1
                found.append(f"{count} {name}")
                text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
        return found

    def _initiative(self, ln, t, low, ctx):
        cb = self.st["combat"]
        recent_call = any(re.search(r"initiative", x["text"], re.I) for x in ctx[-12:])
        if not (cb["active"] or recent_call) or cb["current"] is not None and "initiative" not in low:
            return []
        out = []
        pats = [rf"(?P<n>\d+)\s+(?:for|on)\s+(?P<who>{self.NAME})\b",
                rf"(?P<who>{self.NAME})\s+(?:got|rolled|has|gets|is on|goes on|rolls)\s+(?:a\s+|an\s+)?(?P<n>\d+)\b",
                rf"(?P<who>{self.NAME})\s*(?:'s|:)?\s*(?:initiative\s+(?:is\s+)?)(?P<n>\d+)\b"]
        for p in pats:
            for m in re.finditer(p, t, re.I):
                v = int(m.group("n"))
                if not 1 <= v <= 40:
                    continue
                who, mult = self.target(m.group("who"), ln, ctx)
                if who:
                    out.append(self._c("set_initiative", {"target": who, "value": v}, 0.93, ln, "initiative roll", mult))
            if out:
                return out
        m = re.fullmatch(r"(?:uh,?\s*|um,?\s*)?(?:a\s+|an\s+)?(?P<n>\d+)[.!]?", low.strip())
        me = self.speaker_char(ln)
        if m and me and 1 <= int(m.group("n")) <= 40 and cb["combatants"].get(me, {}).get("initiative") is None:
            sure = ln.get("speaker_source") in ("channel", "typed", "learned") or ln.get("speaker_edited") or \
                (ln.get("speaker_conf") or 0) >= 0.85
            out.append(self._c("set_initiative", {"target": me, "value": int(m.group("n"))}, 0.87 if sure else 0.75, ln,
                               "a bare number from a player while initiative is being rolled"))
        elif m and not me:
            missing = [c["name"] for c in cb["combatants"].values() if c.get("kind") == "pc" and c.get("initiative") is None]
            if missing:
                c = self._c("set_initiative", {"target": missing[0], "value": int(m.group("n"))}, 0.5, ln,
                            "initiative number from an unidentified speaker")
                c.options = [{"label": n, "params": {"target": n}} for n in missing]
                out.append(c)
        return out

    # ---------------------------------------------------------------- hit points
    def _damage(self, ln, t, low, ctx):
        out = []
        N = self.NAME
        for m in re.finditer(rf"(?P<who>{N})\s+(?:takes?|took|suffers?|is hit for|gets hit for)\s+(?:another\s+|a\s+further\s+)?"
                             rf"(?P<n>\d+)\s*(?:points?\s+of\s+)?(?P<type>{DT})?\s*(?:damage|points|hit points|hp)?", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._dmg(who, m, ln, 0.92 * mult, "explicit damage"))
        for m in re.finditer(rf"(?P<att>{N})\s+(?:hits|slashes|bites|claws|stabs|strikes|shoots|smashes|burns)\s+(?P<who>{N})\s+for\s+"
                             rf"(?P<n>\d+)\s*(?:points?\s+of\s+)?(?P<type>{DT})?", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._dmg(who, m, ln, 0.9 * mult, "attack with damage"))
        if out:
            return out
        # player reporting damage: "that's 11 slashing damage", "I do 8 damage to the goblin"
        m = re.search(rf"(?:\b(?:that'?s|for|deal|deals|dealing|do|does|doing|did|it'?s)\s+|^|[.,;!:]\s*|\band\s+)(?P<n>\d+)\s*"
                      rf"(?:points?\s+of\s+)?(?P<type>{DT})?\s*damage(?:\s+(?:to|on|against)\s+(?P<who>{N}))?", t, re.I)
        if not m:
            m = re.search(rf"\s(?P<n>\d+)\s+(?:points?\s+of\s+)?(?P<type>{DT})?\s*damage(?P<who>)", t, re.I)
        if not m:
            return out
        if m.group("who"):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                return [self._dmg(who, m, ln, 0.9 * mult, "damage with a named target")]
        # target from "I swing at the goblin" in this or the speaker's previous lines
        aim = (rf"(?:\bat|attack|attacks|attacking|\bhit|hits|stab|stabs|shoot|shoots|smite|smites|into|finish off|finishes off|"
               rf"kill|go after|goes after|target|targets|slash|slashes|swing at|charge|charges)\s+(?P<who>{N})")
        same_speaker = [x for x in ctx[-4:] if x.get("speaker_id") == ln.get("speaker_id")] + [ln]
        for x in reversed(same_speaker):
            for am in re.finditer(aim, normalize_numbers(x["text"]), re.I):
                ref = re.sub(rf"\s+{m.group('n')}$", "", am.group("who")) if x is ln else am.group("who")
                who, mult = self.target(ref, x, ctx)
                if who and who.lower() not in ("you",):
                    between = [y for y in ctx if y["id"] > x["id"]] if x is not ln else []
                    confirmed = any(self.is_dm(y) and re.search(r"\bhits?\b|\bthat works\b|\broll damage\b", y["text"], re.I)
                                    for y in between)
                    conf = 0.88 if x is ln else 0.87 if confirmed else 0.8
                    return [self._dmg(who, m, ln, conf * mult, "damage against the creature they attacked")]
        alive = [c["name"] for c in self.st["combat"]["combatants"].values() if c.get("kind") == "monster" and not c.get("defeated")]
        if alive:
            c = self._dmg(alive[0], m, ln, 0.5, "damage, but no clear target")
            c.options = [{"label": n, "params": {"target": n}} for n in alive]
            return [c]
        return []

    def _dmg(self, who, m, ln, conf, reason):
        p = {"target": who, "amount": int(m.group("n"))}
        if m.groupdict().get("type"):
            p["damage_type"] = m.group("type").lower()
        crit = re.search(r"\bcrit(?:ical)?\b", ln["text"], re.I)
        if crit:
            p["critical"] = True
        return self._c("apply_damage", p, conf, ln, reason)

    def _heal(self, ln, t, low, ctx):
        out = []
        N = self.NAME
        for m in re.finditer(rf"(?P<who>{N})\s+(?:heals?|regains?|recovers?|gets?\s+back|gains?)\s+(?P<n>\d+)\s*"
                             rf"(?!temp)(?:hit points|hp|points|health)?", t, re.I):
            if re.match(r"\s*temp", t[m.end():], re.I):
                continue
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("heal", {"target": who, "amount": int(m.group("n"))}, 0.9, ln, "healing", mult))
        for m in re.finditer(rf"\bheal(?:s|ing)?\s+(?P<who>{N})\s+for\s+(?P<n>\d+)", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("heal", {"target": who, "amount": int(m.group("n"))}, 0.9, ln, "healing", mult))
        return out

    def _hp_set(self, ln, t, low, ctx):
        out = []
        for m in re.finditer(rf"(?P<who>{self.NAME})\s+(?:has|has got|is at|is down to|is on|'s at|'s on|'s down to)\s+"
                             rf"(?:only\s+)?(?P<n>\d+)\s*(?:hp|hit points|health)(?:\s+left)?", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("set_hp", {"target": who, "hp": int(m.group("n"))}, 0.9, ln, "HP stated", mult))
        return out

    def _temp(self, ln, t, low, ctx):
        out = []
        for m in re.finditer(rf"(?P<who>{self.NAME})\s+(?:gets?|gains?|has)\s+(?P<n>\d+)\s+temp(?:orary)?\s*(?:hit points|hp)?", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("set_temp_hp", {"target": who, "amount": int(m.group("n"))}, 0.9, ln, "temp HP", mult))
        return out

    # ---------------------------------------------------------------- conditions
    def _conditions(self, ln, t, low, ctx):
        out = []
        N = self.NAME
        dur = re.search(r"for\s+(\d+)\s+(round|minute|turn)s?", low)
        rounds = (int(dur.group(1)) * (10 if dur.group(2) == "minute" else 1)) if dur else None
        pats = [rf"(?P<who>{N})\s+(?:is|are|'s|'re|am|becomes?|become|was|were|gets?|falls?|goes|go)\s+(?:now\s+|also\s+|immediately\s+)?"
                rf"(?:knocked\s+|falls?\s+|knocked\s+out\s+and\s+)?(?P<cond>{CONDS})\b",
                rf"\bknocks?\s+(?P<who>{N})\s+(?P<cond>prone|unconscious)\b",
                rf"(?P<who>{N})\s+(?:fails?|failed)\s+(?:the|their|its|his|her|my)\s+save\s+and\s+(?:is|are)\s+(?P<cond>{CONDS})\b"]
        for p in pats:
            for m in re.finditer(p, t, re.I):
                cond = m.group("cond").lower().replace("knocked ", "")
                if re.search(r"\b(?:not|no longer|isn't|aren't)\s*$", t[:m.start("cond")], re.I):
                    continue
                if cond == "unconscious":  # usually from 0 HP, which the damage rules already handle
                    continue
                who, mult = self.target(m.group("who"), ln, ctx)
                if who:
                    params = {"target": who, "condition": cond}
                    if rounds:
                        params["rounds"] = rounds
                    out.append(self._c("set_condition", params, 0.9, ln, f"{cond} stated", mult))
        for m in re.finditer(rf"(?P<who>{N})\s+(?:is|are|'s|'re|am)\s+no\s+longer\s+(?P<cond>{CONDS})\b", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("set_condition", {"target": who, "condition": m.group("cond").lower(), "active": False},
                                   0.9, ln, "condition ended", mult))
        for m in re.finditer(rf"(?P<who>{N})\s+(?:stands?|gets?|got|stood)\s+(?:back\s+)?up\b", t, re.I):
            who, mult = self.target(m.group("who"), ln, ctx)
            if who:
                out.append(self._c("set_condition", {"target": who, "condition": "prone", "active": False}, 0.86, ln,
                                   "stood up", mult))
        return out

    # ---------------------------------------------------------------- spells / concentration
    def find_spell(self, phrase: str) -> str | None:
        words = phrase.lower().strip(" .,!?").split()
        for n in range(min(5, len(words)), 0, -1):
            cand = " ".join(words[:n])
            if cand in self.spell_names:
                return cand
        return None

    def _spells(self, ln, t, low, ctx):
        m = re.search(r"\b(?:I(?:'ll|'m| will| am)?\s+)?cast(?:s|ing)?\s+(?P<rest>.+)", t, re.I)
        if not m:
            return []
        rest = re.sub(r"^(?:a |the |my )", "", m.group("rest"), flags=re.I)
        name = self.find_spell(rest)
        if not name:
            return []
        caster = None
        subj = t[:m.start()].strip()
        if re.search(r"\bI(?:'ll|'m| will| am)?\s*$", t[:m.start() + 3], re.I) or m.group(0).lower().startswith("i"):
            caster = self.speaker_char(ln)
        elif subj:
            mm = re.search(rf"({self.NAME})\s*$", subj, re.I)
            if mm:
                caster, _ = self.target(mm.group(1), ln, ctx)
        if not caster:
            return []
        e = srd.get_entry("spell", self.spell_names[name], self.version)
        data = e["data"] if e else {}
        out = []
        if data.get("concentration"):
            out.append(self._c("set_concentration", {"target": caster, "spell": e["name"]}, 0.88, ln, "cast a concentration spell"))
        lvl = data.get("level", 0)
        up = re.search(r"at\s+(\d+)(?:st|nd|rd|th)?[\s-]+level|(\d+)(?:st|nd|rd|th)[\s-]+level", t, re.I)
        if up:
            lvl = int(up.group(1) or up.group(2))
        if lvl and caster in self.st["characters"] and (self.st["characters"][caster].get("spell_slots") or {}).get(str(lvl)):
            out.append(self._c("use_spell_slot", {"target": caster, "level": lvl}, 0.86, ln, f"cast {e['name']} (level {lvl})"))
        return out

    def _concentration(self, ln, t, low, ctx):
        me = self.speaker_char(ln)
        if re.search(r"\b(?:lose|lost|losing|drop|dropped|break|broke|broken)\s+(?:my\s+|her\s+|his\s+|their\s+)?concentration", low):
            m = re.search(rf"(?P<who>{self.NAME})\s+(?:loses|lost|drops|dropped|breaks|broke)", t, re.I)
            who = self.target(m.group("who"), ln, ctx)[0] if m else me
            if who:
                return [self._c("set_concentration", {"target": who, "spell": None}, 0.9, ln, "lost concentration")]
        if re.search(r"\b(?:made|make|pass|passed|kept|keep|keeps|maintain)\s+(?:my\s+|the\s+)?concentration", low) and me:
            return [self._c("dismiss_prompt", {"id": pid}, 0.9, ln, "made the concentration save")
                    for pid, p in self.st["prompts"].items() if p["kind"] == "concentration" and p["target"] == me]
        return []

    def _death_save(self, ln, t, low, ctx):
        if "death sav" not in low and "death throw" not in low:
            return []
        me = self.speaker_char(ln)
        m = re.search(rf"(?P<who>{self.NAME})\s+(?:rolls|rolled|makes|made|fails|failed|passes|passed)", t, re.I)
        who = self.target(m.group("who"), ln, ctx)[0] if m and m.group("who").lower() not in ("i",) else me
        r = self.st["party"].get(who or "")
        if not r or r["hp"] > 0 or r["dead"]:
            return []
        if "natural 20" in low:
            res = "nat20"
        elif "natural 1" in low:
            res = "nat1"
        elif re.search(r"\b(?:fail|failed|fails|failure)\b", low):
            res = "failure"
        elif re.search(r"\b(?:pass|passed|succeed|succeeded|success|made it)\b", low):
            res = "success"
        else:
            n = re.search(r"\b(\d+)\b", t)
            if not n:
                return []
            v = int(n.group(1))
            res = "nat20" if v == 20 else "nat1" if v == 1 else "success" if v >= 10 else "failure"
        return [self._c("death_save", {"target": who, "result": res}, 0.9, ln, "death saving throw")]

    # ---------------------------------------------------------------- turns / misc
    def _turn(self, ln, t, low, ctx):
        cb = self.st["combat"]
        if not cb["active"]:
            return []
        order = [c for c in turn_order(self.st) if cb["combatants"][c].get("initiative") is not None]
        if not order:
            return []
        nxt = _next_alive(self.st, order, cb["current"])
        if self.is_dm(ln):
            m = (re.search(rf"(?:it'?s\s+)?(?P<who>{self.NAME})'?s\s+turn", t, re.I)
                 or re.search(rf"(?P<who>{self.NAME}),?\s+you'?re\s+up", t, re.I)
                 or re.search(rf"you'?re\s+up,?\s+(?P<who>{self.NAME})", t, re.I)
                 or re.search(rf"next\s+up(?:\s+is)?,?\s+(?P<who>{self.NAME})", t, re.I))
            if m:
                from ..events.play_tools import resolve_creature
                from ..events.tools import ToolContext
                try:
                    who = resolve_creature(ToolContext(self.st, lambda i: None, lambda *a: []), m.group("who"))
                except Exception:
                    return []
                if who == cb["current"]:
                    return []
                if who == nxt:
                    return [self._c("next_turn", {}, 0.92, ln, "the DM called the next turn")]
                return [self._c("set_turn", {"target": who}, 0.86, ln,
                                f"the DM gave the turn to {m.group('who')}, who isn't next in the order")]
            if re.search(r"\b(?:next turn|end of (?:the )?round|moving on)\b", low):
                return [self._c("next_turn", {}, 0.8, ln, "the DM moved on")]
            return []
        me = self.speaker_char(ln)
        if me and me == cb["current"] and re.search(r"\b(?:end|ending|that'?s)\s+(?:of\s+)?my\s+turn\b|\bi'?m\s+done\b", low):
            return [self._c("next_turn", {}, 0.88, ln, "the player ended their turn")]
        return []

    def _inspiration(self, ln, t, low, ctx):
        out = []
        for m in re.finditer(rf"\b(?:give|gives|giving)\s+(?P<who>{self.NAME})\s+(?:heroic\s+)?inspiration|"
                             rf"(?P<who2>{self.NAME})\s+(?:gets|earns|gains|has earned)\s+(?:heroic\s+)?inspiration", t, re.I):
            who, mult = self.target(m.group("who") or m.group("who2"), ln, ctx)
            if who:
                out.append(self._c("set_inspiration", {"target": who, "has": True}, 0.9 if self.is_dm(ln) else 0.6, ln,
                                   "inspiration awarded", mult))
        if re.search(r"\bI(?:'ll|'m going to| will)?\s+(?:use|spend|burn)\s+(?:my\s+)?inspiration", t, re.I) and self.speaker_char(ln):
            out.append(self._c("set_inspiration", {"target": self.speaker_char(ln), "has": False}, 0.9, ln, "inspiration spent"))
        return out

    def _rest(self, ln, t, low, ctx):
        m = re.search(r"\b(?:take|taking|takes|we'?ll take|let'?s take|after)\s+a\s+(short|long)\s+rest\b", low)
        if not m or self.st["combat"]["active"]:
            return []
        return [self._c("rest", {"kind": m.group(1)}, 0.75, ln, f"{m.group(1)} rest mentioned")]

    def _end(self, ln, t, low, ctx):
        if self.st["combat"]["active"] and self.is_dm(ln) and re.search(
                r"\b(?:combat is over|end(?:s|ing)? (?:of )?(?:the )?combat|the fight is over|that'?s the end of the fight)\b", low):
            return [self._c("end_combat", {}, 0.88, ln, "the DM ended the fight")]
        return []

    def _scene(self, ln, t, low, ctx):
        """The DM narrating the party into a place from the adventure ("you descend into the crypt")."""
        if not self.scenes or not self.is_dm(ln) or self.st["combat"]["active"]:
            return []
        move = ARRIVE.search(t)
        if not move or travel_intent(t):
            return []
        cur = self.st.get("adventure", {}).get("scene")
        hit = match_place(t[move.start():], self.scenes, exclude=cur)
        if hit and hit[2] >= 0.75:
            return [self._c("set_scene", {"scene": str(hit[0])}, 0.88, ln, f"the DM narrated the party into {hit[1]}")]
        return []

    def _travel(self, ln, t, low, ctx):
        """Someone at the table proposing to go somewhere ("let's check out the southern farm"): never moves the
        party by itself, it offers the DM a jump to that place."""
        if not self.scenes or self.st["combat"]["active"]:
            return []
        tail = travel_intent(t)
        if not tail:
            return []
        cur = self.st.get("adventure", {}).get("scene")
        # match the words as heard too: name correction can merge "north farm" into a known name
        hits = [h for h in (match_place(x, self.scenes, exclude=cur)
                            for x in (tail, travel_intent(normalize_numbers(ln.get("heard", t))) or "")) if h]
        if not hits:
            return []
        nid, title, score = max(hits, key=lambda h: h[2])
        if any(s["tool"] == "set_scene" and str(s["params"].get("scene")) == str(nid) for s in self.st["suggestions"].values()):
            return []
        p = self.st["people"].get(ln.get("speaker_id") or "")
        who = (p.get("character_name") or p["name"]) if p else "Someone"
        if p and p["role"] == "dm":
            who = "You"
        said = ln.get("heard", t).strip()
        return [self._c("set_scene", {"scene": str(nid)}, 0.55 + 0.1 * score, ln, f"{who}: “{said[:140]}”")]

    # ---------------------------------------------------------------- memory (Phase 6)
    def _npcs(self, ln, t, low, ctx):
        out = []
        for eid, e in (self.st.get("world") or {}).items():
            if e.get("kind") != "npc":
                continue
            names = [e["name"]] + e.get("aliases", [])
            first = e["name"].split()[0]
            if len(first) >= 4 and first.lower() not in COMMON and first not in ("Old", "Captain", "Brother", "Sister", "Lord", "Lady"):
                names.append(first)
            if any(re.search(rf"\b{re.escape(n)}\b", t, re.I) for n in names if n):
                self.npc_mentions.append(eid)
                if not e.get("met"):
                    out.append(self._c("met_npc", {"name": e["name"], "line_id": ln["id"]}, 0.9, ln, f"{e['name']} came up"))
        return out

    def _money(self, ln, t, low, ctx):
        from ..events.memory import coins_to_gp
        if not re.search(r"\b(?:find|found|finds|loot|looted|pocket|reward|rewards|paid|pays|receive|receives|get|gets|got|"
                         r"discover|hand over|hands you|give you|gives you|spend|spent|pay|buy|bought|costs?)\b", low):
            return []
        out = []
        spend = bool(re.search(r"\b(?:spend|spent|pay|pays|buy|bought|costs?)\b", low)) and not re.search(r"\b(?:pays you|paid you)\b", low)
        for m in MONEY_RE.finditer(t):
            gp = coins_to_gp(float(m.group(1).replace(",", "")), m.group(2)) * (-1 if spend else 1)
            out.append(self._c("add_loot", {"gp": round(gp, 2), "note": t[:80]}, 0.88 if self.is_dm(ln) else 0.6, ln,
                               "coins " + ("spent" if spend else "gained")))
        return out

    def _items(self, ln, t, low, ctx):
        if not self.is_dm(ln):
            return []
        m = re.search(r"\byou (?:also )?(?:find|discover|uncover|loot|recover|pull out)\s+(?:a|an|the|some|two|three|\d+)\s+([a-z][a-z' -]{2,40}?)(?:[.,;!]|\s+(?:and|in|on|under|that|which|worth)\b|$)", low)
        if not m:
            return []
        item = m.group(1).strip()
        if MONEY_RE.search(item) or item.split()[0] in ("gold", "silver", "copper", "coins", "coin"):
            return []
        known = srd.name_index("magic_item", self.version).get(item) or srd.name_index("equipment", self.version).get(item)
        return [self._c("add_loot", {"item": item.title() if known else item, "note": t[:80]}, 0.88 if known else 0.7, ln,
                        "item found")]

    def _promises(self, ln, t, low, ctx):
        if re.search(r"\b(?:i|we) (?:promise|swear|vow|give you my word)\b|\bwe'?ll (?:come back|return) for\b", low):
            return [self._c("loose_thread", {"text": t.strip()[:160]}, 0.6, ln, "a promise was made")]
        return []

    # ---------------------------------------------------------------- reference cards
    def _cards(self, ln, t, low) -> list[Card]:
        cards = []
        is_q = t.rstrip().endswith("?") or re.match(
            r"^(?:wait,?\s*|so,?\s*|hold on,?\s*)?(?:can|could|does|do|how|what|is|are|when|if|would|should)\b", low)
        if is_q and len(low.split()) >= 4 and re.search(
                r"\b(?:action|bonus|reaction|attack|grapple|grappl|shove|cover|advantage|disadvantage|prone|opportunity|"
                r"concentrat|spell|slot|save|saving|check|move|movement|dash|dodge|disengage|hide|help|ready|rest|"
                r"hit points|damage|resist|immune|vulnerab|crit|death|stable|unconscious|invisible|range|reach|"
                r"two.weapon|dual|ritual|component|stealth|surprise|initiative|falling|swim|climb|jump|light|dark|"
                r"condition|frightened|charmed|poisoned|restrained|stunned|exhaust)", low):
            hits = srd.search(t, version=self.version, kinds=["rule", "condition", "spell"], limit=3)
            if hits:
                h = hits[0]
                cards.append(Card("rule", h["name"] + (f" ({h['data'].get('parent')})" if h["data"].get("parent") else ""),
                                  h["text"], h["source"], ln["id"], h["version_note"], f"{h['kind']}:{h['key']}",
                                  [{"name": x["name"], "kind": x["kind"], "key": x["key"]} for x in hits[1:]]))
        m = re.search(r"\bcast(?:s|ing)?\s+(?:a\s+|the\s+|my\s+)?(.+)", low)
        if m:
            name = self.find_spell(m.group(1))
            if name:
                e = srd.get_entry("spell", self.spell_names[name], self.version)
                if e:
                    cards.append(Card("spell", e["name"], e["text"], e["source"], ln["id"], e["version_note"], f"spell:{e['key']}"))
        return cards


COMMON = set("""about after again against always another anything around attack attacks before behind being
between bonus bridge castle chapel damage dragon dungeon either enough every falls first flooded forest
further great healing health inside little monster mostly nothing number other people player plenty points
rather really reaction right round saving second should shield should since slashing something spell standing
still sword their there these thing think third those though thought three through throw together tonight
toward trident turns under until water where which while whole wizard words would""".split())


def _known_words(st: dict) -> dict[str, str]:
    """lowercase word → canonical spelling, for names the table is likely to say."""
    words: dict[str, str] = {}

    def add(name: str):
        for w in re.findall(r"[A-Za-z][A-Za-z'-]+", name or ""):
            if len(w) >= 4:
                words.setdefault(re.sub(r"[^a-z]", "", w.lower()), w)
    for ch in st["characters"].values():
        add(ch["name"])
    for p in st["people"].values():
        add(p["name"])
    for c in st["combat"]["combatants"].values():
        add(c.get("base") or c["name"])
    for v in st["vocab"].values():
        if v.get("category") in ("person", "npc", "monster", "place", "faction", "correction"):
            add(v["term"])
    return words


def _next_alive(st, order, current):
    from ..events.play_state import _alive_for_turns
    alive = [c for c in order if _alive_for_turns(st, c)]
    if not alive:
        return None
    if current not in order:
        return alive[0]
    i = order.index(current)
    for c in order[i + 1:] + order[:i + 1]:
        if c in alive:
            return c
    return None


def _dedupe(cands: list[Candidate]) -> list[Candidate]:
    out, seen = [], set()
    for c in cands:
        key = (c.tool, tuple(sorted((k, str(v).lower()) for k, v in c.params.items())), tuple(c.line_ids))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def all_monsters_down(st: dict) -> bool:
    ms = [c for c in st["combat"]["combatants"].values() if c.get("kind") == "monster"]
    return bool(ms) and all(c.get("defeated") for c in ms)


__all__ = ["Extractor", "Candidate", "Card", "all_monsters_down", "_rec"]

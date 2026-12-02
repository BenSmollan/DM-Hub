"""Matching what people say to places in the adventure, forgivingly.

"the north farm" → "The Northern Farm", "Raltar's camp" → "Raltar", "area 3" → "3. Bell Tower",
"the residential bit" → "The Residential Area". Used for the DM narrating arrivals and for the players saying
where they want to go.
"""
from __future__ import annotations

import re

STOP = {"the", "a", "an", "of", "to", "at", "in", "on", "and", "into", "inside", "back", "over", "up", "down",
        "area", "room", "part", "chapter", "section", "place", "there", "that", "this", "our", "my", "your", "s"}

# "we want to go to…", "let's head over to…", "can we check out…", "I'd like to visit…"
INTENT = re.compile(
    r"\b(?:let'?s|lets|we(?:'ll|'d| will| would| should| could| can| want to| wanna| need to| have to| gotta| are going to| go| head)?|"
    r"i(?:'ll|'d like to| want to| wanna| think we should| say we)|can we|could we|shall we|should we|how about we|why don'?t we|"
    r"maybe we)\s+(?:\w+\s+){0,2}?"
    r"(?:go|goes|going|head|heading|travel|walk|ride|run|return|sneak|move|hike|journey|get|"
    r"check(?:\s+out)?|visit|explore|investigate|search|look\s+(?:at|around|in|into)|make\s+(?:our|my)\s+way|try|"
    r"follow|track)\b", re.I)
ARRIVE = re.compile(
    r"\b(?:you|the party|we)\s+(?:\w+\s+)?(?:enter|enters|go|head|arrive|reach|climb|descend|step|walk|make your way|come|"
    r"return|wade|push|follow|find yourselves|are now|cross)\w*\b|\bback (?:in|at|to)\b", re.I)


def _stem(w: str) -> str:
    w = w.lower().strip("'’")
    w = re.sub(r"'s$|’s$", "", w)
    for suf in ("ern", "ies", "es", "s", "ing"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9'’]+", text.lower()) if w not in STOP and _stem(w) not in STOP]


def place_name(title: str) -> str:
    """'3. Bell Tower' → 'Bell Tower', 'Area A2: Crypt' → 'Crypt'."""
    return re.sub(r"^(?:(?:area|room)\s+)?[A-Z]?\d{1,3}[a-z]?[.:)]\s*", "", title, flags=re.I).strip() or title


def match_place(spoken: str, scenes: list[tuple[int, str]], exclude: int | None = None) -> tuple[int, str, float] | None:
    """Best place mentioned in `spoken`, with a score 0–1, or None."""
    low = spoken.lower()
    m = re.search(r"\b(?:area|room)\s+([a-z]?\d{1,3}[a-z]?)\b", low)
    if m:
        for nid, title in scenes:
            if nid != exclude and re.match(rf"^(?:(?:area|room)\s+)?{re.escape(m.group(1))}[.:)]", title.lower()):
                return nid, title, 1.0
    said = set(words(spoken))
    if not said:
        return None
    best = None
    for nid, title in scenes:
        if nid == exclude:
            continue
        want = words(place_name(title))
        if not want:
            continue
        hit = [w for w in want if w in said]
        if not hit or not any(len(w) >= 4 for w in hit):
            continue
        score = len(hit) / len(want)
        if len(want) == 1 and not re.search(rf"\b{re.escape(place_name(title).lower())}", low):
            score *= 0.9
        key = (score, len(hit), len(title))
        if score >= 0.6 and (best is None or key > best[0]):
            best = (key, nid, title)
    return (best[1], best[2], best[0][0]) if best else None


def travel_intent(text: str) -> str | None:
    """The part of a line after 'we want to go…', or None if nobody is proposing to go anywhere."""
    m = INTENT.search(text)
    return text[m.start():] if m else None

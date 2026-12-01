"""Spoken numbers → ints ("twenty-one", "a seventeen", "nat 20", "eleven")."""
from __future__ import annotations

import re

UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
         "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
WORD = "|".join(sorted(list(UNITS) + list(TENS), key=len, reverse=True))
NUM_RE = re.compile(rf"\b(?:\d+|(?:{WORD})(?:[\s-]+(?:{WORD}))?(?:\s+hundred(?:\s+(?:and\s+)?(?:{WORD})(?:[\s-]+(?:{WORD}))?)?)?)\b", re.I)


def words_to_int(s: str) -> int | None:
    s = s.lower().strip()
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for tok in re.split(r"[\s-]+", s.replace(" and ", " ")):
        if tok in UNITS:
            cur += UNITS[tok]
        elif tok in TENS:
            cur += TENS[tok]
        elif tok == "hundred":
            cur = max(cur, 1) * 100
        else:
            return None
    return total + cur


def normalize_numbers(text: str) -> str:
    """Replace spoken numbers with digits so patterns only need \\d+."""
    def rep(m: re.Match) -> str:
        n = words_to_int(m.group(0))
        return str(n) if n is not None else m.group(0)
    out = NUM_RE.sub(rep, text)
    return re.sub(r"\bnat(?:ural)?\s+(\d+)", r"natural \1", out, flags=re.I)

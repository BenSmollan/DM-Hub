"""Encounter difficulty: the 2014 DMG method (XP thresholds × monster-count multiplier) and the
2024 DMG method (XP budget per character, no multiplier). Pure functions; see tests/test_encounters.py.
"""
from __future__ import annotations

from collections import Counter
from fractions import Fraction

CR_XP = {0: 10, 0.125: 25, 0.25: 50, 0.5: 100, 1: 200, 2: 450, 3: 700, 4: 1100, 5: 1800, 6: 2300, 7: 2900, 8: 3900,
         9: 5000, 10: 5900, 11: 7200, 12: 8400, 13: 10000, 14: 11500, 15: 13000, 16: 15000, 17: 18000, 18: 20000,
         19: 22000, 20: 25000, 21: 33000, 22: 41000, 23: 50000, 24: 62000, 25: 75000, 26: 90000, 27: 105000,
         28: 120000, 29: 135000, 30: 155000}

# 2014: easy, medium, hard, deadly per character
T2014 = {1: (25, 50, 75, 100), 2: (50, 100, 150, 200), 3: (75, 150, 225, 400), 4: (125, 250, 375, 500),
         5: (250, 500, 750, 1100), 6: (300, 600, 900, 1400), 7: (350, 750, 1100, 1700), 8: (450, 900, 1400, 2100),
         9: (550, 1100, 1600, 2400), 10: (600, 1200, 1900, 2800), 11: (800, 1600, 2400, 3600),
         12: (1000, 2000, 3000, 4500), 13: (1100, 2200, 3400, 5100), 14: (1250, 2500, 3800, 5700),
         15: (1400, 2800, 4300, 6400), 16: (1600, 3200, 4800, 7200), 17: (2000, 3900, 5900, 8800),
         18: (2100, 4200, 6300, 9500), 19: (2400, 4900, 7300, 10900), 20: (2800, 5700, 8500, 12700)}
MULT_STEPS = [0.5, 1, 1.5, 2, 2.5, 3, 4, 5]

# 2024: low, moderate, high per character
T2024 = {1: (50, 75, 100), 2: (100, 150, 200), 3: (150, 225, 400), 4: (250, 375, 500), 5: (500, 750, 1100),
         6: (600, 1000, 1400), 7: (750, 1300, 1700), 8: (1000, 1700, 2100), 9: (1300, 2000, 2600),
         10: (1600, 2300, 3100), 11: (1900, 2900, 4100), 12: (2200, 3700, 4700), 13: (2600, 4200, 5400),
         14: (2900, 4900, 6200), 15: (3300, 5400, 7800), 16: (3800, 6100, 9800), 17: (4500, 7200, 11700),
         18: (5000, 8700, 14200), 19: (5500, 10700, 17200), 20: (6400, 13200, 22000)}


def parse_cr(cr) -> float:
    if isinstance(cr, str):
        return float(Fraction(cr.strip()))
    return float(cr)


def cr_xp(cr) -> int:
    return CR_XP.get(parse_cr(cr), 0)


def multiplier(n_monsters: int, n_pcs: int) -> float:
    idx = 1 if n_monsters <= 1 else 2 if n_monsters == 2 else 3 if n_monsters <= 6 else 4 if n_monsters <= 10 \
        else 5 if n_monsters <= 14 else 6
    if n_pcs < 3:
        idx += 1
    elif n_pcs >= 6:
        idx -= 1
    return MULT_STEPS[max(0, min(len(MULT_STEPS) - 1, idx))]


def _clamp(level: int) -> int:
    return max(1, min(20, int(level)))


def evaluate(party_levels: list[int], monsters: list[dict], method: str = "2014") -> dict:
    """monsters: [{"name", "cr", "xp"?}] (one entry per creature). Returns difficulty with reasons."""
    levels = [_clamp(lv) for lv in party_levels] or [1]
    n_pcs, n_mon = len(levels), len(monsters)
    xps = [m.get("xp") or cr_xp(m.get("cr", 0)) for m in monsters]
    base = sum(xps)
    reasons: list[str] = []
    if method == "2024":
        bands = ["low", "moderate", "high"]
        budget = [sum(T2024[lv][i] for lv in levels) for i in range(3)]
        adjusted = base
        label = "trivial"
        for name, b in zip(bands, budget):
            if adjusted >= b:
                label = name
        if adjusted > budget[2] * 1.5:
            label = "beyond high"
        thresholds = dict(zip(bands, budget))
    else:
        bands = ["easy", "medium", "hard", "deadly"]
        budget = [sum(T2014[lv][i] for lv in levels) for i in range(4)]
        mult = multiplier(n_mon, n_pcs) if n_mon else 1
        adjusted = int(base * mult)
        label = "trivial"
        for name, b in zip(bands, budget):
            if adjusted >= b:
                label = name
        thresholds = dict(zip(bands, budget))
        if n_mon > 1:
            reasons.append(f"{n_mon} monsters → ×{mult} multiplier" + (" (small party)" if n_pcs < 3 else
                                                                     " (large party)" if n_pcs >= 6 else ""))
    avg_level = sum(levels) / n_pcs
    strong = False
    if monsters:
        top = max(monsters, key=lambda m: parse_cr(m.get("cr", 0)))
        strong = parse_cr(top.get("cr", 0)) > avg_level + 0.5
        if strong:
            reasons.append(f"{top['name']} (CR {top.get('cr')}) is well above the party's level: one bad round can drop a PC")
    if n_mon >= 2 * n_pcs:
        reasons.append(f"the monsters outnumber the party {n_mon} to {n_pcs}: action economy favours them")
    elif n_mon == 1 and n_pcs >= 4 and label in ("hard", "deadly", "high") and not strong:
        reasons.append("a lone monster gets one turn per round against the party's four or more; it may be easier than the number says")
    if label in ("trivial", "easy", "low") and not reasons:
        reasons.append("the party should handle this without spending many resources")
    return {"method": method, "base_xp": base, "adjusted_xp": adjusted, "difficulty": label,
            "thresholds": thresholds, "reasons": reasons, "party_size": n_pcs, "monsters": n_mon,
            "xp_per_pc": base // n_pcs if n_pcs else base}


def scale_suggestions(party_levels: list[int], monsters: list[dict], method: str = "2014") -> list[dict]:
    """How many of the most common monster to add/remove to reach each difficulty band."""
    if not monsters:
        return []
    counts = Counter(m["name"] for m in monsters)
    common = counts.most_common(1)[0][0]
    unit = next(m for m in monsters if m["name"] == common)
    best: dict[str, int] = {}
    for delta in range(-counts[common], 9):
        trial = list(monsters)
        if delta < 0:
            for _ in range(-delta):
                trial.remove(next(m for m in trial if m["name"] == common))
        else:
            trial += [unit] * delta
        if not trial:
            continue
        d = evaluate(party_levels, trial, method)["difficulty"]
        if d not in best or abs(delta) < abs(best[d]):
            best[d] = delta
    order = ["trivial", "easy", "low", "medium", "moderate", "hard", "high", "deadly", "beyond high"]
    return [{"difficulty": d, "change": best[d], "monster": common,
             "label": "as is" if best[d] == 0 else f"{'+' if best[d] > 0 else ''}{best[d]} {common}"}
            for d in sorted(best, key=order.index)]

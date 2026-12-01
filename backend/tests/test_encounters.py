from app.encounters import cr_xp, evaluate, multiplier, scale_suggestions


def test_cr_xp():
    assert cr_xp("1/4") == 50 and cr_xp(0.5) == 100 and cr_xp(5) == 1800 and cr_xp("30") == 155000


def test_multiplier_party_size_adjustment():
    assert multiplier(1, 4) == 1 and multiplier(2, 4) == 1.5 and multiplier(4, 4) == 2 and multiplier(8, 4) == 2.5
    assert multiplier(1, 2) == 1.5      # small party: one step up
    assert multiplier(4, 6) == 1.5      # large party: one step down
    assert multiplier(15, 4) == 4


def test_2014_dmg_example():
    # DMG p.82 style: four level-3 PCs vs 1 bugbear (200) + 3 hobgoblins (100 each) = 500 base, ×2 = 1000 → deadly? thresholds hard 900, deadly 1600
    r = evaluate([3, 3, 3, 3], [{"name": "Bugbear", "cr": 1}] + [{"name": "Hobgoblin", "cr": 0.5}] * 3)
    assert r["base_xp"] == 500 and r["adjusted_xp"] == 1000 and r["difficulty"] == "hard"
    assert r["thresholds"] == {"easy": 300, "medium": 600, "hard": 900, "deadly": 1600}


def test_2024_budget():
    r = evaluate([5, 5, 5, 5], [{"name": "Ogre", "cr": 2}] * 4, method="2024")
    assert r["thresholds"] == {"low": 2000, "moderate": 3000, "high": 4400}
    assert r["base_xp"] == 1800 and r["difficulty"] == "trivial"
    assert evaluate([5] * 4, [{"name": "Troll", "cr": 5}] * 2, method="2024")["difficulty"] == "moderate"


def test_reasons_and_scaling():
    r = evaluate([2, 2, 2], [{"name": "Goblin", "cr": 0.25}] * 6)
    assert any("outnumber" in x for x in r["reasons"])
    r = evaluate([1, 1, 1, 1], [{"name": "Ogre", "cr": 2}])
    assert any("well above" in x for x in r["reasons"])
    sc = scale_suggestions([3, 3, 3, 3], [{"name": "Goblin", "cr": 0.25}] * 4)
    assert sc[0]["change"] < 0 and {s["difficulty"] for s in sc} >= {"easy", "medium", "hard", "deadly"}

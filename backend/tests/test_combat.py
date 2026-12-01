"""Combat and party rules through the real tool API (the same path the listener will use)."""


def tool(client, name, **params):
    r = client.post(f"/api/tools/{name}", json=params)
    assert r.status_code == 200, r.text
    return r.json()["group_id"]


def err(client, name, **params):
    r = client.post(f"/api/tools/{name}", json=params)
    assert r.status_code == 400, r.text
    return r.json()["error"]


def state(client):
    return client.get("/api/state").json()


def cb(client, cid):
    return state(client)["combat"]["combatants"][cid]


def party(client, cid):
    return state(client)["party"][cid]


def test_demo_party_is_seeded(client):
    st = state(client)
    assert set(st["characters"]) == {"thorin", "lia", "aldric"}
    assert st["party"]["lia"]["hp"] == 21 and st["characters"]["aldric"]["spell_slots"] == {"1": 4, "2": 2}
    assert st["characters"]["thorin"]["passive_perception"] == 13


def test_full_fight(client):
    tool(client, "start_combat", monsters=["2 goblins"])
    st = state(client)
    assert {"goblin-1", "goblin-2", "thorin", "lia", "aldric"} == set(st["combat"]["combatants"])
    assert cb(client, "goblin-1")["name"] == "Goblin 1" and cb(client, "goblin-1")["hp"] == 7
    # group initiative: one roll for both goblins
    tool(client, "set_initiative", target="goblin 1", value=14)
    assert cb(client, "goblin-2")["initiative"] == 14
    for who, v in (("Thorin", 19), ("Lia", 12), ("Priya", 12), ("aldric", 8)):
        tool(client, "set_initiative", target=who, value=v)
    tool(client, "next_turn")
    assert state(client)["combat"]["current"] == "thorin"
    # damage: name resolution, HP floor, defeat
    assert "could be" in err(client, "apply_damage", target="the goblin", amount=5)   # two goblins: ambiguous
    tool(client, "apply_damage", target="goblin 2", amount=11, damage_type="slashing")
    assert cb(client, "goblin-2")["hp"] == 0 and cb(client, "goblin-2")["defeated"]
    tool(client, "apply_damage", target="the goblin", amount=3)                       # only one left alive now
    assert cb(client, "goblin-1")["hp"] == 4
    tool(client, "next_turn")
    assert state(client)["combat"]["current"] == "goblin-1"                            # defeated goblin 2 is skipped
    tool(client, "next_turn")
    tool(client, "next_turn")
    tool(client, "next_turn")
    s = state(client)
    assert s["combat"]["round"] == 2 and s["combat"]["current"] == "thorin"
    end = client.post("/api/tools/end_combat", json={}).json()
    assert end["ok"]
    acts = client.get("/api/actions").json()
    assert "50 XP" in acts[-1]["summaries"][0]


def test_dying_death_saves_and_undo_replay(client):
    tool(client, "start_combat")
    g_heal = None
    tool(client, "apply_damage", target="Lia", amount=15)
    g_heal = tool(client, "heal", target="Lia", amount=5)
    tool(client, "apply_damage", target="Lia", amount=11)       # 21-15+5-11 = 0 → dying
    p = party(client, "lia")
    assert p["hp"] == 0 and any(c["name"] == "unconscious" for c in p["conditions"])
    tool(client, "death_save", target="Lia", result="failure")
    tool(client, "apply_damage", target="Lia", amount=3, critical=True)   # crit while down: two failures → dead
    assert party(client, "lia")["dead"]
    # undo the *earlier* heal: replay recomputes later damage from the new starting point
    tool(client, "undo", group_id=g_heal)
    p = party(client, "lia")
    assert p["dead"]  # 21-15-11 → 0 with 5 overflow, then fail + crit → dead either way
    tool(client, "undo")  # restore the heal (redo)
    tool(client, "set_hp", target="Lia", hp=4)  # DM override revives
    p = party(client, "lia")
    assert p["hp"] == 4 and not p["dead"] and not p["conditions"]


def test_massive_damage_and_nat20(client):
    tool(client, "apply_damage", target="Thorin", amount=31 + 31)   # 0 HP with overflow ≥ max → instant death
    assert party(client, "thorin")["dead"]
    tool(client, "apply_damage", target="Aldric", amount=24)
    tool(client, "death_save", target="Aldric", result="nat20")
    assert party(client, "aldric")["hp"] == 1


def test_resistance_immunity_and_concentration_prompt(client):
    tool(client, "start_combat", monsters=["adult red dragon"])
    d = cb(client, "adult-red-dragon-1")
    assert d["hp"] == 256 and d["recharge"] == {"Fire Breath": True}
    tool(client, "apply_damage", target="dragon", amount=20, damage_type="fire")
    assert cb(client, "adult-red-dragon-1")["hp"] == 256                    # immune
    tool(client, "apply_damage", target="Thorin", amount=10, damage_type="poison")
    assert party(client, "thorin")["hp"] == 26                            # dwarf: resistant
    tool(client, "set_concentration", target="Aldric", spell="Bless")
    tool(client, "apply_damage", target="Aldric", amount=24 - 2)
    prompts = list(state(client)["prompts"].values())
    assert prompts and prompts[0]["kind"] == "concentration" and prompts[0]["data"]["dc"] == 11
    tool(client, "set_concentration", target="Aldric", spell=None)       # failed the save
    assert not state(client)["prompts"]
    # legendary: 3 per round, regained at the start of its turn; recharge prompt at its turn
    tool(client, "use_legendary_action", target="dragon", cost=2)
    assert "only has 1" in err(client, "use_legendary_action", target="dragon", cost=2)
    tool(client, "set_recharge", target="dragon", action="fire breath", available=False)
    tool(client, "set_initiative", target="dragon", value=20)
    tool(client, "next_turn")
    s = state(client)
    assert s["combat"]["current"] == "adult-red-dragon-1" and cb(client, "adult-red-dragon-1")["legendary_used"] == 0
    assert any(p["kind"] == "recharge" and "Fire Breath (5–6)" in p["text"] for p in s["prompts"].values())
    tool(client, "use_legendary_resistance", target="dragon")
    assert cb(client, "adult-red-dragon-1")["lr_used"] == 1


def test_condition_duration_expires(client):
    tool(client, "start_combat", monsters=["goblin"])
    tool(client, "set_initiative", target="goblin", value=10)
    tool(client, "set_initiative", target="Lia", value=15)
    tool(client, "set_condition", target="goblin", condition="frightened", rounds=1)
    tool(client, "next_turn")          # Lia
    assert cb(client, "goblin-1")["conditions"][0]["name"] == "frightened"
    tool(client, "next_turn")          # goblin's turn starts: 1 round elapsed → expires
    s = state(client)
    assert not cb(client, "goblin-1")["conditions"] and any("frightened ended" in p["text"] for p in s["prompts"].values())


def test_resources_rest_and_validation(client):
    tool(client, "use_spell_slot", target="Aldric", level=2)
    tool(client, "use_spell_slot", target="Aldric", level=2)
    assert "no level-2 slots left" in err(client, "use_spell_slot", target="Aldric", level=2)
    tool(client, "use_resource", target="Thorin", resource="action surge")
    tool(client, "set_inspiration", target="Lia")
    tool(client, "apply_damage", target="Thorin", amount=10)
    tool(client, "rest", kind="short")
    p = party(client, "thorin")
    assert p["resources_used"]["Action Surge"] == 0 and p["hp"] == 21    # short rest: resources, not HP
    assert party(client, "aldric")["slots_used"]["2"] == 2
    tool(client, "rest", kind="long")
    assert party(client, "thorin")["hp"] == 31 and party(client, "aldric")["slots_used"] == {}
    assert party(client, "lia")["inspiration"]                          # inspiration survives rests


def test_custom_monster_and_encounter_report(client):
    assert "not in the SRD" in err(client, "add_monsters", monster="Grung the Terrible")
    tool(client, "start_combat")
    tool(client, "add_monsters", monster="Grung the Terrible", hp=30, ac=14, cr="2")
    tool(client, "add_monsters", monster="goblin", count=3)
    tool(client, "set_hp", target="Grung", hp=5)
    assert cb(client, "grung-the-terrible-1")["hp"] == 5
    rep = client.get("/api/encounter").json()
    assert rep["monsters"] == 4 and rep["base_xp"] == 600 and rep["adjusted_xp"] == 1200 and rep["difficulty"] == "deadly"
    assert rep["scaling"]


def test_rules_search_api(client):
    hits = client.get("/api/rules/search", params={"q": "how does grappling work"}).json()
    assert hits[0]["source"].startswith("SRD 5.1") and "grappl" in hits[0]["name"].lower()


def test_turn_reminders_for_conditions_and_lair(client):
    tool(client, "start_combat", monsters=["goblin"])
    tool(client, "set_initiative", target="goblin", value=10)
    tool(client, "set_initiative", target="Lia", value=15)
    tool(client, "set_condition", target="Lia", condition="poisoned")
    tool(client, "edit_monster", target="goblin", lair=True)
    tool(client, "next_turn")                                   # Lia's turn: poisoned reminder
    texts = [p["text"] for p in state(client)["prompts"].values()]
    assert any("disadvantage on attack rolls" in t for t in texts)
    tool(client, "next_turn")                                   # goblin
    tool(client, "next_turn")                                   # wraps to round 2: lair reminder
    assert any(p["kind"] == "lair" for p in state(client)["prompts"].values())

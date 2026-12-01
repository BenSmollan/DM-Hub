"""Phase 4: encounters from the adventure — stat block resolution, difficulty, editing, custom stat blocks, start."""
import time

import pytest
from make_adventure_pdf import build


@pytest.fixture
def adv(client):
    aid = client.post("/api/adventures", content=build(), headers={"x-filename": "sunken_chapel.pdf"}).json()["id"]
    for _ in range(300):
        a = next(a for a in client.get("/api/adventures").json() if a["id"] == aid)
        if a["status"] == "ready":
            return aid
        time.sleep(0.1)
    raise AssertionError(a)


def enc(client, title):
    return next(e for e in client.get("/api/encounters").json() if e["title"] == title)


def tool(client, tool_name, **p):
    return client.post(f"/api/tools/{tool_name}", json=p)


def test_encounters_resolve_book_and_srd_stat_blocks(client, adv):
    nave, crypt = enc(client, "1. Flooded Nave"), enc(client, "2. Crypt")
    assert nave["monsters"][0] | {} == {"name": "Sahuagin", "count": 2, "resolved": "srd", "cr": 0.5, "xp": 100, "ac": 12, "hp": 22}
    assert crypt["monsters"][0]["resolved"] == "book" and crypt["monsters"][0]["hp"] == 22   # the book's own stat block
    assert nave["party_levels"] == [3, 3, 3]
    d = nave["difficulty"]
    assert d["base_xp"] == 200 and d["adjusted_xp"] == 300 and d["difficulty"] == "easy"
    assert any(s["difficulty"] == "hard" for s in nave["scaling"])
    assert "drowned-acolyte" in client.get("/api/bestiary").json()


def test_edit_counts_custom_monster_and_start(client, adv):
    nave = enc(client, "1. Flooded Nave")
    r = tool(client, "edit_adventure_node", node_id=nave["node_id"],
             encounter={"monsters": [{"name": "Sahuagin", "count": 4}, {"name": "Reef Shark Swarm", "count": 1}],
                        "terrain": "Waist-deep water: difficult terrain"})
    assert r.status_code == 200
    e = enc(client, "1. Flooded Nave")
    assert e["unresolved"] == ["Reef Shark Swarm"] and e["terrain"].startswith("Waist-deep")
    err = tool(client, "start_encounter", node_id=nave["node_id"])
    assert err.status_code == 400 and "Reef Shark Swarm" in err.json()["error"]
    assert tool(client, "save_statblock", name="Reef Shark Swarm", ac=13, hp=36, cr="2",
                actions=[{"name": "Bites", "desc": "+5 to hit, 2d8 piercing"}], resistances=["Piercing"]).status_code == 200
    e = enc(client, "1. Flooded Nave")
    assert not e["unresolved"] and e["difficulty"]["base_xp"] == 4 * 100 + 450
    assert tool(client, "start_encounter", node_id=nave["node_id"]).status_code == 200
    st = client.get("/api/state").json()
    cs = st["combat"]["combatants"]
    assert st["combat"]["active"] and sum(1 for c in cs.values() if c.get("base") == "Sahuagin") == 4
    shark = next(c for c in cs.values() if c.get("base") == "Reef Shark Swarm")
    assert shark["hp"] == 36 and shark["statblock"]["resistances"] == ["piercing"]
    assert st["adventure"]["scene_title"] == "1. Flooded Nave"
    assert any(p["kind"] == "tactics" and "difficult terrain" in p["text"] for p in st["prompts"].values())
    # the whole encounter start is one undo step
    tool(client, "undo")
    st = client.get("/api/state").json()
    assert not st["combat"]["active"] and not st["combat"]["combatants"]


def test_book_stat_block_used_in_fight(client, adv):
    crypt = enc(client, "2. Crypt")
    assert tool(client, "start_encounter", node_id=crypt["node_id"]).status_code == 200
    acolyte = next(c for c in client.get("/api/state").json()["combat"]["combatants"].values() if c.get("kind") == "monster")
    assert acolyte["name"] == "Drowned Acolyte" and acolyte["ac"] == 12 and acolyte["hp"] == 22
    assert acolyte["statblock"]["actions"][0]["name"] == "Grasping Hands"


def test_live_evaluate(client, adv):
    r = client.post("/api/encounters/evaluate", json={"monsters": [{"name": "goblin", "count": 6}], "method": "2024"}).json()
    assert r["difficulty"]["method"] == "2024" and r["difficulty"]["base_xp"] == 300

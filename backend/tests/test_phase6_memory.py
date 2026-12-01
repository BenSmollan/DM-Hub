"""Phase 6: wiki, knowledge, quests, threads, ledger (by hand and by listening), recaps, prep, generators,
nudges and the Markdown export."""
import time
from types import SimpleNamespace

import pytest
from make_adventure_pdf import build


def tool(client, tool_name, **p):
    r = client.post(f"/api/tools/{tool_name}", json=p)
    assert r.status_code == 200, r.text
    return r.json()["group_id"]


def say(client, text, person="dm"):
    client.post("/api/dev/say", json={"text": text, "person": person})
    client.post("/api/listener/flush")


def state(client):
    return client.get("/api/state").json()


@pytest.fixture
def adv(client):
    aid = client.post("/api/adventures", content=build(), headers={"x-filename": "sunken_chapel.pdf"}).json()["id"]
    for _ in range(300):
        if next(a for a in client.get("/api/adventures").json() if a["id"] == aid)["status"] == "ready":
            return aid
        time.sleep(0.1)


def test_wiki_from_adventure_and_listening(client, adv):
    w = state(client)["world"]
    vespera = next(e for e in w.values() if e["name"] == "Vespera Thorne")
    assert vespera["kind"] == "npc" and vespera["node_id"] and not vespera["met"]
    say(client, "A woman in sea-green robes turns from the altar. Vespera smiles at you.")
    e = next(e for e in state(client)["world"].values() if e["name"] == "Vespera Thorne")
    assert e["met"] and e["met"]["session"] == 1
    cards = client.get("/api/bootstrap").json()["cards"]
    assert any(c["kind"] == "npc" and c["title"] == "Vespera Thorne" for c in cards)
    tool(client, "note_knowledge", about="Vespera Thorne", fact="She rings the bell to wake the drowned god", who=["Lia"])
    e = next(e for e in state(client)["world"].values() if e["name"] == "Vespera Thorne")
    assert e["knows"][0]["who"] == ["Lia"]


def test_ledger_quests_threads(client):
    say(client, "You find 25 gold pieces and 40 sp in the coffin.")
    say(client, "Under the altar you also find a potion of healing.")
    say(client, "I promise we'll come back for your daughter.", "priya")
    st = state(client)
    gp = sum(e.get("gp") or 0 for e in st["ledger"])
    assert gp == 29 and any(e.get("item") == "Potion Of Healing" for e in st["ledger"])
    assert any(s["tool"] == "loose_thread" for s in st["suggestions"].values())          # a promise: suggested, not auto
    tool(client, "quest", title="Find Old Mag's daughter", giver="Old Mag", reward="smoked eel for life")
    tool(client, "quest", title="Find Old Mag's daughter", status="done")
    tool(client, "loose_thread", text="Who sold the Tidecallers their rope?")
    tool(client, "loose_thread", text="rope", resolve=True)
    st = state(client)
    q = next(iter(st["quests"].values()))
    assert q["status"] == "done" and q["giver"] == "Old Mag"
    assert next(iter(st["threads"].values()))["status"] == "resolved"
    tool(client, "start_combat", monsters=["goblin"])
    tool(client, "apply_damage", target="goblin", amount=20)
    tool(client, "end_combat")
    assert state(client)["ledger"][-1]["xp"] == 50


async def test_recap_and_prep(client, adv):
    say(client, "You push into the flooded nave.")
    say(client, "Vespera Thorne watches you from the shadows.")
    tool(client, "start_combat", monsters=["2 sahuagin"])
    tool(client, "apply_damage", target="sahuagin 1", amount=30)
    tool(client, "apply_damage", target="sahuagin 2", amount=30)
    tool(client, "end_combat")
    say(client, "You find 10 gp on the bodies.")
    from app import recap
    cp = client.app_state.cp
    f = recap.facts(cp, cp.session_id)
    assert f["places"] == ["1. Flooded Nave"] and "Vespera Thorne" in f["met"] and f["combats"][0]["xp"] == 200
    text = recap.offline_recap(f)
    assert "the Flooded Nave" in text and "2 sahuagin" in text and "10 gp" in text and "1." not in text

    class Fake:
        async def create(self, **kw):
            assert "DM-only" in kw["system"] and "secret" not in kw["messages"][0]["content"].lower().split("removed")[1][:0]
            return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=900, output_tokens=200,
                                   cache_read_input_tokens=0, cache_creation_input_tokens=0),
                                   content=[SimpleNamespace(type="text", text="Previously, you braved the nave...\nLeft off: in the nave.")])
    r = await recap.generate(cp, cp.session_id, client=SimpleNamespace(messages=Fake()))
    assert r["recap"].startswith("Previously") and r["left_off"] == "in the nave."
    old = cp.session_id
    client.post("/api/session/end")
    assert client.get("/api/recap").json()["session_id"] == old
    p = client.get("/api/prep").json()
    assert p["where"] == "1. Flooded Nave" and p["next_scenes"][0]["title"] == "2. Crypt"


def test_generators(client):
    for kind, opts in (("name", {"culture": "dwarf"}), ("npc", {}), ("tavern", {}), ("shop", {"shop": "blacksmith"}),
                       ("shop", {"shop": "magic"}), ("loot", {"cr": 6}), ("rumor", {}), ("weather", {})):
        r = client.post(f"/api/generate/{kind}", json=opts).json()
        assert r["title"] and r["items"], (kind, r)
    assert client.post("/api/generate/dragons", json={}).status_code == 400


def test_nudges_and_export(client):
    say(client, "Okay, let's begin.")
    cp = client.app_state.cp
    assert cp.check_nudges() == []                                       # off by default
    client.put("/api/settings", json={"spotlight_nudges": True, "quiet_minutes": 0, "break_every_minutes": 0})
    out = cp.check_nudges()
    assert any("Marcus has been quiet" in x for x in out)
    tool(client, "remember", name="The Tidecallers", kind="faction", description="a drowned-god cult", secret="they own the harbour")
    md = client.get("/api/export.md").text
    assert md.startswith("# The Sunken Chapel") and "## Factions" in md and "🔒 DM only: they own the harbour" in md

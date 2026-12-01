"""Adventure ingestion (layout pass), scene tracking and the Claude merge, on a generated test PDF."""
import time
from types import SimpleNamespace

from make_adventure_pdf import build

import pytest


@pytest.fixture
def adventure(client):
    r = client.post("/api/adventures", content=build(), headers={"x-filename": "sunken_chapel.pdf",
                                                                 "content-type": "application/pdf"})
    aid = r.json()["id"]
    deadline = time.time() + 30
    while time.time() < deadline:
        a = next(a for a in client.get("/api/adventures").json() if a["id"] == aid)
        if a["status"] in ("ready", "error"):
            break
        time.sleep(0.1)
    assert a["status"] == "ready", a["message"]
    return aid


def by_title(nodes, title):
    return next(n for n in nodes if n["title"] == title)


def test_outline(client, adventure):
    o = client.get(f"/api/adventures/{adventure}").json()
    nodes = o["nodes"]
    assert o["adventure"]["title"] == "The Sunken Chapel" and o["adventure"]["pages"] == 5
    kinds = {(n["kind"], n["title"]) for n in nodes}
    assert {("chapter", "Chapter 1: Saltmere"), ("room", "1. Flooded Nave"), ("room", "2. Crypt"), ("room", "3. Bell Tower"),
            ("npc", "Old Mag"), ("npc", "Vespera Thorne"), ("statblock", "Drowned Acolyte"), ("treasure", "Treasure"),
            ("secret", "Secret")} <= kinds
    nave = by_title(nodes, "1. Flooded Nave")
    assert nave["page_start"] == 3 and nave["data"]["monsters"][0] == {"name": "Sahuagin", "count": 2, "source": "srd", "ref": "sahuagin"}
    ra = next(n for n in nodes if n["kind"] == "read_aloud")
    assert ra["parent_id"] == nave["id"] and ra["body"].startswith("Cold seawater")
    crypt = by_title(nodes, "2. Crypt")
    assert crypt["data"]["monsters"][0]["name"] == "Drowned Acolyte"          # the adventure's own stat block
    sb = by_title(nodes, "Drowned Acolyte")["data"]["statblock"]
    assert (sb["ac"], sb["hp"], sb["cr"], sb["abilities"]["dex"]) == (12, 22, "1", 14)
    assert any(n["kind"] == "map" for n in nodes)
    assert len([n for n in nodes if n["kind"] == "hook"]) == 2
    vocab = client.get("/api/state").json()["vocab"]
    assert "drowned acolyte" in vocab and "bell tower" in vocab and vocab["old mag"]["source"] in ("adventure", "seed")


def test_scene_tracking_and_next(client, adventure):
    def say(t):
        client.post("/api/dev/say", json={"text": t, "person": "dm"})
        client.post("/api/listener/flush")
    st = client.get("/api/state").json()
    assert st["adventure"]["active"] == adventure
    nxt = client.get(f"/api/adventures/{adventure}/next").json()
    assert nxt[0]["why"] == "start here"
    say("You wade through the cold water and push open the doors of the flooded nave.")
    st = client.get("/api/state").json()
    assert st["adventure"]["scene_title"] == "1. Flooded Nave" and st["location"] == "1. Flooded Nave"
    nxt = client.get(f"/api/adventures/{adventure}/next").json()
    assert nxt[0]["title"] == "2. Crypt" and nxt[0]["why"] == "connected" and "treasure" in nxt[0]["flags"]
    say("You descend the narrow stair to area 2.")
    assert client.get("/api/state").json()["adventure"]["scene_title"] == "2. Crypt"
    client.post("/api/tools/set_scene", json={"scene": "bell tower"})
    assert client.get("/api/state").json()["adventure"]["visited"][-1] == by_title(
        client.get(f"/api/adventures/{adventure}").json()["nodes"], "3. Bell Tower")["id"]


def test_edit_hide_and_undo(client, adventure):
    nodes = client.get(f"/api/adventures/{adventure}").json()["nodes"]
    mag = by_title(nodes, "Old Mag")
    client.post("/api/tools/edit_adventure_node", json={"node_id": mag["id"], "body": "Old Mag, Vespera's mother."})
    client.post("/api/tools/edit_adventure_node", json={"node_id": mag["id"], "hidden": True})
    n = next(x for x in client.get(f"/api/adventures/{adventure}").json()["nodes"] if x["id"] == mag["id"])
    assert n["edited"] and n["hidden"] and n["body"] == "Old Mag, Vespera's mother."
    client.post("/api/tools/undo", json={})
    n = next(x for x in client.get(f"/api/adventures/{adventure}").json()["nodes"] if x["id"] == mag["id"])
    assert not n.get("hidden") and n["body"] == "Old Mag, Vespera's mother."


def test_page_image(client, adventure):
    r = client.get(f"/api/adventures/{adventure}/page/3.png")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert client.get(f"/api/adventures/{adventure}/page/99.png").status_code == 404
    m = next(n for n in client.get(f"/api/adventures/{adventure}").json()["nodes"] if n["kind"] == "map")
    assert client.get(f"/api/adventures/{adventure}/images/{m['data']['file']}").content[:4] == b"\x89PNG"
    assert client.get(f"/api/adventures/{adventure}/images/..%2F..%2Fsource.pdf").status_code == 404


def test_not_a_pdf(client):
    r = client.post("/api/adventures", content=b"hello", headers={"x-filename": "x.pdf"})
    assert r.status_code == 400


async def test_claude_enrichment_merge(client):
    """The Claude pass adds what layout can't see; tested with a fake client (no network)."""
    from pathlib import Path

    from app.adventure.ingest import build_outline, extract_pages
    from app.adventure.llm import enrich
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / "a.pdf").write_bytes(build())
    lines, maps, _ = extract_pages(d / "a.pdf", d / "img", lambda *a: None)
    nodes = build_outline(lines, maps, "2014", lambda *a: None)
    reply = {"npcs": [{"name": "Vespera Thorne", "page": 3, "description": "Tidecaller priestess", "wants": "to wake the drowned god",
                       "secret": "she is Old Mag's daughter", "voice": "whispers", "location": "Bell Tower"},
                      {"name": "Brother Kell", "page": 3, "description": "a missing monk", "wants": "", "secret": "", "voice": "",
                       "location": "Crypt"}],
             "encounters": [{"location": "Bell Tower", "page": 3, "tactics": "Vespera flees into the sea at half HP",
                             "monsters": [{"name": "Vespera Thorne", "count": 1}]}],
             "secrets": [], "items": [{"name": "Silver Chalice", "page": 3, "location": "Crypt", "description": "25 gp"}],
             "hooks": [{"title": "Lost Bell", "page": 2, "text": "dup"}]}

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get_final_message(self):
            import json
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(reply))],
                                   usage=SimpleNamespace(input_tokens=5000, output_tokens=400, cache_read_input_tokens=0,
                                                         cache_creation_input_tokens=0))

    calls = []
    fake = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: calls.append(kw) or Stream()))
    added = await enrich(client.app_state.cp, lines, nodes, lambda *a: None, client=fake)
    assert calls and calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert any("[page 3]" in c["messages"][0]["content"] for c in calls)
    vespera = next(n for n in nodes if n.kind == "npc" and n.title == "Vespera Thorne")
    assert vespera.data["secret"] == "she is Old Mag's daughter"                  # merged into the layout NPC
    assert any(n.kind == "npc" and n.title == "Brother Kell" for n in nodes)       # new NPC from Claude
    tower = next(n for n in nodes if n.title == "3. Bell Tower")
    assert tower.data["encounter"] and "flees" in tower.data["tactics"]
    assert sum(1 for n in nodes if n.kind == "hook" and n.title == "Lost Bell") == 1   # no duplicate hooks
    assert added >= 2

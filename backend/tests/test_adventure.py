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


def test_realistic_layout_two_columns_backgrounds_and_maps(tmp_path):
    """Two columns, parchment background on every page, running headers, a cover illustration, a map nested in a
    Form XObject, a map in two tiles and a vector map."""
    from make_real_adventure_pdf import build as build_real

    from app.adventure.ingest import build_outline, extract_pages
    (tmp_path / "a.pdf").write_bytes(build_real())
    lines, maps, n = extract_pages(tmp_path / "a.pdf", tmp_path / "img", lambda *a: None)
    assert n == 7
    assert [(m["page"], m["kind"]) for m in maps] == [(4, "image"), (5, "image"), (6, "vector")]   # no backgrounds/cover
    assert maps[0]["caption"] == "Map 2.1: The Drowned Chapel" and (tmp_path / "img" / maps[1]["file"]).exists()
    assert not any("THE DROWNED BELL" == ln.text for ln in lines)                        # running header removed
    p2 = [ln.text for ln in lines if ln.page == 2]
    bg = p2.index("Background")
    assert p2[bg + 1].startswith("A century ago")                                         # column order kept
    nodes = build_outline(lines, maps, "2014", lambda *a: None)
    t = {(x.kind, x.title) for x in nodes}
    assert ("chapter", "The Drowned Bell") in t and ("section", "Background") in t and ("room", "2. Crypt") in t
    assert ("statblock", "Drowned Acolyte") in t and ("map", "Map 2.2: The Reef Caves") in t
    assert ("npc", "Captain Ilsa Varn") in t


def test_full_ingest_with_claude(client, monkeypatch, tmp_path):
    """The whole job with a fake Claude: map check (one rejected as art), structure (a heading the layout
    missed is promoted), extras merged. No network."""
    import json
    import time

    from make_real_adventure_pdf import build as build_real

    from app.adventure import llm
    from app.config import env
    calls = {"maps": 0, "structure": 0}

    class Msg:
        def __init__(self, data):
            self.content = [SimpleNamespace(type="text", text=json.dumps(data))]
            self.stop_reason = "end_turn"
            self.usage = SimpleNamespace(input_tokens=3000, output_tokens=300, cache_read_input_tokens=0,
                                         cache_creation_input_tokens=0)

    class Stream:
        def __init__(self, kw):
            self.kw = kw

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get_final_message(self):
            calls["structure"] += 1
            text = self.kw["messages"][0]["content"]
            assert "## Chapter 2: The Drowned Chapel" in text and "> Cold seawater" in text   # layout hints
            return Msg({"headings": [{"page": 2, "text": "Chapter 1: Saltmere", "level": 1, "kind": "chapter"},
                                     {"page": 2, "text": "Background", "level": 2, "kind": "section"},
                                     {"page": 2, "text": "Adventure Hooks", "level": 2, "kind": "section"},
                                     {"page": 2, "text": "The Harbourmaster", "level": 2, "kind": "section"},
                                     {"page": 3, "text": "Chapter 2: The Drowned Chapel", "level": 1, "kind": "chapter"},
                                     {"page": 3, "text": "1. Flooded Nave", "level": 3, "kind": "room"},
                                     {"page": 3, "text": "2. Crypt", "level": 3, "kind": "room"},
                                     {"page": 3, "text": "3. Bell Tower", "level": 3, "kind": "room"},
                                     {"page": 7, "text": "Appendix A: Creatures", "level": 1, "kind": "chapter"}],
                        "npcs": [{"name": "Vespera Thorne", "page": 3, "description": "Tidecaller priestess",
                                  "wants": "to wake the drowned god", "secret": "she is Old Mag's daughter",
                                  "voice": "whispers", "location": "3. Bell Tower"}],
                        "encounters": [{"location": "3. Bell Tower", "page": 3, "tactics": "flees into the sea at half HP",
                                        "monsters": [{"name": "Vespera Thorne", "count": 1}]}],
                        "secrets": [], "items": [{"name": "Cracked Bell", "page": 3, "location": "3. Bell Tower",
                                                  "description": "rings the god awake"}],
                        "hooks": [{"title": "Lost Bell", "page": 2, "text": "dup"}]})

    async def create(**kw):
        calls["maps"] += 1
        page = int(kw["messages"][0]["content"][1]["text"].split("page ")[1].split(".")[0])
        if page == 5:
            return Msg({"is_map": False, "title": "", "kind": "other", "areas": []})
        return Msg({"is_map": True, "title": "x", "kind": "dungeon",
                    "areas": [{"label": "1", "name": "Flooded Nave", "x": 20, "y": 30}, {"label": "9", "name": "", "x": 140, "y": 3}]})

    fake = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: Stream(kw), create=create))
    monkeypatch.setattr(llm, "_client", lambda c=None: fake)
    monkeypatch.setattr(env, "anthropic_api_key", "test-key")
    r = client.post("/api/adventures", content=build_real(), headers={"x-filename": "drowned_bell.pdf"})
    aid = r.json()["id"]
    for _ in range(300):
        a = next(a for a in client.get("/api/adventures").json() if a["id"] == aid)
        if a["status"] in ("ready", "error"):
            break
        time.sleep(0.1)
    assert a["status"] == "ready" and a["used_llm"], a["message"]
    assert calls == {"maps": 3, "structure": 1}
    nodes = client.get(f"/api/adventures/{aid}").json()["nodes"]
    maps = [n for n in nodes if n["kind"] == "map"]
    assert [m["title"] for m in maps] == ["Map 2.1: The Drowned Chapel", "Map 3.1: The Bell Tower Levels"]  # p5 rejected
    assert maps[0]["data"]["areas"] == [{"label": "1", "name": "Flooded Nave", "x": 20, "y": 30}]        # out-of-range dropped
    tower = next(n for n in nodes if n["title"] == "3. Bell Tower")
    assert tower["data"]["encounter"] and "flees" in tower["data"]["tactics"]
    vespera = next(n for n in nodes if n["kind"] == "npc" and n["title"] == "Vespera Thorne")
    assert vespera["data"]["secret"] == "she is Old Mag's daughter"
    assert any(n["kind"] == "item" and n["title"] == "Cracked Bell" for n in nodes)
    assert sum(1 for n in nodes if n["kind"] == "hook" and n["title"] == "Lost Bell") == 1
    # Claude's map areas became pins, linked to the matching keyed room
    st = client.get("/api/state").json()
    pins = st["maps"][f"a{aid}-n{maps[0]['id']}"]["pins"]
    nave = next(n for n in nodes if n["title"] == "1. Flooded Nave")
    assert [(p["label"], p["node_id"], p["x"]) for p in pins.values()] == [("1 Flooded Nave", nave["id"], 20.0)]


def test_reprocess(client, adventure):
    import time
    before = len(client.get(f"/api/adventures/{adventure}").json()["nodes"])
    assert client.post(f"/api/adventures/{adventure}/reprocess").json()["ok"]
    for _ in range(200):
        a = next(a for a in client.get("/api/adventures").json() if a["id"] == adventure)
        if a["status"] == "ready":
            break
        time.sleep(0.1)
    assert a["status"] == "ready" and len(client.get(f"/api/adventures/{adventure}").json()["nodes"]) == before

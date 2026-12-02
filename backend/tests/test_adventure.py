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


def test_designed_pdf_maps_are_cut_out_one_by_one(tmp_path):
    """Canva-style export: unique full-page photos, nested groups with clip masks, cut-out portraits and
    text panels as images. Only the two maps should come out, each cropped to what's visible."""
    from make_canva_like_pdf import build as build_canva

    from app.adventure.ingest import extract_pages
    pdf = tmp_path / "c.pdf"
    pdf.write_bytes(build_canva())
    lines, maps, pages = extract_pages(pdf, tmp_path / "img", lambda *_: None)
    assert pages == 2 and [m["page"] for m in maps] == [1, 2]
    for m, want in zip(maps, [(290, 147, 540, 322), (330, 552, 530, 782)]):
        assert all(abs(a - b) < 3 for a, b in zip(m["bbox"], want)), m["bbox"]
        assert (tmp_path / "img" / m["file"]).exists()
    from PIL import Image
    im = Image.open(tmp_path / "img" / maps[0]["file"])
    assert im.width >= 600                                  # rendered sharp enough to read labels


def test_designed_pdf_outline(tmp_path, db_url):
    from make_canva_like_pdf import build as build_canva

    from app import srd
    from app.adventure.ingest import build_outline, extract_pages
    srd.ensure_indexed()
    pdf = tmp_path / "c.pdf"
    pdf.write_bytes(build_canva())
    lines, maps, _ = extract_pages(pdf, tmp_path / "img", lambda *_: None)
    nodes = build_outline(lines, maps, "2014", lambda *_: None)
    titles = [(n.kind, n.title) for n in nodes]
    for want in ["The Haunting of Gorse End", "Meeting the Reeve", "The Sunken Well", "Down the Well"]:
        assert any(t == want for _, t in titles), titles
    assert not any(t.startswith(("Reeve Aldous:", "GM Note", "Minimum")) for _, t in titles)
    ra = [n for n in nodes if n.kind == "read_aloud"]
    assert len(ra) == 1 and ra[0].body.startswith("The well is older") and "GM Note" not in ra[0].body
    well = next(n for n in nodes if n.title == "Down the Well")
    assert well.data["monsters"][0]["count"] == 3 and well.data["monsters"][0]["ref"] == "giant-rat"
    names = {n.title for n in nodes if n.kind == "map"}
    assert names == {"The Haunting of Gorse End map", "Down the Well map"}, names


def test_heading_plan_ignores_dialogue_and_wrapped_sentences():
    from app.adventure.ingest import Line, _plan_headings
    body = "x" * 200
    lines = [Line(1, 10, 50, "Part 1", 21, True, False), Line(1, 40, 50, body, 6.3, False, False),
             Line(1, 60, 50, "Did Marshall tell you about our situation? What do you know?", 7.7, False, True),
             Line(1, 70, 50, "Martha: Hello!? What business do you have here", 7.7, False, False),
             Line(1, 80, 50, "The rock smells like fresh grass, it was used", 6.6, True, False),
             Line(1, 90, 50, "for the larger path.", 6.6, True, False),
             Line(1, 100, 50, "Jorek's Crow Trap", 9.4, True, False), Line(1, 120, 50, body, 6.3, False, False),
             Line(2, 10, 50, "Part 2", 21, True, False), Line(2, 40, 50, body, 5.0, False, False)]
    hl, titles = _plan_headings(lines)
    assert [ln.text for ln, h in zip(lines, hl) if h] == ["Part 1", "Jorek's Crow Trap", "Part 2"], hl
    assert hl[0] == hl[8] == 1 and hl[6] == 2 and not titles


def test_npc_profiles_and_no_sentence_opener_npcs():
    from app.adventure.ingest import Node, _npc_profiles, _paragraph_children
    nodes = [Node("section", "Elder Wenna", "Species (Race) / Profession: Elf, Female, Village Elder\n\nPersonality: Calm and "
                  "measured.\n\nQuirks and Traits: Lights incense when worried.")]
    _npc_profiles(nodes)
    assert nodes[0].kind == "npc" and nodes[0].data["description"].startswith("Elf, Female")
    assert "incense" in nodes[0].data["voice"]
    _paragraph_children(nodes, 0, "Inside, the altar is simple. Behind it is the Chamber, a shield against spirits. "
                        "Corin Vale, a nervous young farmer, waits by the door. \"This is Raltar,\" the man says flatly. "
                        "Raltar, the man says flatly.", 1)
    assert [n.title for n in nodes if n.kind == "npc"] == ["Elder Wenna", "Corin Vale"]


def test_claude_read_aloud_corrections():
    from app.adventure.ingest import Node
    from app.adventure.llm import apply_read_aloud
    nodes = [Node("section", "Raltar", "GM Note: the camp is tense.\n\nAs the night reaches its darkest, you see a campsite "
                  "glowing ahead.", 11, 11),
             Node("read_aloud", "Read aloud", "Option 1: attempt to reason with Jorek. Persuasion check.", 11, 11, 0)]
    changed = apply_read_aloud(nodes, [{"page": 11, "starts_with": "As the night reaches its darkest, you see a campsite"}])
    assert changed == 2
    assert nodes[1].kind == "text" and "Option 1" in nodes[0].body
    ra = [n for n in nodes if n.kind == "read_aloud"]
    assert len(ra) == 1 and ra[0].body.startswith("As the night") and "campsite" not in nodes[0].body


def test_place_matching_is_forgiving():
    from app.listener.places import match_place, travel_intent
    scenes = [(1, "The Northern Farm"), (2, "The Southern Farm"), (3, "The Residential Area"), (4, "Raltar"),
              (5, "3. Bell Tower"), (6, "The Lantern Chamber"), (7, "Inside of the Chapel")]
    m = lambda t: (match_place(t, scenes) or (None, None, 0))[1]  # noqa: E731
    assert m("let's go to the north farm") == "The Northern Farm"
    assert m("we should check out the southern farms first") == "The Southern Farm"
    assert m("can we head to Raltar's camp") == "Raltar"
    assert m("let's go to area 3") == "3. Bell Tower"
    assert m("I want to look in the chapel") == "Inside of the Chapel"
    assert m("let's go to the farm") is None                                 # ambiguous half: no guess
    assert m("we go home") is None
    assert travel_intent("Okay, let's head over to the lantern chamber") and not travel_intent("The lantern glows.")
    assert travel_intent("Can we check out the residential area?")


def test_players_saying_where_they_want_to_go_offers_a_jump(client, adventure):
    def say(t, person):
        client.post("/api/dev/say", json={"text": t, "person": person})
        client.post("/api/listener/flush")
    say("I think we should check out the crypt before it gets dark.", "marcus")
    st = client.get("/api/state").json()
    sugs = [s for s in st["suggestions"].values() if s["tool"] == "set_scene"]
    assert len(sugs) == 1 and not st["adventure"].get("scene")              # asked, not moved
    s = sugs[0]
    assert s["scene"]["title"] == "2. Crypt" and s["scene"]["page"] == 3 and "crypt" in s["reason"].lower()
    assert s["scene"]["monsters"] and "treasure" in s["scene"]["flags"]
    # the table changes its mind: the new place replaces the old question
    say("Actually, let's go to the bell tower instead.", "priya")
    sugs = [s for s in client.get("/api/state").json()["suggestions"].values() if s["tool"] == "set_scene"]
    assert [x["scene"]["title"] for x in sugs] == ["3. Bell Tower"]
    say("Let's go to the bell tower!", "marcus")                            # said again: no second card
    assert len([s for s in client.get("/api/state").json()["suggestions"].values() if s["tool"] == "set_scene"]) == 1
    client.post(f"/api/suggestions/{sugs[0]['id']}/accept", json={})
    assert client.get("/api/state").json()["adventure"]["scene_title"] == "3. Bell Tower"
    say("Let's check out the crypt after this.", "marcus")
    assert any(s["tool"] == "set_scene" for s in client.get("/api/state").json()["suggestions"].values())
    client.post("/api/tools/set_scene", json={"scene": "flooded nave"})            # they went elsewhere
    assert not any(s["tool"] == "set_scene" for s in client.get("/api/state").json()["suggestions"].values())


def test_travel_talk_gets_past_the_prefilter_and_survives_claude(client, adventure, monkeypatch):
    """A line with no game keywords ("we should check out the crypt") must still reach the travel rule, and
    when Claude is on and doesn't mention it, the rules' question stays."""
    import app.listener.llm as llm
    from app.config import env

    async def fake_llm(cp, new_lines, context, client=None):
        return [], []
    monkeypatch.setattr(env, "anthropic_api_key", "test")
    monkeypatch.setattr(llm, "llm_extract", fake_llm)
    client.post("/api/dev/say", json={"text": "Honestly I reckon we should check out the crypt.", "person": "marcus"})
    client.post("/api/listener/flush")
    sugs = [s for s in client.get("/api/state").json()["suggestions"].values() if s["tool"] == "set_scene"]
    assert [s["scene"]["title"] for s in sugs] == ["2. Crypt"]


def test_travel_uses_the_words_as_heard(client):
    """Name correction may glue 'north farm' into a known name; travel matching also reads the raw line."""
    from app.listener.heuristics import Extractor
    st = client.app_state.cp.log.state
    ex = Extractor(st, "2014", scenes=[(1, "The Northern Farm"), (2, "The Southern Farm")])
    ex.canon = lambda t: t.replace("north farm", "Northern")        # what the corrector did on a real run
    cands, _ = ex.extract([{"id": 1, "text": "I think we should check out the north farm.", "speaker_id": "marcus"}], [])
    assert [(c.tool, c.params) for c in cands] == [("set_scene", {"scene": "1"})]


def test_current_scene_for_the_live_screen(client, adventure):
    r = client.get("/api/scene").json()
    assert r["scene"] is None and r["next"] and r["next"][0]["why"] == "start here"
    client.post("/api/tools/set_scene", json={"scene": "flooded nave"})
    r = client.get("/api/scene").json()
    sc = r["scene"]
    assert sc["title"] == "1. Flooded Nave" and sc["read_alouds"][0].startswith("Cold seawater")
    assert sc["monsters"][0]["name"] == "Sahuagin" and r["next"][0]["title"] == "2. Crypt"


def test_offline_command_bar_moves_fights_and_reads_table_talk(client, adventure, monkeypatch):
    from app.config import env
    monkeypatch.setattr(env, "anthropic_api_key", "")
    cmd = lambda t: client.post("/api/command", json={"text": t}).json()  # noqa: E731
    r = cmd("we're at the flooded nave")
    assert r["ok"] and client.get("/api/state").json()["adventure"]["scene_title"] == "1. Flooded Nave"
    r = cmd("start the fight")
    st = client.get("/api/state").json()
    assert r["ok"] and st["combat"]["active"] and any(c["name"].startswith("Sahuagin") for c in st["combat"]["combatants"].values())
    r = cmd("Thorin takes 7 damage")
    assert r["ok"] and client.get("/api/state").json()["party"]["thorin"]["hp"] == 31 - 7, r
    client.post("/api/tools/end_combat", json={})
    assert cmd("go to the bell tower")["ok"] and client.get("/api/state").json()["adventure"]["scene_title"] == "3. Bell Tower"
    assert not cmd("frobnicate the widgets")["ok"]


def test_heavy_calls_ask_for_refusal_fallback():
    from types import SimpleNamespace
    from app.claude import FALLBACK_BETA, heavy
    plain, beta = SimpleNamespace(name="plain"), SimpleNamespace(name="beta")
    api, extra = heavy(SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta)), "claude-opus-5-5")
    assert api is beta and extra == {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    assert heavy(SimpleNamespace(messages=plain), "claude-opus-5-5") == (plain, {})          # test doubles
    assert heavy(SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta)), "claude-haiku-5-5")[1] == {}


def test_long_books_read_in_parallel_give_the_same_result(tmp_path, monkeypatch):
    import io
    import os

    from reportlab.pdfgen import canvas

    from app.adventure import ingest
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(1, 31):
        c.setFont("Times-Bold", 16)
        c.drawString(60, 780, f"Room {i}. The Hall of Echo {i}")
        c.setFont("Times-Roman", 10)
        for k in range(12):
            c.drawString(60, 740 - k * 14, f"Line {k} of page {i}: the corridor bends north towards area {i + 1}.")
        c.showPage()
    c.save()
    pdf = tmp_path / "long.pdf"
    pdf.write_bytes(buf.getvalue())
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    seen = []
    parallel = ingest._read_all_pages(pdf, 30, lambda p, m: seen.append(m))
    serial = ingest._read_page_range(str(pdf), 1, 30)
    assert parallel == serial and len(parallel) == 30
    assert any("Reading pages" in m for m in seen)

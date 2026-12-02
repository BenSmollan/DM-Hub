"""The listener on transcript fixtures (offline rules) and on a fake Claude response."""
import json
from pathlib import Path
from types import SimpleNamespace

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def say(client, text, person=None, **kw):
    ln = client.post("/api/dev/say", json={"text": text, "person": person, "channel": "test", **kw}).json()
    client.post("/api/listener/flush")
    return ln


def state(client):
    return client.get("/api/state").json()


def test_combat_fixture_by_talking(client):
    for row in map(json.loads, (FIX / "combat_demo.jsonl").read_text().splitlines()):
        say(client, row["text"], row["speaker"])
    st = state(client)
    cs = st["combat"]["combatants"]
    assert cs["sahuagin-1"]["hp"] == 0 and cs["sahuagin-2"]["hp"] == 0
    assert cs["sahuagin-1"]["initiative"] == cs["sahuagin-2"]["initiative"] == 13
    assert [cs[x]["initiative"] for x in ("thorin", "lia", "aldric")] == [19, 15, 12]
    assert st["party"]["lia"]["hp"] == 13 and st["party"]["aldric"]["hp"] == 18
    assert st["party"]["aldric"]["concentration"] == {"spell": "Bless"} and st["party"]["aldric"]["slots_used"] == {"1": 1}
    assert not st["party"]["lia"]["conditions"]          # knocked prone, then stood up
    assert st["party"]["thorin"]["inspiration"]
    assert [s["tool"] for s in st["suggestions"].values()] == ["end_combat"]
    cards = client.get("/api/bootstrap").json()["cards"]
    assert {"rule", "spell", "condition"} <= {c["kind"] for c in cards}
    # every automatic change links back to the line that caused it
    auto = [g for g in client.get("/api/actions?limit=100").json() if g["actor"] == "auto" and g["tool"] != "suggest"]
    assert auto and all(g["source_line_ids"] for g in auto)


def test_undo_an_auto_action(client):
    say(client, "Roll initiative!", "dm")
    say(client, "A goblin jumps out.", "dm")
    client.post("/api/tools/add_monsters", json={"monster": "goblin"})
    say(client, "The goblin takes 4 damage.", "dm")
    assert state(client)["combat"]["combatants"]["goblin-1"]["hp"] == 3
    client.post("/api/tools/undo", json={})
    assert state(client)["combat"]["combatants"]["goblin-1"]["hp"] == 7


def test_unknown_speaker_and_ambiguity_become_suggestions(client):
    say(client, "Two goblins attack. Roll initiative!", "dm")
    say(client, "Seventeen.")                                # who said it? → suggestion with options
    st = state(client)
    sug = next(iter(st["suggestions"].values()))
    assert sug["tool"] == "set_initiative" and len(sug["options"]) == 3
    r = client.post(f"/api/suggestions/{sug['id']}/accept", json={"option": 1}).json()
    st = state(client)
    assert r["ok"] and not st["suggestions"]
    chosen = sug["options"][1]["params"]["target"]
    cid = next(c for c, ch in st["characters"].items() if ch["name"] == chosen)
    assert st["combat"]["combatants"][cid]["initiative"] == 17
    say(client, "The goblin takes 5 damage.", "dm")          # two goblins alive → ambiguous
    sug = next(iter(state(client)["suggestions"].values()))
    assert {o["label"] for o in sug["options"]} == {"Goblin 1", "Goblin 2"}
    client.post(f"/api/suggestions/{sug['id']}/dismiss")
    assert not state(client)["suggestions"]
    assert all(c["hp"] == 7 for c in state(client)["combat"]["combatants"].values() if c.get("kind") == "monster")


def test_rules_question_card(client):
    say(client, "Hold on, does standing up from prone use half my movement?", "priya")
    cards = client.get("/api/bootstrap").json()["cards"]
    assert cards and cards[-1]["kind"] == "rule" and "prone" in cards[-1]["title"].lower()
    assert cards[-1]["source"].startswith("SRD")


def test_quiet_table_costs_nothing(client):
    say(client, "Okay everyone, let's get snacks first.", "dm")
    assert not client.get("/api/listener/log").json()


async def test_llm_extractor_with_fake_claude(client):
    """The Claude path: response parsing, validation, threshold and suggestions (no network)."""
    from app.listener.llm import build_context, llm_extract
    cp = client.app_state.cp
    await cp.execute("start_combat", {"monsters": ["goblin"]})
    ln = await cp.ingest_line(text="I hit it with my axe for nine", channel="t", person_id="marcus")
    ctx_text = build_context(cp, [ln], [])
    assert "NEW #" in ctx_text and "goblin-1" in ctx_text

    class FakeMessages:
        async def create(self, **kw):
            assert kw["tools"][0]["name"] == "report" and kw["system"][0]["cache_control"]
            events = [{"tool": "apply_damage", "params": {"target": "goblin-1", "amount": 9, "damage_type": "slashing"},
                       "confidence": 0.9, "line_ids": [ln["id"]], "reason": "Marcus hits the goblin"},
                      {"tool": "set_condition", "params": {"target": "goblin-1", "condition": "prone"},
                       "confidence": 0.4, "line_ids": [ln["id"]], "reason": "maybe knocked down"},
                      {"tool": "teleport", "params": {}, "confidence": 1, "line_ids": [ln["id"]]}]
            block = SimpleNamespace(type="tool_use", name="report", input={"events": events, "rules_questions": []})
            usage = SimpleNamespace(input_tokens=1200, output_tokens=80, cache_read_input_tokens=1000, cache_creation_input_tokens=0)
            return SimpleNamespace(content=[block], usage=usage)

    cands, _ = await llm_extract(cp, [ln], [], client=SimpleNamespace(messages=FakeMessages()))
    assert [c.tool for c in cands] == ["apply_damage", "set_condition"]       # unknown tool dropped
    for c in cands:
        await cp.listener.apply(c)
    st = cp.log.state
    assert st["combat"]["combatants"]["goblin-1"]["hp"] == 0                   # 0.9 → applied
    assert [s["tool"] for s in st["suggestions"].values()] == ["set_condition"]  # 0.4 → suggestion
    assert cp.session_cost > 0


def test_real_whisper_transcript_with_misheard_names(client):
    """Recorded Whisper output of the synthesized fight: monster names misheard four different ways,
    "nineteen for Thorin" heard as "19.4 Thorin". The listener must still end in the right state."""
    for row in map(json.loads, (FIX / "whisper_misheard_combat.jsonl").read_text().splitlines()):
        say(client, row["text"], row["speaker"])
    st = state(client)
    cs = st["combat"]["combatants"]
    assert cs["sahuagin-1"]["defeated"] and cs["sahuagin-2"]["defeated"]
    assert [cs[x]["initiative"] for x in ("thorin", "lia", "aldric", "sahuagin-1")] == [19, 15, 12, 13]
    assert (st["party"]["lia"]["hp"], st["party"]["aldric"]["hp"]) == (13, 18)
    assert st["party"]["aldric"]["concentration"] == {"spell": "Bless"}
    # the transcript keeps what was actually heard; only the listener's matching is corrected
    assert any("Sahuajan" in ln["text"] for ln in client.get("/api/transcript").json())


def test_canonicalisation_is_conservative(client):
    from app.listener.heuristics import Extractor
    ex = Extractor(client.app_state.cp.log.state, "2014")
    assert ex.canon("two sahuad in burst out") == "two Sahuagin burst out"
    assert ex.canon("The Sahuagin are up") == "The Sahuagin are up"
    assert ex.canon("a thorn bush and other things") == "a thorn bush and other things"   # lowercase English word kept
    assert ex.canon("Leary's knocked prone") == "Leary's knocked prone"                   # too different: left alone
    ex.known_words["northern"] = "Northern"
    assert ex.canon("check out the north farm") == "check out the north farm"            # two real words: not glued


def test_glued_numbers_and_name_prefixes(client):
    say(client, "Two goblins attack! Roll initiative.", "dm")
    say(client, "I hit goblin1 for 3 damage.", "marcus")
    say(client, "I stab the other goblin 5 damage.", "priya")      # "goblin 5" is not "Goblin 1" + "5"
    cs = state(client)["combat"]["combatants"]
    assert (cs["goblin-1"]["hp"], cs["goblin-2"]["hp"]) == (4, 2)

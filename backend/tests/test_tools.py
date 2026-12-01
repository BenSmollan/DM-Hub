import pytest

from app.events.state import new_state
from app.events.tools import (TOOLS, ToolContext, ToolError, anthropic_tool_schemas, apply_replacements,
                              learn_from_correction)


def ctx(lines=None):
    st = new_state()
    st["people"]["p1"] = {"id": "p1", "name": "Priya", "role": "player", "character_name": "Lia Fenwick",
                          "color": "#fff", "aliases": []}
    lines = lines or {}
    return ToolContext(state=st, get_line=lambda i: lines.get(i),
                       find_lines=lambda c, e, l: [x for x in lines.values() if (x["channel"], x["epoch"], x["diar_label"]) == (c, e, l)])


def run(name, c, **params):
    spec = TOOLS[name]
    return spec.fn(c, spec.params.model_validate(params))


def test_learn_from_correction():
    assert learn_from_correction("Strad attacks the party", "Strahd attacks the party") == [("Strad", "Strahd")]
    assert learn_from_correction("we meet vest pair a thorn", "we meet Vespera Thorne") == [("vest pair a thorn", "Vespera Thorne")]
    assert learn_from_correction("the goblin takes 8", "the goblin takes 9") == []   # not a name
    assert learn_from_correction("i hit it", "I hit it") == []                       # case only


def test_edit_line_learns_vocab_and_safe_replacement():
    c = ctx({1: {"id": 1, "text": "Strad attacks", "channel": "room:a", "epoch": 1, "diar_label": 0, "person_id": None}})
    evs = run("edit_line_text", c, line_id=1, text="Strahd attacks")
    types = [e.type for e in evs]
    assert types == ["line_text_edit", "vocab_add", "replacement_add"]
    c2 = ctx({1: {"id": 1, "text": "he attacks", "channel": "room:a", "epoch": 1, "diar_label": 0, "person_id": None}})
    evs = run("edit_line_text", c2, line_id=1, text="Lia attacks")
    assert [e.type for e in evs] == ["line_text_edit", "vocab_add"]  # "he" is too common to auto-replace


def test_apply_replacements_word_boundaries():
    r = {"strad": "Strahd", "vest pair a": "Vespera"}
    assert apply_replacements("Strad and strad's castle, Stradivarius", r) == "Strahd and Strahd's castle, Stradivarius"
    assert apply_replacements("meet vest pair a now", r) == "meet Vespera now"


def test_resolve_person():
    c = ctx()
    assert c.resolve_person("priya") == "p1"
    assert c.resolve_person("Lia") == "p1"
    assert c.resolve_person("Lia Fenwick") == "p1"
    assert c.resolve_person(None) is None
    with pytest.raises(ToolError):
        c.resolve_person("Gandalf")


def test_set_line_speaker_voice_scope():
    lines = {i: {"id": i, "text": "x", "channel": "room:a", "epoch": 7, "diar_label": 1, "person_id": None} for i in (1, 2, 3)}
    lines[4] = {"id": 4, "text": "y", "channel": "room:a", "epoch": 7, "diar_label": 0, "person_id": None}
    evs = run("set_line_speaker", ctx(lines), line_id=2, person="Lia", scope="voice")
    assert evs[0].type == "diar_map_set" and evs[0].payload["person_id"] == "p1"
    assert sorted(e.payload["line_id"] for e in evs[1:]) == [1, 2, 3]


def test_schemas_are_valid_for_claude():
    for s in anthropic_tool_schemas():
        assert s["input_schema"]["type"] == "object"
        assert len(s["description"]) > 10

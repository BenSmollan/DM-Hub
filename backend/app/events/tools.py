"""The single tool layer for every state change.

UI buttons, the command bar (LLM tool use) and the automatic listener all call
these tools. Each tool validates its params with pydantic, reads the current
state, and returns NewEvents; the caller appends them as one undoable group.
`undo`, `redo` and `rewind` are handled by the service but are registered
here so the LLM sees one coherent tool list.
"""
from __future__ import annotations

import difflib
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, Field

from .log import NewEvent


class ToolError(ValueError):
    pass


@dataclass
class ToolContext:
    state: dict
    get_line: Callable[[int], Optional[dict]]                    # merged transcript line or None
    find_lines: Callable[[str, int, int], list[dict]]            # (channel, epoch, label) -> lines
    deferred: list[Callable[[], Any]] = field(default_factory=list)  # side effects after commit
    scenes: Callable[[], list] = lambda: []                     # (node_id, title) of the active adventure
    adventure_node: Callable[[int], Optional[dict]] = lambda i: None   # a node of the active adventure (edits applied)
    session_number: Optional[int] = None

    def defer(self, fn: Callable[[], Any]) -> None:
        self.deferred.append(fn)

    def resolve_person(self, ref: str | None) -> str | None:
        """Accept a person id, name, character name or alias (case-insensitive)."""
        if ref in (None, "", "unknown", "none"):
            return None
        people = self.state["people"]
        if ref in people:
            return ref
        low = ref.strip().lower()
        for p in people.values():
            names = [p["name"], p.get("character_name", "")] + p.get("aliases", [])
            if any(n and n.lower() == low for n in names):
                return p["id"]
        for p in people.values():  # first-name match ("Lia" for "Lia Fenwick")
            names = [p["name"], p.get("character_name", "")]
            if any(n and n.lower().split()[0] == low for n in names):
                return p["id"]
        raise ToolError(f"No person or character called '{ref}'")


@dataclass
class ToolSpec:
    name: str
    description: str
    params: type[BaseModel]
    fn: Callable[[ToolContext, Any], list[NewEvent]] | None  # None = handled by the service (undo etc.)


TOOLS: dict[str, ToolSpec] = {}


def tool(name: str, description: str, params: type[BaseModel]):
    def deco(fn):
        TOOLS[name] = ToolSpec(name, description, params, fn)
        return fn
    return deco


def anthropic_tool_schemas(names: list[str] | None = None) -> list[dict]:
    out = []
    for spec in TOOLS.values():
        if names and spec.name not in names:
            continue
        schema = spec.params.model_json_schema()
        schema.pop("title", None)
        out.append({"name": spec.name, "description": spec.description, "input_schema": schema})
    return out


def short_id() -> str:
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# Vocabulary learning from corrections
# ---------------------------------------------------------------------------
COMMON_WORDS = set("""a an the and or but if of to in on at by for with from up down out over under again then once
here there when where why how all any both each few more most other some such no nor not only own same so than too very
can will just don should now i me my we our you your he him his she her it its they them their what which who whom this
that these those am is are was were be been being have has had having do does did doing would could ought let's yes yeah
okay ok hit hits miss misses take takes damage roll rolls rolled attack attacks save saves spell cast casts go goes get
gets one two three four five six seven eight nine ten twenty""".split())

_WORD = re.compile(r"[\w'’-]+", re.UNICODE)


def learn_from_correction(old: str, new: str) -> list[tuple[str, str]]:
    """Return (heard, correct) pairs worth learning from a DM text correction.

    Only short replaced spans whose new form contains a capitalised word count
    (names, places, spells), e.g. "Strad" -> "Strahd".
    """
    a, b = _WORD.findall(old), _WORD.findall(new)
    pairs: list[tuple[str, str]] = []
    sm = difflib.SequenceMatcher(a=[w.lower() for w in a], b=[w.lower() for w in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op != "replace" or (i2 - i1) > 4 or (j2 - j1) > 3:
            continue
        heard, correct = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        if heard.lower() == correct.lower() or not any(w[:1].isupper() for w in b[j1:j2]):
            continue
        pairs.append((heard, correct))
    return pairs


def replacement_is_safe(heard: str) -> bool:
    words = heard.lower().split()
    return len(heard) >= 3 and not all(w in COMMON_WORDS for w in words)


def apply_replacements(text: str, replacements: dict[str, str]) -> str:
    for heard in sorted(replacements, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(heard)}(?!\w)", replacements[heard], text, flags=re.IGNORECASE)
    return text


# ---------------------------------------------------------------------------
# Transcript tools
# ---------------------------------------------------------------------------
class EditLineText(BaseModel):
    line_id: int
    text: str = Field(description="The corrected full text of the transcript line")


@tool("edit_line_text", "Correct the text of a transcript line. Name corrections are learned into the vocabulary.", EditLineText)
def edit_line_text(ctx: ToolContext, p: EditLineText) -> list[NewEvent]:
    line = ctx.get_line(p.line_id)
    if not line:
        raise ToolError(f"Transcript line {p.line_id} not found")
    new_text = p.text.strip()
    if new_text == line["text"]:
        return []
    evs = [NewEvent("line_text_edit", {"line_id": p.line_id, "text": new_text, "previous": line["text"]},
                    f'Corrected line #{p.line_id}', source_line_ids=[p.line_id])]
    for heard, correct in learn_from_correction(line["text"], new_text):
        if correct.lower() not in ctx.state["vocab"]:
            evs.append(NewEvent("vocab_add", {"term": correct, "category": "correction", "source": "correction"},
                                f'Learned word "{correct}"'))
        if replacement_is_safe(heard):
            evs.append(NewEvent("replacement_add", {"heard": heard, "correct": correct},
                                f'Will auto-fix "{heard}" → "{correct}"'))
    return evs


class SetLineSpeaker(BaseModel):
    line_id: int
    person: Optional[str] = Field(None, description="Person id, name or character name; null for unknown")
    scope: Literal["line", "voice"] = Field(
        "line", description="'voice' relabels every line from the same detected voice and remembers it")


@tool("set_line_speaker", "Change who said a transcript line.", SetLineSpeaker)
def set_line_speaker(ctx: ToolContext, p: SetLineSpeaker) -> list[NewEvent]:
    line = ctx.get_line(p.line_id)
    if not line:
        raise ToolError(f"Transcript line {p.line_id} not found")
    pid = ctx.resolve_person(p.person)
    name = ctx.state["people"][pid]["name"] if pid else "Unknown"
    if p.scope == "line" or line.get("diar_label") is None:
        return [NewEvent("line_speaker_set", {"line_id": p.line_id, "person_id": pid},
                         f"Line #{p.line_id} speaker → {name}", source_line_ids=[p.line_id])]
    siblings = ctx.find_lines(line["channel"], line["epoch"], line["diar_label"])
    evs = [NewEvent("diar_map_set", {"channel": line["channel"], "epoch": line["epoch"],
                                     "label": line["diar_label"], "person_id": pid},
                    f"Voice {line['diar_label']} on {line['channel']} is {name}")]
    for ln in siblings:
        if ln["person_id"] != pid:
            evs.append(NewEvent("line_speaker_set", {"line_id": ln["id"], "person_id": pid}, "",
                                source_line_ids=[ln["id"]]))
    evs[0].summary += f" ({len(evs) - 1} lines relabelled)"
    return evs


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------
class UpsertPerson(BaseModel):
    id: Optional[str] = Field(None, description="Existing person id to update; omit to create")
    name: Optional[str] = Field(None, description="Real name of the player or DM")
    role: Optional[Literal["dm", "player", "guest"]] = None
    character_name: Optional[str] = None
    color: Optional[str] = None
    aliases: Optional[list[str]] = Field(None, description="Nicknames the table uses")


@tool("upsert_person", "Add or update a person at the table (DM, player) and their character.", UpsertPerson)
def upsert_person(ctx: ToolContext, p: UpsertPerson) -> list[NewEvent]:
    if p.id and p.id not in ctx.state["people"]:
        raise ToolError(f"No person with id {p.id}")
    if not p.id and not p.name:
        raise ToolError("A new person needs a name")
    pid = p.id or short_id()
    data = p.model_dump(exclude_none=True) | {"id": pid}
    cur = ctx.state["people"].get(pid, {})
    label = data.get("name") or cur.get("name", pid)
    evs = [NewEvent("person_upsert", data, ("Updated " if p.id else "Added ") + label)]
    for term in (p.name, p.character_name):
        if term and term.lower() not in ctx.state["vocab"]:
            evs.append(NewEvent("vocab_add", {"term": term, "category": "person", "source": "character"}, ""))
    return evs


class RemovePerson(BaseModel):
    person: str


@tool("remove_person", "Remove a person from the table.", RemovePerson)
def remove_person(ctx: ToolContext, p: RemovePerson) -> list[NewEvent]:
    pid = ctx.resolve_person(p.person)
    if not pid:
        raise ToolError("Which person?")
    return [NewEvent("person_remove", {"id": pid}, f"Removed {ctx.state['people'][pid]['name']}")]


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------
VocabCategory = Literal["person", "npc", "place", "monster", "spell", "item", "faction", "correction", "other"]


class AddVocab(BaseModel):
    terms: list[str] = Field(description="Words or names to boost in speech recognition")
    category: VocabCategory = "other"


@tool("add_vocab", "Add names/words to the speech-recognition vocabulary.", AddVocab)
def add_vocab(ctx: ToolContext, p: AddVocab) -> list[NewEvent]:
    return [NewEvent("vocab_add", {"term": t.strip(), "category": p.category, "source": "manual"}, f'Vocabulary + "{t.strip()}"')
            for t in p.terms if t.strip() and t.strip().lower() not in ctx.state["vocab"]]


class RemoveVocab(BaseModel):
    term: str


@tool("remove_vocab", "Remove a word from the vocabulary.", RemoveVocab)
def remove_vocab(ctx: ToolContext, p: RemoveVocab) -> list[NewEvent]:
    if p.term.strip().lower() not in ctx.state["vocab"]:
        raise ToolError(f'"{p.term}" is not in the vocabulary')
    return [NewEvent("vocab_remove", {"term": p.term}, f'Vocabulary − "{p.term}"')]


class AddReplacement(BaseModel):
    heard: str = Field(description="What speech recognition writes (e.g. 'Strad')")
    correct: str = Field(description="What it should be (e.g. 'Strahd')")


@tool("add_replacement", "Always auto-correct a commonly misheard word in new transcript lines.", AddReplacement)
def add_replacement(ctx: ToolContext, p: AddReplacement) -> list[NewEvent]:
    if not replacement_is_safe(p.heard):
        raise ToolError(f'"{p.heard}" is too common to auto-replace safely')
    return [NewEvent("replacement_add", {"heard": p.heard, "correct": p.correct}, f'Auto-fix "{p.heard}" → "{p.correct}"')]


class RemoveReplacement(BaseModel):
    heard: str


@tool("remove_replacement", "Stop auto-correcting a word.", RemoveReplacement)
def remove_replacement(ctx: ToolContext, p: RemoveReplacement) -> list[NewEvent]:
    return [NewEvent("replacement_remove", {"heard": p.heard}, f'Removed auto-fix for "{p.heard}"')]


# ---------------------------------------------------------------------------
# Notes / campaign
# ---------------------------------------------------------------------------
class AddNote(BaseModel):
    text: str
    kind: Literal["note", "secret", "todo", "hook"] = "note"


@tool("add_note", "Add a DM note to the session log.", AddNote)
def add_note(ctx: ToolContext, p: AddNote) -> list[NewEvent]:
    return [NewEvent("note_add", {"id": short_id(), "text": p.text, "kind": p.kind}, f"Note: {p.text[:60]}")]


class UpdateCampaign(BaseModel):
    name: Optional[str] = None
    rules_version: Optional[Literal["2014", "2024"]] = None


@tool("update_campaign", "Rename the campaign or switch the rules version (2014/2024).", UpdateCampaign)
def update_campaign(ctx: ToolContext, p: UpdateCampaign) -> list[NewEvent]:
    data = p.model_dump(exclude_none=True)
    if not data:
        return []
    return [NewEvent("campaign_update", data, "Campaign: " + ", ".join(f"{k}={v}" for k, v in data.items()))]


# ---------------------------------------------------------------------------
# Log control (implemented by the service)
# ---------------------------------------------------------------------------
class Undo(BaseModel):
    group_id: Optional[str] = Field(None, description="Specific action to undo; omit for the most recent")


class Redo(BaseModel):
    pass


class Rewind(BaseModel):
    minutes: float = Field(description="Undo every action from the last N minutes")


TOOLS["undo"] = ToolSpec("undo", "Undo the most recent action (or a specific one).", Undo, None)
TOOLS["redo"] = ToolSpec("redo", "Redo the most recently undone action.", Redo, None)
TOOLS["rewind"] = ToolSpec("rewind", "Rewind the game state by N minutes (itself undoable).", Rewind, None)


from . import play_tools  # noqa: E402,F401  (registers Phase 2 tools)
from . import memory  # noqa: E402,F401  (registers Phase 6 tools)

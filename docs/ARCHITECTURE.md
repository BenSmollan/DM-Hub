# Architecture

## Principles → mechanisms

| Principle | Mechanism |
|---|---|
| Hands-off, but the DM is in charge | Every change is a typed **tool** call. Automation, the command bar and UI buttons call the same tools. High-confidence results apply with a one-click Undo; lower confidence becomes a suggestion (`events.status = 'suggested'`, used from Phase 2). |
| Everything reversible and auditable | Append-only **event log**. State is a pure fold over effective events. Undo appends an `undo` event; redo undoes the undo; rewind is one undo group covering everything after time *T*. `GET /api/state?as_of=` shows any past state. |
| Everything editable | Raw inputs (transcript lines) are never modified; corrections are events (`line_text_edit`, `line_speaker_set`) that also teach the system (vocabulary, auto-fixes, voice samples). |
| Glanceable | Live tab = strip + max 3 cards + slim transcript. No modals. No sound. |
| Resilience | Each layer degrades on its own: browser buffers audio if the backend drops, backend buffers if STT drops, missing keys → manual mode, LLM down → offline command parser. |
| Cost | Silence gate (only voiced audio is sent), idle stream close, running cost ledger, per-session cap that pauses listening. |

## Folder structure

```
dm-copilot/
├── dev.sh, Makefile, .env.example, README.md
├── docs/ARCHITECTURE.md
├── backend/                         Python 3.11+, FastAPI
│   ├── pyproject.toml, alembic.ini
│   ├── migrations/versions/         Alembic migrations (run at startup)
│   ├── fixtures/demo_session.jsonl  transcript fixture for replay/tests
│   ├── scripts/replay_transcript.py
│   ├── tests/                       pytest: event log, tools, STT, pipeline, API
│   └── app/
│       ├── main.py                  HTTP + WebSocket API (localhost only)
│       ├── core.py                  Copilot service: glues everything, pushes to UI
│       ├── config.py                .env + runtime settings defaults
│       ├── db.py, models.py         SQLAlchemy 2 / SQLite (WAL)
│       ├── events/
│       │   ├── log.py               append-only log, undo/redo/rewind
│       │   ├── state.py             pure reducers (state = fold(events))
│       │   └── tools.py             typed tools (pydantic) + JSON schemas for Claude
│       ├── audio/
│       │   ├── pipeline.py          channels, silence gate, buffering, reconnect, time mapping
│       │   └── voiceid.py           local speaker embeddings (WeSpeaker ONNX + numpy fbank)
│       ├── stt/                     pluggable STT: base, deepgram, whisper_local, mock
│       ├── command.py               command bar (Claude tool use + offline parser)
│       ├── phone.py                 phone-as-mic HTTPS mini-server, tokens, QR
│       ├── realtime.py              WebSocket fan-out hub
│       ├── seed.py                  demo campaign
│       └── static/                  phone page, shared audio worklet
└── frontend/                        React 18 + TypeScript + Vite
    └── src/
        ├── App.tsx                  top bar, command bar, tabs, shortcuts, toasts
        ├── lib/                     store (push-driven), api + live socket, mic capture, types
        ├── components/common.tsx    transcript line (edit/relabel), meters, helpers
        └── panels/                  Live, Transcript, Notes, Settings, placeholders
```

Later phases add `app/rules/` (SRD import + search), `app/listener/` (event extraction), `app/combat/`,
`app/adventure/` (PDF ingestion), `app/maps/`, `app/memory/` (wiki, recaps), and matching panels.

## Data model

**Reference and raw tables** (never edited in place by play):

| Table | Phase | Purpose |
|---|---|---|
| `campaigns` | 1 | name, rules version (`2014`/`2024`) |
| `sessions` | 1 | numbered play sessions, start/end |
| `events` | 1 | **the log**: `group_id` (one undo step), `type`, `payload`, `actor` (dm/auto/command/system), `tool`, `summary`, `confidence`, `status` (applied/suggested), `source_line_ids`, `undoable` |
| `transcript_lines` | 1 | raw STT output: channel, STT epoch, diarization label, automatic speaker + how it was decided, raw and auto-fixed text, timing |
| `voice_samples` | 1 | local voice embeddings per person (enrolment or learned from corrections, tied to the action group so undo forgets them) |
| `settings` | 1 | runtime settings (key → JSON) |
| `usage` | 1 | cost ledger (STT seconds, LLM tokens, USD) |
| `srd_entries` + `srd_fts` | 2 | SRD rules (split at sub-headings), conditions, spells, monsters (normalised stat blocks), items; `version` 2014/2024; FTS5 index |
| `adventures`, `adventure_pages`, `adventure_nodes` | 3 | uploaded PDFs, page text/images, parsed outline (chapter/location/room/encounter/NPC/item/secret/read-aloud), each linked to source pages |
| `encounters`, `statblocks` | 4 | ready-to-run encounters, custom stat blocks |
| `maps`, `map_pins` | 5 | extracted map images, crops, pins linked to adventure nodes |

**Derived state** (`state.py` + `play_state.py`, a JSON document rebuilt from the log):
`campaign`, `people` (DM/players, character name, colour, aliases), `vocab`, `replacements` (learned auto-fixes),
`line_edits`, `diar_map` (DM-taught "voice *n* on channel *c* is X"), `notes`;
Phase 2: `characters` (sheets), `party` (HP, temp HP, conditions, exhaustion, slots/resources used, inspiration,
concentration, death saves), `combat` (round, current turn, combatants with initiative, HP, stat block, legendary and
Legendary Resistance use, recharge, reaction), `prompts` (concentration checks, death saves, recharge, condition
effects, lair), `suggestions` (pending "Apply?" cards), `location`. Later phases add `clock`, `quests`, `npcs`,
`loot`, `knowledge`. Character sheets are state (not a table) so edits are undoable like everything else.

Phases 3–6 add `adventure` (active, scene, visited, edits), `bestiary`, `maps`, `world`, `quests`, `threads` and
`ledger`. Edits to ingested content (e.g. fixing a parsed NPC) are events (overrides), so they are undoable too.

## The listener (Phase 2)

```
final transcript line ──► debounce 0.8 s ──► prefilter (numbers, combat words, questions; else no call)
        │                                         │
        │                     ┌───────────────────┴───────────────────┐
        │             Claude (live model)                    offline rules (always run;
        │        state + last 20 lines + NEW lines           the only path without a key,
        │        → report{events[], rules_questions[]}       or when the call fails)
        │                     └───────────────────┬───────────────────┘
        ▼                                         ▼
  reference cards                each candidate {tool, params, confidence, line_ids, options}
  (rules question → SRD,          ├─ confidence ≥ 0.85 and unambiguous → execute (actor "auto", Undo card)
   spell cast, condition)         └─ otherwise → suggestion_add (an "Apply?" card with options)
```

* **Content first, speaker second.** "I" maps to the speaker's character only when the voice is known; an unknown
  voice or a pronoun lowers confidence, so the change becomes a suggestion rather than a guess.
* **Name resolution** (`play_tools.resolve_creature`): ids, names, first names, player names, "goblin 2", "the second
  goblin", "the other one" (the creature not just acted on), "the wounded one". Several matches → `Ambiguous` → the
  suggestion lists the options.
* **Misheard names**: before matching, the listener snaps unknown capitalised words to known names (party, fight,
  campaign vocabulary) by similarity (≥ 0.70 with the same first two letters). The transcript keeps what was heard.
* **Rules live in the reducers.** Events carry intent (`damage 8 to goblin-1`); reducers apply temp HP, dropping to
  0, death-save failures from damage, massive damage, start-of-turn effects (reaction reset, legendary actions,
  condition durations, recharge/death-save/condition reminders). Undoing an earlier heal therefore re-computes every
  later hit correctly.
* **Push-to-talk** commands are transcribed separately; room-mic lines inside a push-to-talk window are kept in the
  transcript but not sent to the listener, so a command is never applied twice.

## Adventure ingestion (Phase 3)

`app/adventure/ingest.py` (pure, testable) → `service.py` (background job, storage, page images) → `llm.py` (optional).

1. **Layout pass** (pdfplumber, MIT): every text line with font size/weight, shaded boxes, large images.
   The most common size is body text; larger sizes rank into chapter / section / room headings; bold numbered lines
   ("1. Flooded Nave", "Area 3") are rooms; lines inside shaded boxes are read-aloud text; "Armor Class N" runs are
   stat blocks (the heading just before becomes the creature's name); paragraphs starting "Treasure"/"Secret" and
   "Name, a description" introductions become child entries; big images are maps (cropped PNGs).
2. **Linking**: monsters named in a room ("two sahuagin", "a drowned acolyte") are matched against the SRD and the
   book's own stat blocks → encounter flags; "area 3" references become links for *what's likely next*.
3. **Claude pass** (heavy model, structured JSON output, one call per chapter): NPC wants/secrets/voice, encounter
   tactics, items, hooks; merged without duplicating layout finds.
4. **Vocabulary**: NPC, place and monster names go to the speech vocabulary (one undoable action).

Parsed rows (`adventure_nodes`) are never edited; DM corrections are `adventure_edit` events and the current scene is
a `scene_set` event, so both are undoable and replayable. Scanned (image-only) PDFs are reported clearly; OCR is not
built yet.

## Phases 4–6 in brief

* **Encounters (4):** `state.bestiary` holds the campaign's own stat blocks (imported from the book at upload, or made
  by the DM with `save_statblock`). `lookup_statblock` resolves a name: bestiary first, then the SRD by **exact**
  name (plurals allowed) — a near miss never silently becomes a different monster. Encounter edits (counts, terrain,
  tactics) are `adventure_edit` events; `start_encounter` starts combat, adds monsters, sets the scene and posts the
  tactics as one undo step. Difficulty uses `encounters.evaluate` against the current party.
* **Maps (5):** map images come from the adventure (`a{adventure}-n{node}`) or uploads (`u{n}`, `data/maps/`).
  Pins, grid, party marker and image overrides live in `state.maps` (events: `map_pin_upsert`, `map_pin_remove`,
  `map_update`). Crop/rotate writes a new file and points the map at it, so undo restores the original. Claude's map
  reading (areas with x/y percentages) becomes pins linked to keyed rooms at import. The party marker sits on the pin
  linked to the current scene.
* **Memory (6):** `state.world` (NPCs, places, factions, items, with `met`, `knows`), `quests`, `threads`, `ledger`.
  The listener records first meetings from names, coins and items found (SRD names auto-apply, others are suggested),
  and promises (suggested). `recap.facts` rebuilds what happened in a session from the log (undone actions excluded);
  the offline recap is assembled from those facts and Claude only rewrites them (secrets withheld). Ending a session
  generates the recap in the background.
* **Mac app:** `Install DM Copilot.command` → `mac/install.sh` builds an AppleScript stay-open applet in
  /Applications. `mac/launch.sh` fast-forwards from GitHub, runs `scripts/setup.sh` (uv + Python 3.12, packages, UI
  build; skipped when unchanged) and starts the server on :8765; quitting runs `mac/stop.sh`.

## Speaker identification

Order of evidence for each final line:

1. **Phone channel**: ground truth (one phone = one person).
2. **DM-taught voice**: the DM relabelled a line with *all from this voice*. Applies to the rest of that STT stream.
3. **Voiceprint**: local embedding of the line's audio matched against enrolled samples. Requires a clear winner
   (threshold + margin over the runner-up), otherwise the line stays **Unknown**: the copilot asks rather than guesses.
4. Otherwise **Unknown**; the DM can relabel, which adds a voice sample.

Measured on real read speech (LibriSpeech, 8 speakers, one 8 s enrolment each, threshold 0.45): 93% identified / 7% unknown / **0% wrong** on 3 s clips; 81% / 19% / 0% on 1.5 s clips. (The earlier resemblyzer model managed 72–86% on 5 speakers.) A noisy table with crosstalk will do worse; the listener relies on *what* was said first and *who* said it second.

## Decisions and defaults (flag any you disagree with)

* **Default cloud STT: Deepgram Nova-3** (streaming, interim results, diarization, `keyterm` boosting, per-second
  billing at ~$0.0077/min ≈ $0.46 per hour of continuous speech; less with the silence gate). Local alternative:
  faster-whisper (`small.en` default; no diarization).
* **LLM defaults:** `claude-haiku-5-5` for the live loop and command bar, `claude-opus-5-5` for heavy jobs. Both
  editable in Settings. System prompts and tool definitions are marked for prompt caching.
* **Voice ID:** WeSpeaker ResNet34 (CC-BY-4.0) via onnxruntime, downloaded once (26 MB); no PyTorch.
* **Phone mics** need HTTPS for microphone access, so a self-signed certificate is generated on first run and served
  on port 8443 (LAN). The DM's app itself stays on localhost.
* **One active campaign** at a time in Phase 1 (campaign switching UI comes with character import in Phase 2).
* **Listener thresholds:** auto-apply at confidence ≥ 0.85 (Settings). Monster HP defaults to the stat block's
  average. Group initiative is on by default (same-type monsters share one roll); turn it off when starting a fight.
* **Resistance/immunity are applied automatically** when the damage type is stated and the defence is unconditional;
  conditional ones ("nonmagical attacks") are flagged in the log entry, not applied.
* **Condition durations** count down at the start of the affected creature's turn (a simplification of "until the end
  of its next turn" wording; the DM can edit any time).
* Not yet built: dockable/rearrangeable panels and audio playback jump-to from the transcript (Phase 6 polish).

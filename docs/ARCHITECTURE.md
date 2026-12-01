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
│       │   └── voiceid.py           optional local speaker embeddings (resemblyzer)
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
| `rules_entries`, `spells`, `conditions`, `monsters` | 2 | SRD content, tagged by rules version so 2014 and 2024 coexist |
| `characters` | 2 | imported PC sheets (source document + parsed sheet); live HP etc. lives in state |
| `adventures`, `adventure_pages`, `adventure_nodes` | 3 | uploaded PDFs, page text/images, parsed outline (chapter/location/room/encounter/NPC/item/secret/read-aloud), each linked to source pages |
| `encounters`, `statblocks` | 4 | ready-to-run encounters, custom stat blocks |
| `maps`, `map_pins` | 5 | extracted map images, crops, pins linked to adventure nodes |

**Derived state** (`state.py`, a JSON document rebuilt from the log; Phase 1 keys shown):
`campaign`, `people` (DM/players, character name, colour, aliases), `vocab`, `replacements` (learned auto-fixes),
`line_edits`, `diar_map` (DM-taught "voice *n* on channel *c* is X"), `notes`. Later phases add `combat`
(initiative, creature instances, HP, conditions, concentration, death saves, legendary/lair/recharge), `party`
(per-PC resources), `location`, `clock`, `quests`, `npcs`, `loot`, `knowledge`.

Edits to ingested content (e.g. fixing a parsed NPC) will also be events (overrides), so they are undoable too.

## Speaker identification

Order of evidence for each final line:

1. **Phone channel**: ground truth (one phone = one person).
2. **DM-taught voice**: the DM relabelled a line with *all from this voice*. Applies to the rest of that STT stream.
3. **Voiceprint**: local embedding of the line's audio matched against enrolled samples. Requires a clear winner
   (threshold + margin over the runner-up), otherwise the line stays **Unknown**: the copilot asks rather than guesses.
4. Otherwise **Unknown**; the DM can relabel, which adds a voice sample.

Measured on real read speech (LibriSpeech, 5 speakers, one 8 s enrolment each): 72% identified / 28% unknown /
**0% wrong** on 2 s clips; 86% / 14% / 0% on 4 s clips. A noisy table with crosstalk will do worse; Phase 2's listener
relies on *what* was said first and *who* said it second.

## Decisions and defaults (flag any you disagree with)

* **Default cloud STT: Deepgram Nova-3** (streaming, interim results, diarization, `keyterm` boosting, per-second
  billing at ~$0.0077/min ≈ $0.46 per hour of continuous speech; less with the silence gate). Local alternative:
  faster-whisper (`small.en` default; no diarization).
* **LLM defaults:** `claude-haiku-5-5` for the live loop and command bar, `claude-opus-5-5` for heavy jobs. Both
  editable in Settings. System prompts and tool definitions are marked for prompt caching.
* **Voice ID:** resemblyzer (local, CPU) as an optional extra because it pulls in PyTorch.
* **Phone mics** need HTTPS for microphone access, so a self-signed certificate is generated on first run and served
  on port 8443 (LAN). The DM's app itself stays on localhost.
* **One active campaign** at a time in Phase 1 (campaign switching UI comes with character import in Phase 2).
* Not yet built in Phase 1: push-to-talk voice for the command bar, dockable/rearrangeable panels, audio playback
  jump-to from the transcript (audio is stored when enabled; playback comes with Phase 6 polish).

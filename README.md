# DM Copilot

A quiet, hands-off co-pilot for a Dungeon Master running **in-person D&D 5e**. It runs on the DM's laptop, listens to the
table, works out who is speaking, and keeps the game state so the DM never has to say *"hold on, let me check that."*
Players never see it. It never speaks aloud.

> **Status: Phase 1 of 6 (foundation and listening).** Live transcript with speaker identification, corrections that
> stick, vocabulary, event log with undo/redo/rewind, command bar, phone-as-mic, cost tracking and privacy controls.
> Combat, rules, adventure PDFs, maps and recaps arrive in later phases (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Quick start

Requirements: Python 3.11+, Node 20+, Chrome/Edge/Firefox on the laptop.

```bash
./dev.sh
```

Then open **http://localhost:5173**. The first run creates a virtualenv, installs packages, creates `.env` from
`.env.example` and loads a demo campaign (*The Sunken Chapel*), so you can try it immediately.

Single-process mode (builds the UI, serves everything from http://localhost:8000):

```bash
make start
```

## API keys (`.env`)

| Key | Used for | Without it |
|---|---|---|
| `DEEPGRAM_API_KEY` | Default speech-to-text: streaming, speaker separation (diarization), name boosting | Switch to **local Whisper** in Settings, or type lines by hand |
| `ANTHROPIC_API_KEY` | Command bar (Claude) now; listener, rules answers and PDF parsing later | Command bar understands `undo`, `redo`, `rewind 5 min`, `note: …`, `vocab: …`, `pause`/`resume` |

The app never stops working when a key is missing, the network drops or a provider fails: it shows a small card and
carries on as a manual tracker. Audio is buffered while a provider is unreachable and caught up when it returns.

### Optional local extras

```bash
cd backend
.venv/bin/pip install -e ".[whisper]"   # offline speech-to-text (faster-whisper)
.venv/bin/pip install -e ".[voice]"     # voice fingerprints for speaker ID on the shared mic (pulls in PyTorch)
```

On Linux without a GPU, install the smaller CPU build of PyTorch first:
`.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu`.

Without `voice`, speaker ID still works via phone mics and via your corrections ("all from this voice").

## Running your first session

1. **Settings → Microphones.** Pick the laptop or room mic and press *Test / start*. Talk normally and drag the
   **silence gate** just above the level the meter shows when nobody is talking. Audio under the line is never sent
   anywhere.
2. **Settings → People & voices.** Edit the demo people or add your own (name + character). For each person, press
   **Enrol voice** and have them read the phrase from their usual seat (10 s). A second sample in their "character
   voice" helps.
3. *(Optional)* **Phone mic.** Press *Phone mic* next to a player. They scan the QR code on the same Wi-Fi, accept
   the one-time certificate warning, and tap *Start mic*. Everything from that phone is attributed to them. Zero, one or
   many phones all work.
4. **Speech, AI & cost.** Choose Deepgram (needs key) or local Whisper; set the per-session spending cap.
5. Press **Alt+L** (or *Not listening* in the top bar) to start. The **Live** tab shows the slim transcript; the
   **Transcript** tab shows everything, searchable.
6. **Fix anything, any time.** Click a line's text to correct it: a corrected name (e.g. *Strad → Strahd*) is added to
   the vocabulary and auto-fixed in future lines. Click a speaker name to relabel one line, or *all from this voice*
   to teach the copilot that voice. Every change is undoable.
7. **Ctrl+K** opens the command bar: *"undo that"*, *"note: the mayor lied"*, *"vocab: Vespera, Saltmere"*,
   *"rewind 5 min"*, *"pause listening"*.
8. **Settings → Privacy & data** shows exactly what goes where, exports a JSON backup, deletes stored audio, and ends
   the session.

### Keyboard shortcuts

| Keys | Action |
|---|---|
| `Ctrl+K` | Command bar |
| `Ctrl+Z` / `Ctrl+Shift+Z` (or `Ctrl+Y`) | Undo / redo |
| `Alt+L` | Start / pause listening |
| `Alt+1` … `Alt+0`, `Alt+-` | Switch tabs |
| `Enter` / `Esc` while editing a line | Save / cancel |

## Privacy

* The main app binds to `127.0.0.1` only. The phone-mic server (port 8443, LAN) exposes nothing but the phone page
  and an audio socket that accepts one person's token.
* Audio and transcripts stay on the laptop unless you choose a cloud speech provider. Silence is never sent.
* Raw audio is **not** stored unless you enable *Keep raw audio*; one click deletes it.
* Voice fingerprints are computed and stored locally.
* `data/` holds the SQLite database, certificates and optional audio. Back it up or delete it as you like.

## Development

```bash
make test      # backend tests (pytest) + frontend typecheck
make replay    # replay fixtures/demo_session.jsonl through the app and print the result
```

* `backend/scripts/replay_transcript.py <fixture.jsonl> [--fix "heard=correct"]` replays a transcript through the
  real app (in a temp database). Phase 2 extends it to print the listener's extracted events.
* Speech-to-text backends live behind one interface in `backend/app/stt/` (`deepgram`, `whisper`, `mock`).
  The `mock` backend plays a script, for tests and demos without a mic.
* Database migrations: `cd backend && .venv/bin/alembic revision --autogenerate -m "…"`; they run automatically at
  startup.

Rules and monster data will come from the CC-BY-4.0 5e SRD. Adventure content only ever comes from PDFs you upload.

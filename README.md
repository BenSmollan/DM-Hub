# DM Copilot

A quiet, hands-off co-pilot for a Dungeon Master running **in-person D&D 5e**. It runs on the DM's laptop, listens to the
table, works out who is speaking, and keeps the game state so the DM never has to say *"hold on, let me check that."*
Players never see it. It never speaks aloud.

> **Status: Phases 1–3 of 6 built (Phase 3: adventure ingestion).**
> Phase 1: live transcript with speaker identification, corrections that stick, vocabulary, event log with
> undo/redo/rewind, command bar (typed or push-to-talk), phone-as-mic, cost tracking and privacy controls.
> Phase 2: the **listener** tracks combat from what the table says (initiative, damage, healing, conditions,
> concentration, spell slots, death saves, turns), the **SRD** (2014 + 2024) with cited rules answers, character
> import (PDF / JSON / D&D Beyond best-effort), Party and Combat panels, and encounter difficulty.
> Phase 3: upload an **adventure PDF** and browse it as chapters, places, encounters, NPCs, secrets, treasure,
> hooks, read-aloud text, stat blocks and maps, each linked to its page; the copilot tracks **where the party is**
> from your narration and shows **what's likely next**.
> Encounter balancing from the book (Phase 4), map pins (Phase 5) and recaps/wiki (Phase 6) are next
> (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Install (Mac)

1. Download the project once: in Terminal, `git clone https://github.com/BenSmollan/DM-Hub.git` (or use GitHub's
   *Code → Download ZIP* and unzip it). You need [Node.js](https://nodejs.org) (LTS) installed.
2. In Finder, open the `DM-Hub` folder and **double-click `Install DM Copilot.command`**. (If macOS says it can't
   be opened, right-click it → *Open* → *Open*.) It sets everything up — its own Python 3.12, the speech and voice
   models, the app's screens — and puts **DM Copilot** in your Applications folder. This is the only time you
   need Terminal.
3. Open **DM Copilot** from Applications or Launchpad. To keep it in the Dock: right-click its Dock icon →
   *Options → Keep in Dock*.

Each time it starts it quietly downloads the latest version from GitHub (your data and keys are never touched),
starts in the background and opens its own window. Close the window and click the Dock icon to bring it back;
quit DM Copilot (⌘Q on its Dock icon) to stop it. Problems are logged to `~/Library/Logs/DM Copilot.log`.

The app runs on http://localhost:8765. Developers can still run `./dev.sh` (hot reload on :5173).

## API keys (`.env`)

| Key | Used for | Without it |
|---|---|---|
| `DEEPGRAM_API_KEY` | Paid speech-to-text (≈ $0.45 per hour of actual speech; new accounts usually get free credit): most accurate, separates speakers | **Free local Whisper** is used automatically. It runs on the laptop; enrol voices so it knows who's talking |
| `ANTHROPIC_API_KEY` | The listener (Claude Haiku 5.5 reads the table and reports events), the command bar, PDF parsing later | The **offline listener** handles explicit phrasing ("the goblin takes 8", "nineteen for Thorin", "I cast Bless"); the command bar understands the same, plus `undo`, `rewind 5 min`, `note: …`, `move the party to …` |

The app never stops working when a key is missing, the network drops or a provider fails: it shows a small card and
carries on as a manual tracker. Audio is buffered while a provider is unreachable and caught up when it returns.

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
7. **Combat by talking.** Say “roll initiative” and the copilot starts combat with the monsters you just described;
   spoken initiative rolls, damage, healing, conditions, spells and turn calls update the **Combat** tab. Clear changes
   apply automatically with an **Undo** card on the Live tab; unclear ones (“the closest one took 6”, a number from an
   unidentified voice) wait as **Apply?** cards with the likely options. Concentration checks (DC shown), death saves,
   recharge rolls and condition effects pop up when the rules call for them. Rules questions at the table (“can I
   hide as a bonus action?”) and spells being cast show the SRD text with its source.
8. **Ctrl+K** opens the command bar: *"undo that"*, *"note: the mayor lied"*, *"vocab: Vespera, Saltmere"*,
   *"rewind 5 min"*, *"pause listening"*, *"Grung has 5 HP left"*, *"give Lia inspiration"*. Hold the **🎙** button
   (or the `` ` `` key) to say a command instead; the room mic ignores what you say while holding it.
9. **Adventure tab → Upload adventure PDF.** Parsing runs in the background with a progress bar. Without a Claude key
   the outline comes from the page layout (headings, shaded read-aloud boxes, stat blocks, numbered rooms, “Name, a
   description” NPC introductions); with a key, Claude adds NPC motives and secrets, encounter tactics, items and
   hooks. Click any title or text to correct it, *Hide* wrong entries (both undoable), click a page number to see the
   original page. Narrate (“you descend into the crypt”, “you head to area 3”) or click **We're here**; the strip at
   the top shows the likely next places with their monsters, treasure and secrets. **Start this encounter** sends the
   room's monsters to the Combat tab (SRD stat blocks, or the book's own).
10. **Party tab → Add / import character**: the fillable 5e PDF sheet, a JSON export, or a D&D Beyond link
   (best effort: it has no official API). You always review and edit the result before it is saved.
11. **Settings → Privacy & data** shows exactly what goes where, exports a JSON backup, deletes stored audio, and ends
   the session.

### Keyboard shortcuts

| Keys | Action |
|---|---|
| `Ctrl+K` | Command bar |
| `Ctrl+Z` / `Ctrl+Shift+Z` (or `Ctrl+Y`) | Undo / redo |
| `Alt+L` | Start / pause listening |
| hold `` ` `` | Push-to-talk command |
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
  real app (temp database) and prints, per line, what the listener applied (AUTO), suggested (SUGGEST) and which rules
  cards appeared, then the final party/combat state. Fixtures: `combat_demo.jsonl` (a short fight) and
  `whisper_misheard_combat.jsonl` (the same fight as Whisper actually transcribed it from synthesized speech, with the
  monster's name misheard four different ways).
* **Run a fight as real speech:** `backend/scripts/make_demo_audio.py` synthesizes a fixture with four Piper TTS
  voices; `e2e/speech_combat.cjs` plays it into Chromium's microphone and drives the real UI (browser mic → Whisper →
  voice ID → listener), then prints the transcript, actions and final state.
* Speech-to-text backends live behind one interface in `backend/app/stt/` (`deepgram`, `whisper`, `mock`).
  The `mock` backend plays a script, for tests and demos without a mic.
* Database migrations: `cd backend && .venv/bin/alembic revision --autogenerate -m "…"`; they run automatically at
  startup.

Rules and monster data come from the 5e SRD 5.1 and 5.2 (CC-BY-4.0, see `backend/app/srd/ATTRIBUTION.md`), bundled
so they work offline; refresh with `backend/scripts/fetch_srd.py`. The 2024 SRD has no general rules sections in the
source data, so a 2024 campaign's rules answers fall back to the 2014 text and say so on the card. Adventure content
only ever comes from PDFs you upload.

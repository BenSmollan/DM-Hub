"""The Copilot service: one instance per running app.

Glues together the event log, tool layer, transcript store, audio pipeline,
voice ID, settings and cost tracking, and pushes every change to the UI hub.
Anything here may fail at runtime (mic, network, LLM); failures degrade to
manual mode and are reported as status, never raised into the UI loop.
"""
from __future__ import annotations

import asyncio
import time
import logging
import shutil
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import func, select

from .audio.pipeline import AudioChannel, AudioManager, ChannelInfo
from .audio.voiceid import VoiceID
from .config import RUNTIME_DEFAULTS, env
from .db import init_engine, run_migrations, session_scope
from .events.log import EventLog, NewEvent, undone_groups
from .events.tools import TOOLS, ToolContext, ToolError, apply_replacements
from .models import Campaign, GameSession, Setting, TranscriptLine, Usage, VoiceSample, utcnow
from .realtime import Hub
from .stt import PROVIDERS, STTResult, effective_provider, make_backend
from .stt.base import SAMPLE_RATE

log = logging.getLogger(__name__)
VOICE_MODEL_TAG = "@wespeaker34"  # voice prints from other models are ignored


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


class Copilot:
    def __init__(self, db_url: str | None = None):
        self.db_url = db_url
        self.hub = Hub()
        self.voice = VoiceID()
        self.line_emb: OrderedDict[int, np.ndarray] = OrderedDict()   # recent line embeddings (for learning)
        self.epoch_votes: dict[str, str] = {}
        from .audio.voiceid import VoiceClusters
        self.voice_clusters = VoiceClusters(threshold=0.6)
        self._held: list[dict] = []                 # lines waiting to see if another mic heard them too
        self._heard: deque = deque()                # recently ingested lines (for the same check)
        self._dup_task: asyncio.Task | None = None
        import time as _t
        self.voice_run = 1_000_000 + int(_t.time()) % 1_000_000_000   # names taught to our voice groups belong to this run
        self._settings: dict = {}
        self._status_pending = False
        self.session_cost = 0.0
        self.audio: AudioManager | None = None
        self.ptt_windows: list[list[float]] = []   # [start, end] wall times when the DM held push-to-talk

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        run_migrations(self.db_url)
        init_engine(self.db_url)
        self._load_settings()
        from . import srd
        self.srd_count = srd.ensure_indexed()
        from .seed import ensure_campaign
        self.campaign_id = ensure_campaign(self)
        self.log = EventLog(self.campaign_id)
        self.session_id = self._current_or_new_session()
        self.session_cost = self._sum_cost(self.session_id)
        self._refresh_voice_profiles()
        self.audio = AudioManager(settings=self.settings, make_backend=self._make_backend,
                                  on_result=self.on_result, on_status=self.status_changed, on_bill=self.bill_stt)
        self.audio.audio_dir = env.audio_dir / f"session_{self.session_id}"
        self.audio.start()
        asyncio.get_running_loop().create_task(self._nudge_loop())
        from .listener import Listener
        self.listener = Listener(self)
        from .adventure.service import Adventures
        self.adventures = Adventures(self)
        from .maps import Maps
        self.maps = Maps(self)
        if self.voice.available:  # download (first run) and load the speaker model in the background
            async def _warm():
                await asyncio.to_thread(self.voice.warm)
                self._refresh_voice_profiles()
                self.status_changed()
            asyncio.get_running_loop().create_task(_warm())

    async def stop(self) -> None:
        if self.audio:
            await self.audio.shutdown()

    # ------------------------------------------------------------------ settings
    def _load_settings(self) -> None:
        with session_scope() as s:
            stored = {r.key: r.value for r in s.scalars(select(Setting))}
        self._settings = {**RUNTIME_DEFAULTS,
                          **{k: v for k, v in stored.items() if k in RUNTIME_DEFAULTS or k.startswith("_")}}

    def settings(self) -> dict:
        return self._settings

    def _store_setting(self, key, value) -> None:
        with session_scope() as s:
            s.merge(Setting(key=key, value=value))
        self._settings[key] = value

    async def update_settings(self, patch: dict) -> dict:
        unknown = set(patch) - set(RUNTIME_DEFAULTS)
        if unknown:
            raise ToolError(f"Unknown settings: {', '.join(sorted(unknown))}")
        if "stt_provider" in patch and patch["stt_provider"] not in PROVIDERS:
            raise ToolError(f"Unknown STT provider {patch['stt_provider']}")
        provider_keys = {"stt_provider", "stt_model", "stt_language", "whisper_model", "whisper_device"}
        for k, v in patch.items():
            self._store_setting(k, v)
        if provider_keys & set(patch) and self.audio:
            await self.audio.reset_backends()
        self.hub.send("settings", self.public_settings())
        self._check_cap()
        return self.public_settings()

    def public_settings(self) -> dict:
        return {k: v for k, v in self._settings.items() if not k.startswith("_")}

    # ------------------------------------------------------------------ sessions
    def _current_or_new_session(self) -> int:
        with session_scope() as s:
            cur = s.scalars(select(GameSession).where(GameSession.campaign_id == self.campaign_id,
                                                      GameSession.ended_at.is_(None))
                            .order_by(GameSession.id.desc())).first()
            if cur:
                return cur.id
            n = s.scalar(select(func.count()).select_from(GameSession).where(GameSession.campaign_id == self.campaign_id))
            gs = GameSession(campaign_id=self.campaign_id, number=(n or 0) + 1)
            s.add(gs)
            s.flush()
            return gs.id

    def _session_number(self) -> int | None:
        try:
            return self.session_info()["number"]
        except Exception:
            return None

    def session_info(self) -> dict:
        with session_scope() as s:
            gs = s.get(GameSession, self.session_id)
            return {"id": gs.id, "number": gs.number, "title": gs.title, "started_at": _iso(gs.started_at),
                    "ended_at": _iso(gs.ended_at)}

    def previous_session_id(self) -> int | None:
        with session_scope() as s:
            prev = s.scalars(select(GameSession).where(GameSession.campaign_id == self.campaign_id,
                                                       GameSession.id < self.session_id).order_by(GameSession.id.desc())).first()
            return prev.id if prev else None

    async def end_session(self) -> dict:
        with session_scope() as s:
            s.get(GameSession, self.session_id).ended_at = utcnow()
        return await self.new_session()

    async def new_session(self) -> dict:
        self.session_id = self._current_or_new_session()
        self.session_cost = self._sum_cost(self.session_id)
        if self.audio:
            self.audio.audio_dir = env.audio_dir / f"session_{self.session_id}"
        self.hub.send("reload", {})
        return self.session_info()

    # ------------------------------------------------------------------ tools
    def _ctx(self) -> ToolContext:
        return ToolContext(state=self.log.state, get_line=self.get_line, find_lines=self.find_lines,
                           scenes=lambda: self.adventures.scenes() if getattr(self, "adventures", None) else [],
                           adventure_node=lambda i: self.adventures.node(i) if getattr(self, "adventures", None) else None,
                           session_number=self._session_number())

    async def execute(self, name: str, params: dict, *, actor: str = "dm", source_line_ids: list[int] | None = None,
                      confidence: float | None = None, extra_events: list[NewEvent] | None = None) -> str | None:
        spec = TOOLS.get(name)
        if spec is None:
            raise ToolError(f"Unknown tool '{name}'")
        p = spec.params.model_validate(params or {})
        if name == "undo":
            gid = self.log.undo(p.group_id, actor=actor, session_id=self.session_id)
        elif name == "redo":
            gid = self.log.redo(actor=actor, session_id=self.session_id)
        elif name == "rewind":
            gid = self.log.rewind(datetime.now(timezone.utc) - timedelta(minutes=p.minutes),
                                  actor=actor, session_id=self.session_id)
        else:
            ctx = self._ctx()
            evs: list[NewEvent] = spec.fn(ctx, p)
            if evs and extra_events:
                evs = evs + extra_events
            for e in evs:
                if source_line_ids:
                    e.source_line_ids = e.source_line_ids or source_line_ids
                if confidence is not None:
                    e.confidence = confidence
            gid = self.log.append(evs, actor=actor, tool=name, session_id=self.session_id) or None
            for fn in ctx.deferred:
                fn()
            if gid and name == "set_line_speaker":
                self._learn_voices(gid, evs)
        if gid:
            self._after_change(gid)
        return gid

    def log_append(self, evs: list[NewEvent], *, actor: str, tool: str) -> str | None:
        gid = self.log.append(evs, actor=actor, tool=tool, session_id=self.session_id) or None
        if gid:
            self._after_change(gid)
        return gid

    async def accept_suggestion(self, sid: str, option: int | None = None) -> str | None:
        sug = self.log.state["suggestions"].get(sid)
        if not sug:
            raise ToolError("That suggestion is no longer open")
        params = sug["options"][option]["params"] if option is not None and sug.get("options") else sug["params"]
        resolve = [NewEvent("suggestion_resolve", {"id": sid, "outcome": "accepted"}, "")]
        gid = await self.execute(sug["tool"], params, actor="dm", source_line_ids=sug.get("line_ids"), extra_events=resolve)
        if not gid:  # the tool had nothing to do any more: just close the card
            gid = self.log_append(resolve, actor="dm", tool="dismiss_suggestion")
        return gid

    def dismiss_suggestion(self, sid: str) -> str | None:
        if sid not in self.log.state["suggestions"]:
            return None
        return self.log_append([NewEvent("suggestion_resolve", {"id": sid, "outcome": "dismissed"}, "")],
                               actor="dm", tool="dismiss_suggestion")

    def _after_change(self, gid: str) -> None:
        group = next((g for g in reversed(self.log.groups()) if g["group_id"] == gid), None)
        self.hub.send("state", self.log.state)
        self.hub.send("action", group)
        touched = {ev["payload"].get("line_id") for ev in self.log.events if ev["group_id"] == gid}
        if group and group["is_undo"]:  # undo/redo may affect lines and learned voices of the target groups
            targets = next(e for e in self.log.events if e["group_id"] == gid)["payload"]["target_groups"]
            touched |= {ev["payload"].get("line_id") for ev in self.log.events if ev["group_id"] in targets}
            self._refresh_voice_profiles()
        for lid in touched - {None}:
            ln = self.get_line(lid)
            if ln:
                self.hub.send("line", ln)

    def group_summaries(self, gid: str) -> list[str]:
        return next((g["summaries"] for g in self.log.groups() if g["group_id"] == gid), [])

    # ------------------------------------------------------------------ transcript
    def _line_dict(self, r: TranscriptLine) -> dict:
        edit = self.log.state["line_edits"].get(str(r.id), {})
        return {"id": r.id, "session_id": r.session_id, "ts": _iso(r.ts), "t_start": r.t_start, "t_end": r.t_end,
                "channel": r.channel, "epoch": r.epoch, "diar_label": r.diar_label,
                "auto_person_id": r.person_id, "speaker_source": r.speaker_source, "speaker_conf": r.speaker_conf,
                "speaker_id": edit.get("person_id", r.person_id), "speaker_edited": "person_id" in edit,
                "text": edit.get("text", r.text), "raw_text": r.raw_text, "edited": "text" in edit,
                "confidence": r.confidence, "provider": r.provider,
                "person_id": edit.get("person_id", r.person_id)}

    def get_line(self, line_id: int) -> dict | None:
        with session_scope() as s:
            r = s.get(TranscriptLine, line_id)
            return self._line_dict(r) if r else None

    def find_lines(self, channel: str, epoch: int, label: int) -> list[dict]:
        with session_scope() as s:
            rows = s.scalars(select(TranscriptLine).where(TranscriptLine.channel == channel, TranscriptLine.epoch == epoch,
                                                          TranscriptLine.diar_label == label)).all()
            return [self._line_dict(r) for r in rows]

    def recent_lines(self, limit: int = 300, *, before_id: int | None = None, search: str | None = None,
                     session_id: int | None = None) -> list[dict]:
        with session_scope() as s:
            q = select(TranscriptLine).where(TranscriptLine.session_id == (session_id or self.session_id))
            if before_id:
                q = q.where(TranscriptLine.id < before_id)
            rows = s.scalars(q.order_by(TranscriptLine.id.desc()).limit(limit if not search else 5000)).all()
            out = [self._line_dict(r) for r in reversed(rows)]
        if search:
            needle = search.lower()
            out = [ln for ln in out if needle in ln["text"].lower() or needle in self.person_name(ln["speaker_id"]).lower()]
            out = out[-limit:]
        return out

    def person_name(self, pid: str | None) -> str:
        p = self.log.state["people"].get(pid or "")
        return p["name"] if p else "Unknown"

    async def ingest_line(self, *, text: str, channel: str, epoch: int = 0, diar_label: int | None = None,
                          person_id: str | None = None, speaker_source: str = "", speaker_conf: float | None = None,
                          t_start: float = 0.0, t_end: float = 0.0, confidence: float | None = None,
                          provider: str = "", embedding: np.ndarray | None = None, listen: bool = True) -> dict:
        fixed = apply_replacements(text, self.log.state["replacements"])
        with session_scope() as s:
            row = TranscriptLine(session_id=self.session_id, channel=channel, epoch=epoch, diar_label=diar_label,
                                 person_id=person_id, speaker_source=speaker_source, speaker_conf=speaker_conf,
                                 text=fixed, raw_text=text, t_start=t_start, t_end=t_end, confidence=confidence,
                                 provider=provider, embedding=embedding.astype("float32").tobytes() if embedding is not None else None)
            s.add(row)
            s.flush()
            line = self._line_dict(row)
        if embedding is not None:
            self.line_emb[line["id"]] = embedding
            while len(self.line_emb) > 1000:
                self.line_emb.popitem(last=False)
        self.hub.send("line", line)
        if listen and getattr(self, "listener", None):
            self.listener.on_line(line)
        return line

    # ------------------------------------------------------------------ audio → transcript
    def _make_backend(self):
        st = self.log.state
        vocab = [v["term"] for v in st["vocab"].values()]
        return make_backend(self.settings(), vocab)

    async def on_result(self, ch: AudioChannel, epoch: int, r: STTResult, t0: float, t1: float) -> None:
        if not r.is_final:
            self.hub.send("interim", {"channel": ch.info.id, "text": r.text, "diar_label": r.speaker,
                                      "person_id": ch.info.person_id})
            return
        if not r.text.strip():
            return
        import time
        command = ch.info.kind in ("room", "personal") and self.in_ptt(time.time(), max(0.0, t1 - t0))
        parts = [{"t0": t0, "t1": t1, "text": r.text.strip()}]
        if (r.words and r.speaker is None and ch.info.kind == "room" and not command and self.voice.available
                and self.voice.profiles and t1 - t0 >= 3.0):
            from .audio.voiceid import split_by_speaker
            pcm = ch.slice(int(t0 * SAMPLE_RATE), int(t1 * SAMPLE_RATE))
            try:   # one stretch of speech, several people: one line each
                parts = await asyncio.to_thread(split_by_speaker, self.voice, pcm, t0, r.words,
                                                self.settings()["voice_match_threshold"])
            except Exception:
                log.exception("speaker split failed")
        ch.lines += len(parts)
        for part in parts:
            item = {"ch": ch, "epoch": epoch, "label": r.speaker, "t0": part["t0"], "t1": part["t1"], "text": part["text"],
                    "command": command, "confidence": r.confidence}
            if len(self.audio.channels) > 1 and not command:
                self._hold_for_duplicates(item)        # another mic may have heard the same sentence
            else:
                await self._ingest_heard(item)
        self.hub.send("interim", {"channel": ch.info.id, "text": "", "diar_label": r.speaker})

    # ------------------------------------------------------------------ one sentence, several mics
    DUP_HOLD_S = 2.0       # minimum wait; then until the other mics have caught up (at most 25 s more)

    def _hold_for_duplicates(self, item: dict) -> None:
        """With several mics live (laptop + phones), the same sentence is often heard by more than one. Hold each
        line briefly, then keep the copy from the mic closest to the speaker (highest level over that mic's own
        background noise) and drop the others; words a losing copy heard that the winner didn't are kept."""
        ch = item["ch"]
        item["w0"], item["w1"] = ch.wall_time(item["t0"]), ch.wall_time(item["t1"])
        pcm = ch.slice(int(item["t0"] * SAMPLE_RATE), int(item["t1"] * SAMPLE_RATE)).astype(np.float32) / 32768
        loud = float(np.sqrt(np.mean(pcm ** 2))) if len(pcm) else 0.0
        item["snr"] = loud / max(getattr(ch, "noise", 0.003), 0.0005)
        item["tokens"] = item["text"].split()
        item["words"] = [_norm_word(t) for t in item["tokens"]]
        item["release"] = time.time() + self.DUP_HOLD_S
        self._held.append(item)
        if self._dup_task is None or self._dup_task.done():
            self._dup_task = asyncio.get_running_loop().create_task(self._release_held())

    async def _release_held(self) -> None:
        while self._held:
            await asyncio.sleep(0.4)
            now = time.time()

            def ready(x: dict) -> bool:
                """Every other mic that heard speech then has finished transcribing that stretch (or 25 s passed)."""
                if now < x["release"]:
                    return False
                if now > x["release"] + 25:
                    return True
                for c in list(self.audio.channels.values()):
                    if c is x["ch"] or not c.heard_speech(x["w0"], x["w1"]):
                        continue
                    if c.result_wall < x["w1"] - 1.0 and (c.queue or c.stt is not None):
                        return False
                return True
            for item in sorted([x for x in self._held if ready(x)], key=lambda x: x["w0"]):
                if item not in self._held:
                    continue
                self._held.remove(item)
                others = [x for x in self._held + list(self._heard) if x["ch"] is not item["ch"]]
                beaten, keep = False, list(range(len(item["words"])))
                for o in others:
                    if not _overlap(item, o):
                        continue
                    common = _common_words(item["words"], o["words"])
                    if common < 2 or common < 0.5 * min(len(item["words"]), len(o["words"])):
                        continue                                    # different sentences at the same time
                    if o["snr"] > item["snr"]:
                        beaten = True
                        keep = [i for i in keep if i in set(_without_idx(item["words"], o["words"]))]
                    elif o in self._held:                           # this copy wins: the other is dropped
                        self._held.remove(o)
                if beaten:
                    if len(keep) >= 4 and len(keep) >= 0.3 * len(item["words"]):
                        toks = [item["tokens"][i] for i in keep]
                        item = {**item, "text": " ".join(toks), "tokens": toks, "words": [item["words"][i] for i in keep]}
                    else:
                        log.info("dropped a duplicate heard on %s: %s", item["ch"].info.id, item["text"][:60])
                        continue
                self._heard.append(item)
                try:
                    await self._ingest_heard(item)
                except Exception:
                    log.exception("ingest failed")
            cutoff = time.time() - 60
            while self._heard and self._heard[0]["w1"] < cutoff:
                self._heard.popleft()

    async def _ingest_heard(self, item: dict) -> None:
        ch = item["ch"]
        pid, src, conf, emb, label, line_epoch = await self._resolve_speaker(ch, item["epoch"], item["label"], item["t0"], item["t1"])
        await self.ingest_line(text=item["text"], channel=ch.info.id, epoch=line_epoch, diar_label=label,
                               person_id=pid, speaker_source="command" if item["command"] else src, speaker_conf=conf,
                               t_start=item["t0"], t_end=item["t1"], confidence=item["confidence"],
                               provider=effective_provider(self.settings()), embedding=emb, listen=not item["command"])

    async def _resolve_speaker(self, ch: AudioChannel, epoch: int, label: int | None, t0: float, t1: float):
        """Phone channel = ground truth; then DM-taught voice labels; then enrolled voiceprints."""
        if ch.info.kind in ("phone", "personal") and ch.info.person_id:
            return ch.info.person_id, "channel", 1.0, None, label, epoch
        emb = None
        if self.voice.available:
            pcm = ch.slice(int(t0 * SAMPLE_RATE), int(t1 * SAMPLE_RATE))
            try:
                emb = await asyncio.to_thread(self.voice.embed, pcm)
            except Exception:
                log.exception("voice embedding failed")
        if label is None and emb is not None:
            # no diarization from the speech engine: group voices ourselves, so relabelling one line of a
            # voice teaches all of them (labels start at 100 to stay clear of an engine's own labels)
            label = 100 + self.voice_clusters.label(ch.info.id, emb)
        if label is not None and label >= 100:
            epoch = self.voice_run  # our voice groups last while the app runs, not one speech-engine connection
        key = f"{ch.info.id}|{epoch}|{label}"
        if label is not None and key in self.log.state["diar_map"]:
            return self.log.state["diar_map"][key], "learned", 0.95, emb, label, epoch
        if emb is not None:
            thr = self.settings()["voice_match_threshold"]
            pid, score = self.voice.match(emb, thr)
            if pid and label is not None and label >= 100:
                # a look-alike voice: one line may clear the bar, but the whole group of lines in this voice
                # (a steadier average) must resemble the person too
                c, n = self.voice_clusters.centroid(ch.info.id, label - 100)
                if c is not None and n >= 3 and float(c @ self.voice.profiles[pid]) < thr + 0.03:
                    pid = None
            if pid:
                if label is not None and label < 100:      # the engine's own diarization: trust its grouping
                    self.epoch_votes[key] = pid
                return pid, "voiceprint", round(score, 3), emb, label, epoch
        if label is not None and label < 100 and key in self.epoch_votes:
            return self.epoch_votes[key], "voiceprint", 0.6, emb, label, epoch
        return None, "", None, emb, label, epoch

    # ------------------------------------------------------------------ pacing nudges (optional, off by default)
    async def _nudge_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                self.check_nudges()
            except Exception:
                log.exception("nudge check failed")

    def check_nudges(self, now: datetime | None = None) -> list[str]:
        if not self.settings().get("spotlight_nudges"):
            return []
        from .listener.heuristics import Card
        now = now or datetime.now(timezone.utc)
        lines = self.recent_lines(2000)
        out = []
        if lines and (now - datetime.fromisoformat(lines[-1]["ts"])).total_seconds() < 300:   # the table is active
            quiet = self.settings().get("quiet_minutes", 20)
            for pid, p in self.log.state["people"].items():
                if p["role"] != "player":
                    continue
                spoke = [ln for ln in lines if ln["speaker_id"] == pid]
                last = datetime.fromisoformat(spoke[-1]["ts"]) if spoke else datetime.fromisoformat(self.session_info()["started_at"])
                mins = (now - last).total_seconds() / 60
                if mins >= quiet:
                    out.append(f"{p['name']} has been quiet for {int(mins)} minutes")
        started = datetime.fromisoformat(self.session_info()["started_at"])
        every = self.settings().get("break_every_minutes", 90)
        played = (now - started).total_seconds() / 60
        if every and played >= every:
            out.append(f"You've been playing {int(played // 60)}h{int(played % 60):02d}: a short break?")
        for text in out:
            key = "nudge:" + text.split(" has been")[0].split(":")[0] + (f":{int(played // every)}" if "break" in text else "")
            self.listener.add_card(Card("nudge", "Pacing", text, "", None, "", key))
        return out

    # ------------------------------------------------------------------ push-to-talk
    def set_ptt(self, held: bool) -> None:
        import time
        now = time.time()
        if held:
            self.ptt_windows = [w for w in self.ptt_windows if now - w[1] < 120] + [[now, float("inf")]]
        elif self.ptt_windows and self.ptt_windows[-1][1] == float("inf"):
            self.ptt_windows[-1][1] = now

    def in_ptt(self, line_end_wall: float, duration: float) -> bool:
        start = line_end_wall - duration - 1.0
        return any(start <= w[1] + 2.5 and line_end_wall >= w[0] for w in self.ptt_windows)

    # ------------------------------------------------------------------ voices
    def _refresh_voice_profiles(self) -> None:
        undone = undone_groups(self.log.events)
        people = self.log.state["people"]
        samples: dict[str, list[np.ndarray]] = {}
        with session_scope() as s:
            for vs in s.scalars(select(VoiceSample).where(VoiceSample.campaign_id == self.campaign_id)):
                if vs.person_id in people and (vs.group_id or "") not in undone and vs.source.endswith(VOICE_MODEL_TAG):
                    samples.setdefault(vs.person_id, []).append(np.frombuffer(vs.embedding, dtype=np.float32))
        self.voice.set_samples(samples)
        self._voice_counts = {pid: len(v) for pid, v in samples.items()}

    def _learn_voices(self, gid: str, evs: list[NewEvent]) -> None:
        """Every time the DM says who really spoke a line, that line's voice becomes a sample for that person
        (undoing the correction removes it again)."""
        added = 0
        with session_scope() as s:
            for e in evs:
                if e.type != "line_speaker_set" or not e.payload["person_id"]:
                    continue
                emb = self.line_emb.get(e.payload["line_id"])
                if emb is None:                                   # an older line: its voice print is stored with it
                    row = s.get(TranscriptLine, e.payload["line_id"])
                    if row is not None and row.embedding and len(row.embedding) == 256 * 4:
                        emb = np.frombuffer(row.embedding, dtype=np.float32)
                if emb is not None:
                    s.add(VoiceSample(campaign_id=self.campaign_id, person_id=e.payload["person_id"], source="correction" + VOICE_MODEL_TAG,
                                      embedding=emb.astype(np.float32).tobytes(), group_id=gid))
                    added += 1
        if added:
            self._refresh_voice_profiles()

    async def enroll(self, person_id: str, pcm: bytes) -> dict:
        if person_id not in self.log.state["people"]:
            raise ToolError("Unknown person")
        await asyncio.to_thread(self.voice.retry_if_failed, 0)
        if not self.voice.available:
            return {"ok": False, "message": self.voice.reason, "samples": 0}
        arr = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
        emb = await asyncio.to_thread(self.voice.embed, arr)
        if emb is None:
            return {"ok": False, "message": "Couldn't hear enough speech. Read the whole phrase, a little closer to the mic.",
                    "samples": self._voice_counts.get(person_id, 0)}
        with session_scope() as s:
            s.add(VoiceSample(campaign_id=self.campaign_id, person_id=person_id, embedding=emb.tobytes(), source="enroll" + VOICE_MODEL_TAG))
        self._refresh_voice_profiles()
        self.hub.send("voices", self.voice_summary())
        return {"ok": True, "message": "Voice saved.", "samples": self._voice_counts.get(person_id, 0)}

    async def clear_voice(self, person_id: str) -> None:
        with session_scope() as s:
            for vs in s.scalars(select(VoiceSample).where(VoiceSample.person_id == person_id)):
                s.delete(vs)
        self._refresh_voice_profiles()
        self.hub.send("voices", self.voice_summary())

    def voice_summary(self) -> dict:
        return {"available": self.voice.available, "reason": self.voice.reason, "counts": self._voice_counts}

    # ------------------------------------------------------------------ listening / status
    async def set_paused(self, paused: bool, reason: str = "") -> None:
        await self.audio.set_paused(paused, reason or ("Paused by DM" if paused else ""))
        self.status_changed()

    def status(self) -> dict:
        s = self.settings()
        eff = effective_provider(s)
        prov = PROVIDERS[eff]
        return {
            "listening": not self.audio.paused, "pause_reason": self.audio.pause_reason,
            "stt_provider": eff, "stt_setting": s["stt_provider"], "stt_label": prov["label"],
            "stt_ready": eff != "deepgram" or bool(env.deepgram_api_key),
            "llm_ready": bool(env.anthropic_api_key),
            "channels": self.audio.describe(),
            "phones_seen": {pid: round(time.time() - t) for pid, t in getattr(self, "phone_seen", {}).items()},
            "cost": {"session_usd": round(self.session_cost, 4), "cap_usd": s["spend_cap_usd"]},
            "voice": self.voice_summary(),
            "phone_enabled": env.phone_enabled,
            "listener": self.listener.status() if getattr(self, "listener", None) else {},
        }

    def status_changed(self) -> None:
        if self._status_pending:
            return
        self._status_pending = True

        async def flush():
            await asyncio.sleep(0.2)
            self._status_pending = False
            self.hub.send("status", self.status())
        try:
            asyncio.get_running_loop().create_task(flush())
        except RuntimeError:
            self._status_pending = False

    # ------------------------------------------------------------------ costs
    def _sum_cost(self, session_id: int) -> float:
        with session_scope() as s:
            return float(s.scalar(select(func.coalesce(func.sum(Usage.cost_usd), 0.0)).where(Usage.session_id == session_id)))

    def _add_usage(self, kind: str, provider: str, units: dict, cost: float, detail: str = "") -> None:
        with session_scope() as s:
            s.add(Usage(session_id=self.session_id, kind=kind, provider=provider, units=units, cost_usd=cost, detail=detail))
        self.session_cost += cost
        self._check_cap()

    def bill_stt(self, seconds: float) -> None:
        provider = effective_provider(self.settings())
        cost = seconds / 60 * self.settings()["stt_rate_per_min"] if PROVIDERS[provider]["cloud"] else 0.0
        self._add_usage("stt", provider, {"seconds": round(seconds, 2)}, cost)

    def record_llm_usage(self, model: str, usage, detail: str) -> None:
        price = self.settings()["llm_prices"].get(model, [0, 0, 0, 0])
        inp, out = usage.input_tokens or 0, usage.output_tokens or 0
        cr, cw = getattr(usage, "cache_read_input_tokens", 0) or 0, getattr(usage, "cache_creation_input_tokens", 0) or 0
        cost = (inp * price[0] + out * price[1] + cr * price[2] + cw * price[3]) / 1e6
        self._add_usage("llm", model, {"in": inp, "out": out, "cache_read": cr, "cache_write": cw}, cost, detail)

    def _check_cap(self) -> None:
        cap = self.settings()["spend_cap_usd"]
        if cap and self.session_cost >= cap and self.audio and not self.audio.paused:
            asyncio.get_running_loop().create_task(self.set_paused(True, f"Spending cap ${cap:.2f} reached"))
            self.hub.send("notice", {"level": "warn", "text": f"Spending cap reached (${cap:.2f}); listening paused. "
                                                              "Raise the cap in Settings to continue."})

    def cost_breakdown(self) -> dict:
        with session_scope() as s:
            rows = s.execute(select(Usage.kind, Usage.provider, func.sum(Usage.cost_usd), func.count())
                             .where(Usage.session_id == self.session_id).group_by(Usage.kind, Usage.provider)).all()
            started = s.get(GameSession, self.session_id).started_at
        hours = max((datetime.now(timezone.utc) - (started if started.tzinfo else started.replace(tzinfo=timezone.utc)))
                    .total_seconds() / 3600, 1 / 60)
        return {"session_usd": round(self.session_cost, 4), "per_hour_usd": round(self.session_cost / hours, 3),
                "items": [{"kind": k, "provider": p, "usd": round(c or 0, 4), "calls": n} for k, p, c, n in rows]}

    # ------------------------------------------------------------------ encounters
    def encounter_report(self, method: str | None = None) -> dict:
        from .encounters import evaluate, scale_suggestions
        st = self.log.state
        method = method or st["campaign"]["rules_version"]
        levels = [c.get("level", 1) for c in st["characters"].values() if not st["party"].get(c["id"], {}).get("dead")]
        mons = [{"name": c.get("base", c["name"]), "cr": c.get("statblock", {}).get("cr", 0),
                 "xp": c.get("statblock", {}).get("xp", 0)}
                for c in st["combat"]["combatants"].values() if c.get("kind") == "monster"]
        out = evaluate(levels, mons, method)
        out["scaling"] = scale_suggestions(levels, mons, method)
        return out

    # ------------------------------------------------------------------ privacy / data
    def privacy(self) -> list[dict]:
        s = self.settings()
        prov = PROVIDERS[effective_provider(s)]
        return [
            {"what": "Microphone audio (speech only, silence is never sent)", "goes_to": prov["destination"],
             "leaves_laptop": prov["cloud"]},
            {"what": "Vocabulary list (names) for recognition boosting", "goes_to": prov["destination"],
             "leaves_laptop": prov["cloud"]},
            {"what": "Command bar text + recent transcript + party names", "goes_to":
                "Anthropic Claude API" if env.anthropic_api_key else "nowhere (no API key)",
             "leaves_laptop": bool(env.anthropic_api_key)},
            {"what": "Voice fingerprints (enrollment)", "goes_to": "this laptop only", "leaves_laptop": False},
            {"what": "Uploaded adventure PDFs", "goes_to": ("this laptop; the text is sent to the Anthropic Claude API to "
                                                            "build the outline") if env.anthropic_api_key else "this laptop only",
             "leaves_laptop": bool(env.anthropic_api_key)},
            {"what": "Transcript, events, notes, settings", "goes_to": f"this laptop ({env.data_dir})", "leaves_laptop": False},
            {"what": "Raw session audio", "goes_to": "this laptop" if s["keep_audio"] else "not stored",
             "leaves_laptop": False},
        ]

    def delete_session_audio(self) -> int:
        removed = 0
        if env.audio_dir.exists():
            for d in env.audio_dir.iterdir():
                if d.is_dir():
                    removed += sum(1 for _ in d.iterdir())
                    shutil.rmtree(d, ignore_errors=True)
        for ch in self.audio.channels.values():
            if ch._file:
                ch._file.close()
                ch._file = None
        return removed

    def export(self) -> dict:
        with session_scope() as s:
            sessions = [{"id": g.id, "number": g.number, "title": g.title, "started_at": _iso(g.started_at),
                         "ended_at": _iso(g.ended_at)}
                        for g in s.scalars(select(GameSession).where(GameSession.campaign_id == self.campaign_id))]
            camp = s.get(Campaign, self.campaign_id)
            lines = [self._line_dict(r) for r in s.scalars(
                select(TranscriptLine).join(GameSession).where(GameSession.campaign_id == self.campaign_id)
                .order_by(TranscriptLine.id))]
        return {"format": "dm-copilot-export/1", "exported_at": datetime.now(timezone.utc).isoformat(),
                "campaign": {"id": camp.id, "name": camp.name, "rules_version": camp.rules_version},
                "sessions": sessions, "events": self.log.events, "state": self.log.state, "transcript": lines,
                "settings": self.public_settings()}

    def bootstrap(self) -> dict:
        return {"campaign_id": self.campaign_id, "session": self.session_info(), "state": self.log.state,
                "lines": self.recent_lines(300), "actions": [g for g in self.log.groups()[-50:]],
                "settings": self.public_settings(), "status": self.status(), "providers": PROVIDERS,
                "cards": list(self.listener.cards),
                "tools": sorted(TOOLS)}


__all__ = ["Copilot", "ChannelInfo"]



def _norm_word(t: str) -> str:
    import re
    return re.sub(r"[^a-z0-9']", "", t.lower())


def _common_words(a: list[str], b: list[str]) -> int:
    import difflib
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())


def _without_idx(a: list[str], b: list[str]) -> list[int]:
    """Positions of a's words that aren't part of the stretches it shares with b."""
    import difflib
    keep = [True] * len(a)
    for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        if m.size >= 2:
            for i in range(m.a, m.a + m.size):
                keep[i] = False
    return [i for i, k in enumerate(keep) if k]


def _overlap(x: dict, y: dict, slack: float = 1.5) -> bool:
    return x["w0"] - slack < y["w1"] and y["w0"] - slack < x["w1"]

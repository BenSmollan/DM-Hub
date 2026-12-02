"""SQLAlchemy models (Phase 1 subset).

Design rule: *mutable play state* (people, vocabulary, transcript corrections,
notes, later HP/conditions/initiative...) is never stored directly. It is
derived by folding the append-only `events` table (see app/events/).
Tables here hold either the log itself, raw ingest (transcript lines, voice
samples, usage), or reference content. Later phases add reference tables
(SRD rules/monsters, adventure outline, maps); see docs/DATA_MODEL.md.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, LargeBinary, String, Text, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Campaign(Base):
    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    rules_version: Mapped[str] = mapped_column(String(10), default="2014")  # "2014" | "2024"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GameSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(200), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Event(Base):
    """Append-only log. Never UPDATE or DELETE rows (except whole-campaign deletion)."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    group_id: Mapped[str] = mapped_column(String(32), index=True)  # one tool call = one group = one undo step
    type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    actor: Mapped[str] = mapped_column(String(20), default="dm")    # dm | auto | command | system
    tool: Mapped[str] = mapped_column(String(60), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="applied")  # applied | suggested
    source_line_ids: Mapped[list] = mapped_column(JSON, default=list)
    undoable: Mapped[bool] = mapped_column(Boolean, default=True)


class TranscriptLine(Base):
    """Raw STT output. Corrections are events (line_text_edit / line_speaker_set)."""
    __tablename__ = "transcript_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    t_start: Mapped[float] = mapped_column(Float, default=0.0)   # seconds since channel opened
    t_end: Mapped[float] = mapped_column(Float, default=0.0)
    channel: Mapped[str] = mapped_column(String(80), default="room")
    epoch: Mapped[int] = mapped_column(Integer, default=0)       # STT connection number (diarization labels are per-epoch)
    diar_label: Mapped[int | None] = mapped_column(Integer, nullable=True)
    person_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # automatic attribution
    speaker_source: Mapped[str] = mapped_column(String(20), default="")       # channel | voiceprint | learned | dev
    speaker_conf: Mapped[float | None] = mapped_column(Float, nullable=True)
    text: Mapped[str] = mapped_column(Text)            # after vocabulary replacements
    raw_text: Mapped[str] = mapped_column(Text, default="")  # exactly what the STT returned
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    provider: Mapped[str] = mapped_column(String(30), default="")
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)   # voice print (float32 x256)


class VoiceSample(Base):
    __tablename__ = "voice_samples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[str] = mapped_column(String(32), index=True)
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # float32 vector
    source: Mapped[str] = mapped_column(String(20), default="enroll")  # enroll | correction
    group_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # learned via this action (undo forgets it)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict | list | str | float | int | bool | None] = mapped_column(JSON)


class Usage(Base):
    """Cost ledger (STT minutes, LLM tokens)."""
    __tablename__ = "usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String(10))       # stt | llm
    provider: Mapped[str] = mapped_column(String(40))
    units: Mapped[dict] = mapped_column(JSON, default=dict)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    detail: Mapped[str] = mapped_column(String(200), default="")


class Adventure(Base):
    __tablename__ = "adventures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(300))
    pages: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="queued")   # queued | reading | enriching | ready | error
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(String(300), default="")
    used_llm: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdventureNode(Base):
    """Parsed outline. Read-only after ingestion: DM corrections are events (adventure_edit) folded into state."""
    __tablename__ = "adventure_nodes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    adventure_id: Mapped[int] = mapped_column(ForeignKey("adventures.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ord: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    page_start: Mapped[int] = mapped_column(Integer, default=1)
    page_end: Mapped[int] = mapped_column(Integer, default=1)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(20), default="layout")   # layout | llm | dm

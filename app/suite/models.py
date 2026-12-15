"""Postgres domain rows with UUIDv7 identities, owner subjects and UTC timestamps.

Structured participant settings use JSONB; transcript content remains separate and never
enters events. Legacy DTO names at the service boundary preserve debate behaviour.
"""

from uuid import UUID

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from suite_auth import SessionRow  # noqa: F401
from suite_common.db import Base, IdMixin, OwnedMixin, TimestampMixin
from suite_common.events import OutboxRow, ProcessedEvent  # noqa: F401


class Debate(IdMixin, TimestampMixin, OwnedMixin, Base):
    __tablename__ = "debates"
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    scene_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    first_speaker: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_first_speaker: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    turn_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_limit_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    elapsed_active_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    auto_compact_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    keep_recent_turns: Mapped[int] = mapped_column(Integer, nullable=False)
    show_thinking: Mapped[bool] = mapped_column(Boolean, nullable=False)
    model_a_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_b_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_a_ctx_loaded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_a_ctx_guaranteed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_a_ctx_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_b_ctx_loaded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_b_ctx_guaranteed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_b_ctx_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    narrator_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    narrator_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    narrator_cadence_mode: Mapped[str] = mapped_column(Text, nullable=False)
    narrator_cadence_n: Mapped[int] = mapped_column(Integer, nullable=False)
    narrator_turns_until_next: Mapped[int | None] = mapped_column(Integer, nullable=True)
    narrator_ctx_loaded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    narrator_ctx_guaranteed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    narrator_ctx_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Message(IdMixin, TimestampMixin, OwnedMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("debate_id", "turn_index"),)
    provenance: Mapped[dict] = mapped_column(JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    debate_id: Mapped[UUID] = mapped_column(ForeignKey("debates.id", ondelete="CASCADE"), nullable=False)
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    sender: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    answered_model_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    answered_node: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    thinking: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    loaded_context_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_per_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    loadcoach_request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Compaction(IdMixin, TimestampMixin, OwnedMixin, Base):
    __tablename__ = "compactions"
    provenance: Mapped[dict] = mapped_column(JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    debate_id: Mapped[UUID] = mapped_column(ForeignKey("debates.id", ondelete="CASCADE"), nullable=False)
    through_message_id: Mapped[UUID] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    summarizer_model_id: Mapped[str] = mapped_column(Text, nullable=False)
    trigger_reason: Mapped[str] = mapped_column(Text, nullable=False)


class CustomPrompt(IdMixin, TimestampMixin, OwnedMixin, Base):
    __tablename__ = "custom_prompts"
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    style_category: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)


class Preferences(IdMixin, TimestampMixin, OwnedMixin, Base):
    __tablename__ = "preferences"
    __table_args__ = (UniqueConstraint("owner_sub"),)
    theme: Mapped[str] = mapped_column(String(80), default="steel")
    mode: Mapped[str] = mapped_column(String(16), default="dark")
    density: Mapped[str] = mapped_column(String(16), default="comfortable")
    legacy_theme: Mapped[str | None] = mapped_column(String(80), nullable=True)
    legacy_profile: Mapped[dict] = mapped_column(JSONB, default=dict)
    show_thinking_default: Mapped[bool] = mapped_column(Boolean, default=True)


class RuntimeSettings(IdMixin, TimestampMixin, Base):
    __tablename__ = "runtime_settings"
    name: Mapped[str] = mapped_column(String(80), unique=True)
    value: Mapped[dict] = mapped_column(JSONB)

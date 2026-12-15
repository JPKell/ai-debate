"""Async Postgres repositories preserving debate records and transactional events.

Public API callers supply owner subjects. The single-process orchestration service may
read by identity after the API's ownership check; mutations serialize on the parent row.
"""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from suite_common import NotFound
from suite_common.events import record_event
from suite_common.ids import uuid7
from suite_schemas import new_event

from app.schemas import CompactionRecord, CustomPromptRecord, DebateCreate, DebateRecord, MessageRecord

from .models import Compaction, CustomPrompt, Debate, Message, Preferences


def _now():
    return datetime.now(UTC)


def to_record(row, dto, **extra):
    """Convert a typed SQLAlchemy row to the existing service DTO without dropping fields."""
    values = {}
    for name in dto.model_fields:
        if name == "message_count":
            continue
        value = row.owner_sub if name == "user_id" else getattr(row, name)
        if isinstance(value, UUID):
            value = str(value)
        if isinstance(value, datetime):
            value = value.isoformat().replace("+00:00", "Z")
        values[name] = value
    return dto.model_validate({**values, **extra})


def row_values(record: BaseModel):
    """Convert DTO IDs/dates into DB values; JSON settings remain structured JSONB."""
    values = record.model_dump(mode="json", exclude={"message_count", "user_id"})
    for name in ("id", "debate_id", "through_message_id"):
        if name in values:
            values[name] = UUID(values[name])
    for name in ("created_at", "updated_at"):
        if name in values:
            values[name] = datetime.fromisoformat(values[name])
    return values


def _id(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError) as exc:
        raise NotFound() from exc


def event(session, row, verb):
    """Add a metadata-only change notification in the same transaction as its row."""
    record_event(
        session,
        new_event(
            source="ai-debate",
            type=f"debate.{verb}",
            subject={"type": "debate", "id": str(row.id), "version": row.version},
            actor_sub=row.owner_sub,
            sensitivity="s2",
        ),
    )


class DebatesRepository:
    """One short transaction per operation; no database session spans a model call."""

    def __init__(self, sessions):
        self.sessions = sessions

    async def _owned(self, session, debate_id, user_id=None, lock=False):
        stmt = select(Debate).where(Debate.id == _id(debate_id))
        if user_id is not None:
            stmt = stmt.where(Debate.owner_sub == user_id)
        if lock:
            stmt = stmt.with_for_update()
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise NotFound()
        return row

    async def create_debate(self, payload: DebateCreate, *, user_id: str):
        now = _now().isoformat()
        dto = DebateRecord(**payload.model_dump(), id=str(uuid7()), user_id=user_id, created_at=now, updated_at=now)
        row = Debate(**row_values(dto), owner_sub=user_id, version=1)
        async with self.sessions.begin() as s:
            s.add(row)
            await s.flush()
            event(s, row, "created")
        return to_record(row, DebateRecord)

    async def get_debate(self, debate_id, *, user_id=None):
        try:
            return await self.require_debate(debate_id, user_id=user_id)
        except NotFound:
            return None

    async def require_debate(self, debate_id, *, user_id=None):
        async with self.sessions() as s:
            row = await self._owned(s, debate_id, user_id)
            count = await s.scalar(select(func.count()).select_from(Message).where(Message.debate_id == row.id))
            return to_record(row, DebateRecord, message_count=count)

    async def list_debates(self, *, user_id=None):
        async with self.sessions() as s:
            stmt = select(Debate).order_by(Debate.updated_at.desc(), Debate.id.desc())
            if user_id is not None:
                stmt = stmt.where(Debate.owner_sub == user_id)
            rows = (await s.scalars(stmt)).all()
            counts = dict((await s.execute(select(Message.debate_id, func.count()).group_by(Message.debate_id))).all())
            return [to_record(row, DebateRecord, message_count=counts.get(row.id, 0)) for row in rows]

    async def page_debates(self, owner_sub, limit, cursor=None):
        """Page by last update and identity using bounded queries scoped to the owner."""
        from sqlalchemy import and_, or_
        from suite_common import SuiteError
        from suite_common.pagination import decode_cursor, encode_cursor

        async with self.sessions() as session:
            stmt = select(Debate).where(Debate.owner_sub == owner_sub)
            total = await session.scalar(select(func.count()).select_from(Debate).where(Debate.owner_sub == owner_sub))
            if cursor:
                data = decode_cursor(cursor)
                try:
                    stamp = datetime.fromisoformat(data["updated_at"])
                    after = UUID(data["id"])
                    if stamp.tzinfo is None:
                        raise ValueError("Missing timezone")
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    raise SuiteError("bad_request", "That page link is invalid. Start from the first page.") from exc
                stmt = stmt.where(or_(Debate.updated_at < stamp, and_(Debate.updated_at == stamp, Debate.id < after)))
            rows = list(
                await session.scalars(stmt.order_by(Debate.updated_at.desc(), Debate.id.desc()).limit(limit + 1))
            )
            more = len(rows) > limit
            rows = rows[:limit]
            ids = [r.id for r in rows]
            counts = (
                dict(
                    (
                        await session.execute(
                            select(Message.debate_id, func.count())
                            .where(Message.debate_id.in_(ids))
                            .group_by(Message.debate_id)
                        )
                    ).all()
                )
                if ids
                else {}
            )
            return {
                "items": [
                    to_record(r, DebateRecord, message_count=counts.get(r.id, 0)).model_dump(mode="json") for r in rows
                ],
                "total": total,
                "next_cursor": encode_cursor({"id": str(rows[-1].id), "updated_at": rows[-1].updated_at.isoformat()})
                if more
                else None,
            }

    async def update_debate(self, debate_id, patch, *, user_id=None):
        values = patch.model_dump(mode="json", exclude_unset=True)
        for k in list(values):
            if values[k] is None and k not in {"turn_limit", "time_limit_seconds"}:
                values.pop(k)
        if "title" in values:
            values["title"] = values["title"].strip()
        if any(k in values for k in ("narrator_enabled", "narrator_cadence_mode", "narrator_cadence_n")):
            values["narrator_turns_until_next"] = None
        return await self._patch(debate_id, values, user_id=user_id)

    async def _patch(self, debate_id, values, user_id=None):
        async with self.sessions.begin() as s:
            row = await self._owned(s, debate_id, user_id, lock=True)
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = _now()
            row.version += 1
            await s.flush()
            event(s, row, "updated")
        return await self.require_debate(debate_id, user_id=user_id)

    async def update_runtime_state(self, debate_id, **values):
        patch = {
            k: values[k]
            for k in ("status", "resolved_first_speaker", "elapsed_active_seconds")
            if values.get(k) is not None
        }
        for key, flag in (
            ("turn_limit", "update_turn_limit"),
            ("time_limit_seconds", "update_time_limit"),
            ("narrator_turns_until_next", "update_narrator_countdown"),
        ):
            if values.get(flag):
                patch[key] = values.get(key)
        if values.get("clear_error"):
            patch["last_error"] = None
        elif values.get("last_error") is not None:
            patch["last_error"] = values["last_error"]
        return await self._patch(debate_id, patch)

    async def update_model_context(self, debate_id, speaker, *, loaded=None, guaranteed=None, max_ctx=None):
        prefix = {"A": "model_a", "B": "model_b", "narrator": "narrator"}[speaker]
        await self._patch(
            debate_id,
            {
                f"{prefix}_ctx_{k}": v
                for k, v in (("loaded", loaded), ("guaranteed", guaranteed), ("max", max_ctx))
                if v is not None
            },
        )

    async def delete_debate(self, debate_id, *, user_id=None):
        async with self.sessions.begin() as s:
            row = await self._owned(s, debate_id, user_id, lock=True)
            row.version += 1
            event(s, row, "deleted")
            await s.delete(row)

    async def add_message(self, debate_id, **values):
        response_id = values.pop("response_id", None)
        async with self.sessions.begin() as s:
            row = await self._owned(s, debate_id, lock=True)
            last = await s.scalar(select(func.max(Message.turn_index)).where(Message.debate_id == row.id))
            dto = MessageRecord(
                **values,
                id=str(uuid7()),
                debate_id=debate_id,
                turn_index=(last or 0) + 1,
                created_at=_now().isoformat(),
            )
            config = (
                row.model_a_config
                if dto.sender == "A"
                else row.model_b_config
                if dto.sender == "B"
                else row.narrator_config
            )
            msg = Message(
                **row_values(dto),
                owner_sub=row.owner_sub,
                provenance={
                    "model": dto.answered_model_id or dto.model_id,
                    "prompt_id": "narrator-compose" if dto.sender == "narrator" else "debate-compose",
                    "prompt_version": "1.0.0",
                    "settings": config,
                    "request_id": dto.request_id,
                    "response_id": response_id,
                },
            )
            s.add(msg)
            row.updated_at = _now()
            row.version += 1
            await s.flush()
            event(s, row, "updated")
        return to_record(msg, MessageRecord)

    async def list_messages(self, debate_id):
        async with self.sessions() as s:
            rows = await s.scalars(
                select(Message).where(Message.debate_id == _id(debate_id)).order_by(Message.turn_index)
            )
            return [to_record(r, MessageRecord) for r in rows]

    async def count_model_turns(self, debate_id):
        async with self.sessions() as s:
            return await s.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.debate_id == _id(debate_id), Message.sender.in_(["A", "B"]))
            )

    async def add_compaction(self, debate_id, **values):
        metadata = values.pop("provenance_override", {})
        async with self.sessions.begin() as s:
            row = await self._owned(s, debate_id, lock=True)
            through = await s.get(Message, _id(values["through_message_id"]))
            if through is None or through.debate_id != row.id:
                raise NotFound()
            dto = CompactionRecord(**values, id=str(uuid7()), debate_id=debate_id, created_at=_now().isoformat())
            comp = Compaction(
                **row_values(dto),
                owner_sub=row.owner_sub,
                provenance={
                    "model": dto.summarizer_model_id,
                    "prompt_id": "summary-system",
                    "prompt_version": "1.0.0",
                    "settings": {"max_tokens": 700, "thinking_mode": "off"},
                    "request_id": metadata.get("request_id"),
                    "response_id": metadata.get("response_id"),
                },
            )
            s.add(comp)
            row.updated_at = _now()
            row.version += 1
            await s.flush()
            event(s, row, "updated")
        return to_record(comp, CompactionRecord)

    async def list_compactions(self, debate_id):
        async with self.sessions() as s:
            rows = await s.scalars(
                select(Compaction).where(Compaction.debate_id == _id(debate_id)).order_by(Compaction.id)
            )
            return [to_record(r, CompactionRecord) for r in rows]

    async def get_latest_compaction(self, debate_id):
        rows = await self.list_compactions(debate_id)
        return rows[-1] if rows else None

    async def fork_debate(self, debate_id, *, swap_sides=False, title=None, user_id=None):
        source = await self.require_debate(debate_id, user_id=user_id)
        a, b = source.model_a_config.model_copy(deep=True), source.model_b_config.model_copy(deep=True)
        if swap_sides:
            a.side, b.side = b.side, a.side
        payload = DebateCreate.model_validate(
            {
                **source.model_dump(),
                "title": title or f"{source.title} (Fork)",
                "model_a_config": a,
                "model_b_config": b,
            }
        )
        return await self.create_debate(payload, user_id=user_id or source.user_id)

    async def recover(self):
        """Pause interrupted debates before serving requests; never restart model work implicitly."""
        async with self.sessions.begin() as s:
            for row in await s.scalars(select(Debate).where(Debate.status == "running")):
                row.status = "paused"
                row.version += 1
                event(s, row, "updated")


class PromptsRepository:
    def __init__(self, sessions):
        self.sessions = sessions

    async def list_prompts(self, user_id):
        async with self.sessions() as s:
            rows = await s.scalars(
                select(CustomPrompt).where(CustomPrompt.owner_sub == user_id).order_by(CustomPrompt.id.desc())
            )
            return [to_record(r, CustomPromptRecord) for r in rows]

    async def create_prompt(self, user_id, payload):
        now = _now().isoformat()
        dto = CustomPromptRecord(
            **payload.model_dump(), id=str(uuid7()), user_id=user_id, created_at=now, updated_at=now
        )
        row = CustomPrompt(**row_values(dto), owner_sub=user_id)
        async with self.sessions.begin() as s:
            s.add(row)
        return to_record(row, CustomPromptRecord)

    async def update_prompt(self, user_id, prompt_id, patch):
        async with self.sessions.begin() as s:
            row = await s.get(CustomPrompt, _id(prompt_id), with_for_update=True)
            if row is None or row.owner_sub != user_id:
                raise NotFound()
            for key, value in patch.model_dump(exclude_none=True).items():
                setattr(row, key, value)
            row.updated_at = _now()
        return to_record(row, CustomPromptRecord)

    async def delete_prompt(self, user_id, prompt_id):
        async with self.sessions.begin() as s:
            row = await s.get(CustomPrompt, _id(prompt_id), with_for_update=True)
            if row is None or row.owner_sub != user_id:
                raise NotFound()
            await s.delete(row)

    async def preferences(self, user_id, patch=None):
        async with self.sessions.begin() as s:
            # Serialize first preference creation as well as updates for a subject.
            from sqlalchemy import text

            await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:sub, 0))"), {"sub": user_id})
            row = (
                await s.scalars(select(Preferences).where(Preferences.owner_sub == user_id).with_for_update())
            ).one_or_none()
            if row is None:
                row = Preferences(owner_sub=user_id, theme="steel", show_thinking_default=True)
                s.add(row)
            if patch:
                for key, value in patch.model_dump(exclude_none=True).items():
                    setattr(row, key, value)
            await s.flush()
            return {
                "theme": row.theme,
                "mode": row.mode,
                "density": row.density,
                "show_thinking_default": row.show_thinking_default,
            }

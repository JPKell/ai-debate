"""Read-only SQLite to Postgres import, with explicit owners and verified content hashes."""

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from suite_common.ids import uuid7

from app.repositories.debates_repo import _row_to_compaction, _row_to_debate, _row_to_message
from app.repositories.prompts_repo import _row_to_prompt
from app.schemas import CompactionRecord, CustomPromptRecord, DebateRecord, MessageRecord

from .models import Compaction, CustomPrompt, Debate, Message, Preferences, RuntimeSettings
from .repository import row_values, to_record

THEMES = {
    "obsidian": ("steel", "dark"),
    "daylight": ("steel", "light"),
    "midnight-neon": ("galaxy", "dark"),
    "warm-paper": ("paper", "light"),
    "forest-terminal": ("moss", "dark"),
}


def digest(record):
    """Hash all content/settings/metadata, excluding remapped identities and counts."""
    values = record.model_dump(
        mode="json", exclude={"id", "user_id", "debate_id", "through_message_id", "message_count"}
    )
    for key in ("created_at", "updated_at"):
        if key in values:
            values[key] = datetime.fromisoformat(values[key]).isoformat()
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def move(source: Path, sessions, owner_map: dict[str, str], report_path: Path, *, issuer="https://auth.jpk.sh"):
    """Import a stopped snapshot atomically; reject missing owners, hash mismatches or existing data.

    Source is opened mode=ro. Credentials and user content never enter the report. The
    caller mounts snapshots read-only and keeps them privately for rollback. No model calls.
    """
    source = source.resolve(strict=True)
    if report_path.exists():
        raise ValueError("Report already exists; refusing overwrite")
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as old:
        old.row_factory = sqlite3.Row
        old.execute("PRAGMA query_only=ON")
        old.execute("BEGIN")
        tables = {r["name"] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {
            "users",
            "sessions",
            "app_settings",
            "custom_prompts",
            "debates",
            "messages",
            "compactions",
            "oidc_auth_states",
        }
        if not required <= tables:
            raise ValueError("Unsupported legacy schema")
        if tables - required - {"sqlite_sequence"}:
            raise ValueError("Unmapped legacy tables; review schema first")
        users = list(old.execute("SELECT * FROM users"))
        owners = {}
        for u in users:
            if u["id"] in owner_map:
                sub = owner_map[u["id"]]
            elif (
                u["auth_provider"] == "oidc"
                and u["oidc_sub"]
                and (u["oidc_issuer"] or "").rstrip("/") == issuer.rstrip("/")
            ):
                sub = u["oidc_sub"]
            else:
                raise ValueError("Explicit owner mapping required for local or foreign-issuer user")
            if not isinstance(sub, str) or not sub.strip():
                raise ValueError("Invalid owner mapping")
            owners[u["id"]] = sub
        if len(set(owners.values())) != len(owners):
            raise ValueError("Owner mapping would merge accounts")
        data = {t: list(old.execute(f'SELECT * FROM "{t}"')) for t in required}  # noqa: S608 - fixed table allowlist  # fixed validated names
    report = {
        "source": "SQLite snapshot",
        "owners": owners,
        "counts": {},
        "ids": {},
        "content": [],
        "intentional_expiry": {t: len(data[t]) for t in ("sessions", "oidc_auth_states")},
        "transformations": [],
    }
    descriptors = [
        ("debates", Debate, DebateRecord, _row_to_debate),
        ("messages", Message, MessageRecord, _row_to_message),
        ("compactions", Compaction, CompactionRecord, _row_to_compaction),
        ("custom_prompts", CustomPrompt, CustomPromptRecord, _row_to_prompt),
    ]
    for table, _, _, _ in descriptors:
        report["ids"][table] = {r["id"]: str(uuid7()) for r in data[table]}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".move-report-", dir=report_path.parent)
    temp = Path(temp_name)
    os.close(fd)
    try:
        async with sessions.begin() as s:
            # A transaction lock prevents two concurrent imports from both seeing an empty destination.
            from sqlalchemy import text

            await s.execute(text("SELECT pg_advisory_xact_lock(42002)"))
            for model in (Debate, Message, Compaction, CustomPrompt, Preferences, RuntimeSettings):
                if await s.scalar(select(func.count()).select_from(model)):
                    raise ValueError("Destination must be empty")
            for u in users:
                theme, mode = THEMES.get(u["theme"], ("hearth", "dark"))
                if u["theme"] not in THEMES:
                    raise ValueError("Unmapped legacy theme")
                profile = {
                    k: u[k]
                    for k in (
                        "username",
                        "email",
                        "role",
                        "is_active",
                        "auth_provider",
                        "oidc_issuer",
                        "oidc_sub",
                        "oidc_groups",
                        "oidc_last_synced_at",
                    )
                }
                s.add(
                    Preferences(
                        owner_sub=owners[u["id"]],
                        theme=theme,
                        mode=mode,
                        density="comfortable",
                        legacy_theme=u["theme"],
                        legacy_profile=profile,
                        show_thinking_default=bool(u["show_thinking_default"]),
                        created_at=datetime.fromisoformat(u["created_at"]),
                        updated_at=datetime.fromisoformat(u["created_at"]),
                    )
                )
            await s.flush()
            report["counts"]["users"] = {
                "old": len(users),
                "new": await s.scalar(select(func.count()).select_from(Preferences)),
            }
            debate_owners = {r["id"]: owners.get(r["user_id"]) for r in data["debates"]}
            for table, model, dto_type, parse in descriptors:
                for raw in data[table]:
                    original = parse(raw)
                    values = original.model_dump()
                    values["id"] = report["ids"][table][raw["id"]]
                    owner = (
                        owners.get(raw["user_id"])
                        if table in {"debates", "custom_prompts"}
                        else debate_owners.get(raw["debate_id"])
                    )
                    if not owner:
                        raise ValueError("Explicit owner mapping required for every content row")
                    if "user_id" in values:
                        values["user_id"] = owner
                    if "debate_id" in values:
                        values["debate_id"] = report["ids"]["debates"][raw["debate_id"]]
                    if "through_message_id" in values:
                        target = next((m for m in data["messages"] if m["id"] == raw["through_message_id"]), None)
                        if target is None or target["debate_id"] != raw["debate_id"]:
                            raise ValueError("Compaction references a message outside its debate")
                        values["through_message_id"] = report["ids"]["messages"][raw["through_message_id"]]
                    if table == "debates" and values["status"] == "running":
                        values["status"] = "paused"
                        report["transformations"].append(
                            {"table": table, "old_id": raw["id"], "field": "status", "old": "running", "new": "paused"}
                        )
                        original = original.model_copy(update={"status": "paused"})
                    record = dto_type.model_validate(values)
                    row = model(**row_values(record), owner_sub=owner, version=1)
                    s.add(row)
                    await s.flush()
                    await s.refresh(row)
                    actual = to_record(row, dto_type)
                    old_hash, new_hash = digest(original), digest(actual)
                    if old_hash != new_hash:
                        raise ValueError("Content hash mismatch; import rolled back")
                    if row.owner_sub != owner:
                        raise ValueError("Owner mismatch; import rolled back")
                    report["content"].append(
                        {
                            "table": table,
                            "old_id": raw["id"],
                            "new_id": str(row.id),
                            "old_sha256": old_hash,
                            "new_sha256": new_hash,
                        }
                    )
                count = await s.scalar(select(func.count()).select_from(model))
                report["counts"][table] = {"old": len(data[table]), "new": count}
                if count != len(data[table]):
                    raise ValueError("Row count mismatch; import rolled back")
            safe_keys = {
                "api_protocol",
                "api_host",
                "api_port",
                "suite_application",
                "default_priority",
                "default_sensitivity",
                "default_node",
                "log_off",
                "no_wake",
                "sso_enabled",
                "sso_issuer",
                "sso_client_id",
                "sso_redirect_uri",
                "sso_post_logout_redirect_uri",
                "sso_use_model_token",
                "sso_admin_groups",
                "sso_scopes",
                "open_registration",
                "updated_at",
            }
            for raw in data["app_settings"]:
                s.add(
                    RuntimeSettings(name="legacy_nonsecret_settings", value={k: raw[k] for k in raw if k in safe_keys})
                )
            await s.flush()
            report["counts"]["app_settings"] = {"old": len(data["app_settings"]), "new": len(data["app_settings"])}
            temp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        temp.replace(report_path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return report

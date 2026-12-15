"""`app backup <dir>`, `app restore <dir>`, `app migrate` (docs/backups.md, docs/data.md)."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess  # noqa: S404 - fixed argument lists only
import tarfile
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .settings import Settings

# The standards version this app meets; keep it the same as standards.lock.
STANDARDS = "migration-to-0.1.7"


def _pg_env(settings: Settings) -> dict[str, str]:
    """libpq settings from DATABASE_URL_FILE, passed by environment so the password never
    appears in a process list."""
    from urllib.parse import unquote, urlsplit

    u = urlsplit(settings.database_url.get_secret_value())  # type: ignore[union-attr]
    return {
        **os.environ,
        "PGHOST": u.hostname or "",
        "PGPORT": str(u.port or 5434),
        "PGUSER": unquote(u.username or ""),
        "PGPASSWORD": unquote(u.password or ""),
        "PGDATABASE": u.path.lstrip("/"),
        "PGSSLMODE": "verify-full" if settings.is_prod else "prefer",
        "PGSSLROOTCERT": str(settings.suite_ca_file or ""),
    }


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(out: Path) -> Path:
    settings = Settings(app_version=__version__)  # type: ignore[call-arg]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = out / stamp
    target.mkdir(parents=True, mode=0o700)
    subprocess.run(["pg_dump", "-Fc", "-f", str(target / "db.dump")], check=True, env=_pg_env(settings))  # noqa: S603,S607
    with tarfile.open(target / "data.tar", "w") as tar:
        tar.add(settings.data_dir, arcname="data")
    revision = subprocess.run(["alembic", "current"], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603,S607
    manifest = {
        "app": settings.app_name,
        "version": __version__,
        "standards": STANDARDS,
        "alembic": revision,
        "created_at": stamp,
        "files": {p.name: _sha(p) for p in target.iterdir()},
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return target


def restore(src: Path) -> None:
    settings = Settings(app_version=__version__)  # type: ignore[call-arg]
    manifest = json.loads((src / "manifest.json").read_text())
    if manifest.get("app") != settings.app_name or set(manifest.get("files", {})) != {"db.dump", "data.tar"}:
        raise ValueError("Invalid backup manifest; refusing to restore")
    for name, digest in manifest["files"].items():
        if _sha(src / name) != digest:
            raise ValueError(f"{name} does not match the manifest; refusing to restore")
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ai-debate-restore-") as directory:
        stage = Path(directory)
        with tarfile.open(src / "data.tar") as tar:
            tar.extractall(stage, filter="data")
        if not (stage / "data").is_dir() or any(p.name != "data" for p in stage.iterdir()):
            raise ValueError("Invalid data archive; refusing to restore")
        env = _pg_env(settings)
        args = [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--single-transaction",
            "-d",
            env["PGDATABASE"],
            str(src / "db.dump"),
        ]
        subprocess.run(args, check=True, env=env)  # noqa: S603,S607 - fixed list; file-backed credentials
        # Keep the mount point: removing /data itself fails for a Docker bind mount.
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        for child in settings.data_dir.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(stage / "data", settings.data_dir, dirs_exist_ok=True)


def openapi(out: Path) -> None:
    """Write the OpenAPI document (API-002). Builds the app with throwaway settings; connects to nothing."""
    import tempfile

    from sqlalchemy.ext.asyncio import create_async_engine

    from .main import build

    with tempfile.TemporaryDirectory() as tmp:
        secret = Path(tmp) / "s"
        secret.write_text("x" * 40)
        settings = Settings(
            app_name="ai-debate",
            app_version=__version__,
            public_url="https://aidebate.jpk.sh",  # type: ignore[call-arg]
            env="test",
            oidc_client_id="ai-debate",
            session_secret_file=secret,
        )
        app = build(settings, create_async_engine("postgresql+asyncpg://openapi@127.0.0.1/none"))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n")


def main() -> None:
    p = argparse.ArgumentParser(prog="app")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("out", type=Path, nargs="?", default=Path("/backup"))  # noqa: E702
    r = sub.add_parser("restore")
    r.add_argument("src", type=Path)  # noqa: E702
    sub.add_parser("migrate")
    m = sub.add_parser("move-v1")
    m.add_argument("source", type=Path)
    m.add_argument("owners", type=Path)
    m.add_argument("report", type=Path)
    o = sub.add_parser("openapi")
    o.add_argument("out", type=Path, nargs="?", default=Path("docs/api/openapi.json"))  # noqa: E702
    a = p.parse_args()
    if a.cmd == "backup":
        print(backup(a.out))
    elif a.cmd == "restore":
        restore(a.src)
    elif a.cmd == "openapi":
        openapi(a.out)
    elif a.cmd == "move-v1":
        import asyncio

        from suite_common.db import create_engine, session_factory

        from .move import move

        async def migrate_data():
            settings = Settings(app_version=__version__)
            engine = create_engine(settings, hide_parameters=True)
            try:
                await move(
                    a.source,
                    session_factory(engine),
                    json.loads(a.owners.read_text()),
                    a.report,
                    issuer=str(settings.oidc_issuer),
                )
            finally:
                await engine.dispose()

        asyncio.run(migrate_data())
    else:
        subprocess.run(["alembic", "upgrade", "head"], check=True)  # noqa: S603,S607

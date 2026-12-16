"""Build the suite backend; legacy production stays on app.main until approved cutover."""

import contextlib
import os
from pathlib import Path

from fastapi import FastAPI, Request
from suite_auth import SuiteAuth
from suite_common import create_app, mount_spa
from suite_common.db import create_engine, database_check, session_factory
from suite_common.errors import error_response
from suite_common.events import JetStreamPublisher, events_check, relay_forever
from suite_common.health import models_check
from suite_common.http import suite_client

from app.errors import AppError

from . import __version__
from .api import router
from .compaction import CompactionService
from .debates import router as debates
from .llm import ModelClient
from .manager import DebateManager
from .repository import DebatesRepository, PromptsRepository
from .settings import Settings


def build(settings: Settings | None = None, engine=None, llm_client=None) -> FastAPI:
    """Wire dependencies with short DB transactions and no schema changes at startup."""
    settings = settings or Settings(app_version=__version__)
    engine = engine or create_engine(settings, hide_parameters=True)
    sessions = session_factory(engine)
    repo = DebatesRepository(sessions)
    llm = llm_client or ModelClient(settings)
    manager = DebateManager(repo, llm, CompactionService(repo, llm))
    checks = [database_check(engine)]
    background = []
    if settings.suite_api_url:
        checks.append(models_check(lambda: suite_client(settings), str(settings.suite_api_url)))
    if settings.suite_events_url:
        publisher = JetStreamPublisher(
            settings.suite_events_url,
            str(settings.suite_events_creds_file or "") or None,
            str(settings.suite_ca_file) if settings.suite_ca_file else None,
        )
        background.append(lambda: relay_forever(sessions, publisher))
        checks.append(events_check(sessions))

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await repo.recover()
        try:
            yield
        finally:
            await manager.shutdown()
            await app.state.suite_auth.issuer.http.aclose()
            await llm.aclose()
            await engine.dispose()

    app = create_app(settings, checks=checks, lifespan=lifespan, background=background, style_nonce=True)
    app.state.sessions = sessions
    app.state.rate_buckets = {}
    app.state.debates_repo = repo
    app.state.prompts_repo = PromptsRepository(sessions)
    app.state.llm_client = llm
    app.state.debate_manager = manager
    auth = SuiteAuth(settings, sessions)
    auth.issuer.redirect_uri = str(settings.public_url).rstrip("/") + "/api/auth/sso/callback"
    auth.install(app)
    from .callback import LegacyCallback

    app.add_middleware(LegacyCallback)

    @app.exception_handler(AppError)
    async def domain_error(request: Request, exc: AppError):
        code = "not_found" if exc.status_code == 404 else exc.code
        return error_response(code, exc.message, exc.status_code, exc.details)

    app.include_router(router)
    app.include_router(debates)
    web = Path(os.environ.get("AI_DEBATE_WEB_DIR", Path(__file__).resolve().parents[2] / "web" / "dist"))
    if web.is_dir():
        mount_spa(app, web)
    return app


def __getattr__(name):
    if name == "app":
        return build()
    raise AttributeError(name)

"""
Purpose: FastAPI router and dependencies for local auth, openWeightGym OpenID Connect SSO (login, callback, end-session logout), session cookies, and user preferences.
Role: router
Patterns: thin-router, structured-errors
Depends on: fastapi, urllib.parse, app.errors, app.repositories.users_repo, app.schemas, app.security, app.services.oidc
Exposes: SESSION_COOKIE_NAME, CurrentSession, CurrentUser, AdminUser, get_optional_session, get_optional_user, require_session, require_user, require_admin, make_model_token_provider, router
Tests: tests/test_auth_and_roles.py, tests/test_oidc_sso.py
Invariants: Session cookies are HttpOnly and SameSite=Lax (Secure on HTTPS); local password auth is disabled when SSO is configured; OIDC state is bound to both a signed cookie and single-use SQLite row; password hashes and tokens are never exposed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse

from app.errors import ForbiddenError, UnauthorizedError
from app.repositories.users_repo import SessionRecord
from app.schemas import AuthCredentials, UserPreferencesUpdate, UserRecord
from app.security import sign_session_cookie, verify_session_cookie
from app.services.oidc import OIDCError

SESSION_COOKIE_NAME = "ai_debate_session"
OIDC_STATE_COOKIE_NAME = "ai_debate_oidc_state"
SESSION_MAX_AGE = 60 * 60 * 24 * 14
OIDC_STATE_MAX_AGE = 60 * 10

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _is_secure_request(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded_proto:
        return forwarded_proto == "https"
    return request.url.scheme == "https"


def _resolve_origin(request: Request) -> str:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    scheme = forwarded_proto or request.url.scheme
    host = forwarded_host or request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}".rstrip("/")


def _safe_next_url(raw: str | None) -> str:
    if not raw:
        return "/"
    val = raw.strip()
    if not val.startswith("/") or val.startswith("//") or "\\" in val:
        return "/"
    return val


def _login_error_redirect(code: str, description: str = "") -> RedirectResponse:
    params: dict[str, str] = {"sso_error": code}
    if description:
        params["sso_error_description"] = description[:300]
    resp = RedirectResponse(url=f"/login?{urlencode(params)}", status_code=302)
    resp.delete_cookie(key=OIDC_STATE_COOKIE_NAME, path="/")
    return resp


def _set_session_cookie(
    response: Response,
    token: str,
    master_secret: str,
    *,
    secure: bool = False,
) -> None:
    signed = sign_session_cookie(token, master_secret)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=signed,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def _set_oidc_state_cookie(
    response: Response,
    state: str,
    master_secret: str,
    *,
    secure: bool = False,
) -> None:
    signed = sign_session_cookie(state, master_secret)
    response.set_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        value=signed,
        max_age=OIDC_STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


async def get_optional_session(request: Request) -> SessionRecord | None:
    """Resolve the signed session cookie to a fresh SessionRecord, refreshing OIDC tokens when due."""
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_cookie:
        return None
    token = verify_session_cookie(raw_cookie, request.app.state.master_secret)
    if not token:
        return None
    sess = request.app.state.users_repo.get_session_by_token(token)
    if sess is None:
        return None
    if sess.auth_provider == "oidc":
        return await request.app.state.oidc_service.ensure_fresh_session(sess)
    return sess


async def get_optional_user(request: Request) -> UserRecord | None:
    """Resolve the signed session cookie to an active UserRecord, or None if unauthenticated."""
    sess = await get_optional_session(request)
    return sess.user if sess is not None else None


async def require_session(request: Request) -> SessionRecord:
    """FastAPI dependency enforcing an authenticated, active session."""
    sess = await get_optional_session(request)
    if sess is None:
        raise UnauthorizedError("Please sign in to continue.")
    return sess


CurrentSession = Annotated[SessionRecord, Depends(require_session)]


async def require_user(session: CurrentSession) -> UserRecord:
    """FastAPI dependency enforcing an authenticated, active user session."""
    return session.user


CurrentUser = Annotated[UserRecord, Depends(require_user)]


def require_admin(user: CurrentUser) -> UserRecord:
    """FastAPI dependency enforcing the `admin` role."""
    if user.role != "admin":
        raise ForbiddenError("Administrator privileges are required.")
    return user


AdminUser = Annotated[UserRecord, Depends(require_admin)]


def make_model_token_provider(
    request: Request,
    session: SessionRecord,
) -> Callable[[], Awaitable[str | None]]:
    """Build an async token provider that refreshes the user's OIDC access token before each model call."""
    token_hash = session.token_hash
    auth_provider = session.auth_provider
    users_repo = request.app.state.users_repo
    oidc_service = request.app.state.oidc_service

    async def _provide() -> str | None:
        if auth_provider != "oidc":
            return None
        current = users_repo.get_session_by_hash(token_hash)
        if current is None:
            raise UnauthorizedError("Your SSO session has ended. Please sign in again.")
        fresh = await oidc_service.ensure_fresh_session(current)
        if fresh is None:
            raise UnauthorizedError("Your SSO session has expired. Please sign in again.")
        return oidc_service.get_model_api_token(fresh)

    return _provide


@router.get("/status")
async def auth_status(request: Request) -> dict[str, Any]:
    """Return bootstrap state, SSO configuration mode, and currently signed-in user if any."""
    users_repo = request.app.state.users_repo
    rt = request.app.state.settings_repo.get_runtime_settings()
    user = await get_optional_user(request)
    return {
        "has_users": users_repo.count_users() > 0,
        "open_registration": rt.open_registration,
        "sso_enabled": rt.sso_configured,
        "local_auth_enabled": not rt.sso_configured,
        "sso_login_url": "/api/auth/sso/login" if rt.sso_configured else None,
        "user": user.model_dump() if user else None,
    }


@router.post("/register", response_model=UserRecord, status_code=201)
async def register(
    request: Request,
    response: Response,
    payload: AuthCredentials,
) -> UserRecord:
    """Register a new local account (disabled when openWeightGym SSO is configured)."""
    rt = request.app.state.settings_repo.get_runtime_settings()
    if rt.sso_configured:
        raise ForbiddenError("Local registration is disabled when Single Sign-On is enabled.")

    users_repo = request.app.state.users_repo
    has_users = users_repo.count_users() > 0
    if has_users and not rt.open_registration:
        raise ForbiddenError("Self-registration is disabled by the administrator.")

    user = users_repo.create_user(username=payload.username, password=payload.password)
    token = users_repo.create_session(user.id)
    _set_session_cookie(
        response,
        token,
        request.app.state.master_secret,
        secure=_is_secure_request(request),
    )
    return user


@router.post("/login", response_model=UserRecord)
async def login(
    request: Request,
    response: Response,
    payload: AuthCredentials,
) -> UserRecord:
    """Authenticate an existing local user (disabled when openWeightGym SSO is configured)."""
    rt = request.app.state.settings_repo.get_runtime_settings()
    if rt.sso_configured:
        raise ForbiddenError("Password sign-in is disabled when Single Sign-On is enabled.")

    users_repo = request.app.state.users_repo
    user = users_repo.authenticate(username=payload.username, password=payload.password)
    if user is None:
        raise UnauthorizedError("Invalid username or password.")
    token = users_repo.create_session(user.id)
    _set_session_cookie(
        response,
        token,
        request.app.state.master_secret,
        secure=_is_secure_request(request),
    )
    return user


@router.get("/sso/login")
async def sso_login(
    request: Request,
    next_url: str = Query(default="/", alias="next"),
    prompt: str | None = Query(default=None),
    login_hint: str | None = Query(default=None),
) -> RedirectResponse:
    """Initiate an openWeightGym OpenID Connect Authorization Code + PKCE (S256) flow."""
    rt = request.app.state.settings_repo.get_runtime_settings()
    if not rt.sso_configured:
        return _login_error_redirect("sso_not_configured", "Single sign-on is not configured.")

    redirect_uri = (
        rt.sso_redirect_uri.strip()
        if rt.sso_redirect_uri.strip()
        else f"{_resolve_origin(request)}/api/auth/sso/callback"
    )
    safe_next = _safe_next_url(next_url)

    try:
        auth_url, state = await request.app.state.oidc_service.build_authorization_url(
            redirect_uri=redirect_uri,
            next_url=safe_next,
            prompt=prompt,
            login_hint=login_hint,
        )
    except OIDCError as exc:
        return _login_error_redirect(exc.code, exc.message)

    resp = RedirectResponse(url=auth_url, status_code=302)
    _set_oidc_state_cookie(
        resp,
        state,
        request.app.state.master_secret,
        secure=_is_secure_request(request),
    )
    return resp


@router.get("/sso/callback", name="sso_callback")
async def sso_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    iss: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> RedirectResponse:
    """Handle openWeightGym OIDC redirect callback, validate PKCE + ID token, and issue a session cookie."""
    rt = request.app.state.settings_repo.get_runtime_settings()
    if not rt.sso_configured:
        return _login_error_redirect("sso_not_configured", "Single sign-on is not configured.")

    norm_issuer = rt.sso_issuer.strip().rstrip("/")
    if iss is not None and iss.strip().rstrip("/") != norm_issuer:
        return _login_error_redirect(
            "invalid_issuer",
            "Sign-in callback issuer did not match the configured SSO provider.",
        )

    if error:
        if state:
            request.app.state.users_repo.consume_oidc_auth_state(state)
        if error in {"login_required", "consent_required"}:
            resp = RedirectResponse(url="/login", status_code=302)
            resp.delete_cookie(key=OIDC_STATE_COOKIE_NAME, path="/")
            return resp
        return _login_error_redirect(error, error_description or "Sign-in was declined or failed.")

    if not code or not state:
        return _login_error_redirect("invalid_request", "Missing authorization code or state.")

    raw_state_cookie = request.cookies.get(OIDC_STATE_COOKIE_NAME)
    cookie_state = (
        verify_session_cookie(raw_state_cookie, request.app.state.master_secret)
        if raw_state_cookie
        else None
    )
    if not cookie_state or cookie_state != state:
        request.app.state.users_repo.consume_oidc_auth_state(state)
        return _login_error_redirect(
            "invalid_state",
            "Sign-in state verification failed. Please try signing in again.",
        )

    try:
        _user, session_token, next_url = await request.app.state.oidc_service.complete_callback(
            code=code,
            state=state,
            iss=iss,
        )
    except OIDCError as exc:
        return _login_error_redirect(exc.code, exc.message)

    resp = RedirectResponse(url=_safe_next_url(next_url), status_code=302)
    resp.delete_cookie(key=OIDC_STATE_COOKIE_NAME, path="/")
    _set_session_cookie(
        resp,
        session_token,
        request.app.state.master_secret,
        secure=_is_secure_request(request),
    )
    return resp


async def _perform_logout(request: Request, response: Response) -> str:
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    oidc_id_token: str | None = None
    was_oidc = False

    if raw_cookie:
        token = verify_session_cookie(raw_cookie, request.app.state.master_secret)
        if token:
            sess = request.app.state.users_repo.get_session_by_token(token)
            if sess is not None and sess.auth_provider == "oidc":
                was_oidc = True
                oidc_id_token = sess.oidc_id_token or None
            request.app.state.users_repo.delete_session(token)

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=OIDC_STATE_COOKIE_NAME, path="/")

    rt = request.app.state.settings_repo.get_runtime_settings()
    if was_oidc and rt.sso_configured:
        post_logout = (
            rt.sso_post_logout_redirect_uri.strip()
            if rt.sso_post_logout_redirect_uri.strip()
            else f"{_resolve_origin(request)}/login?logged_out=1"
        )
        end_url = await request.app.state.oidc_service.build_end_session_url(
            id_token_hint=oidc_id_token,
            post_logout_redirect_uri=post_logout,
        )
        if end_url:
            return end_url
        return "/login?logged_out=1"

    return "/login"


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict[str, Any]:
    """Revoke current session, clear cookie, and return next redirect URL (end-session for SSO)."""
    redirect_url = await _perform_logout(request, response)
    return {"ok": True, "redirect_url": redirect_url}


@router.get("/sso/logout")
async def sso_logout(request: Request) -> RedirectResponse:
    """Clear local session and redirect browser to openWeightGym end-session endpoint."""
    temp = Response()
    redirect_url = await _perform_logout(request, temp)
    resp = RedirectResponse(url=redirect_url, status_code=302)
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(key=OIDC_STATE_COOKIE_NAME, path="/")
    return resp


@router.get("/me", response_model=UserRecord)
async def get_me(user: CurrentUser) -> UserRecord:
    """Return the currently authenticated user's profile."""
    return user


@router.patch("/preferences", response_model=UserRecord)
async def update_preferences(
    request: Request,
    patch: UserPreferencesUpdate,
    user: CurrentUser,
) -> UserRecord:
    """Persist per-user theme and thinking display preferences."""
    return request.app.state.users_repo.update_preferences(user.id, patch)

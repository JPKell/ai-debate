"""
Purpose: OpenID Connect client service for openWeightGym SSO (discovery, PKCE S256, RS256 JWKS verification, rotating refresh tokens, userinfo, and end-session).
Role: service
Patterns: service-layer, structured-errors
Depends on: asyncio, base64, hashlib, json, logging, secrets, time, urllib.parse, cryptography, httpx, app.errors, app.repositories.settings_repo, app.repositories.users_repo, app.schemas
Exposes: OIDCError, OIDCDiscoveryDoc, OIDCService, generate_pkce_verifier, compute_pkce_challenge
Tests: tests/test_oidc_sso.py
Invariants: Always requires PKCE S256 and RS256 ID-token signature verification against JWKS; serializes refresh-token rotation per session with an asyncio.Lock so a refresh token is never double-spent; treats invalid_grant on refresh as signed out; never logs tokens or client secrets.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.errors import AppError
from app.repositories.settings_repo import RuntimeSettings, SettingsRepository
from app.repositories.users_repo import SessionRecord, UsersRepository
from app.schemas import UserRecord

logger = logging.getLogger(__name__)

DISCOVERY_CACHE_TTL_SECONDS = 300.0
JWKS_CACHE_TTL_SECONDS = 300.0
ACCESS_TOKEN_REFRESH_LEEWAY_SECONDS = 30
JWT_CLOCK_SKEW_SECONDS = 60
ALLOWED_PROMPTS = {"none", "login", "consent"}


class OIDCError(AppError):
    """Structured error raised during OpenID Connect discovery, token exchange, or verification."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=status_code, details=details)


@dataclass(frozen=True)
class OIDCDiscoveryDoc:
    """Normalized subset of `/.well-known/openid-configuration`."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    userinfo_endpoint: str
    jwks_uri: str
    revocation_endpoint: str
    end_session_endpoint: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def generate_pkce_verifier() -> str:
    """Generate a 64-character RFC 7636 PKCE verifier (within the 43-128 char requirement)."""
    return secrets.token_urlsafe(48)


def compute_pkce_challenge(verifier: str) -> str:
    """Compute the S256 PKCE code challenge (base64url SHA-256 without padding)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url_encode(digest)


def _extract_oauth_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = str(body.get("error") or "").strip()
            desc = str(body.get("error_description") or body.get("message") or "").strip()
            if err:
                return err, desc
    except (ValueError, TypeError):
        pass
    if resp.status_code == 503:
        return "temporarily_unavailable", "Single sign-on is temporarily unavailable."
    return "oidc_error", f"OIDC provider returned HTTP {resp.status_code}."


class OIDCService:
    """Stateful async service managing openWeightGym OpenID Connect authentication and token refresh.

    Parameters:
        settings_repo: SettingsRepository providing live decrypted SSO settings.
        users_repo: UsersRepository managing OIDC users, encrypted sessions, and PKCE states.
        transport: Optional httpx.AsyncBaseTransport for deterministic testing.
    Returns:
        OIDCService instance.
    Side effects:
        Performs HTTP requests against the configured openWeightGym OIDC issuer and updates SQLite.
    """

    def __init__(
        self,
        *,
        settings_repo: SettingsRepository,
        users_repo: UsersRepository,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings_repo = settings_repo
        self._users_repo = users_repo
        self._transport = transport
        self._client = self._make_client()

        self._discovery_cache: dict[str, tuple[float, OIDCDiscoveryDoc]] = {}
        self._jwks_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._refresh_locks: dict[str, asyncio.Lock] = {}

    def _make_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=10.0),
        )

    def set_transport(self, transport: httpx.AsyncBaseTransport | None) -> None:
        """Replace underlying HTTP transport (intended for unit/integration tests)."""
        self._transport = transport
        self._client = self._make_client()
        self.clear_cache()

    def clear_cache(self) -> None:
        """Invalidate cached OIDC discovery documents and JWKS keys."""
        self._discovery_cache.clear()
        self._jwks_cache.clear()

    async def aclose(self) -> None:
        """Close the underlying HTTP client connection pool."""
        await self._client.aclose()

    def _get_refresh_lock(self, token_hash: str) -> asyncio.Lock:
        lock = self._refresh_locks.get(token_hash)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_locks[token_hash] = lock
        return lock

    def _require_sso_settings(self) -> RuntimeSettings:
        rt = self._settings_repo.get_runtime_settings()
        if not rt.sso_configured:
            raise OIDCError(
                "sso_not_configured",
                "Single sign-on is not configured on this server.",
                status_code=400,
            )
        return rt

    async def get_discovery(
        self,
        issuer: str,
        *,
        force_refresh: bool = False,
    ) -> OIDCDiscoveryDoc:
        """Fetch and cache `{issuer}/.well-known/openid-configuration`."""
        norm_issuer = issuer.strip().rstrip("/")
        if not norm_issuer:
            raise OIDCError("sso_not_configured", "OIDC issuer address is empty.", status_code=400)

        now = time.monotonic()
        cached = self._discovery_cache.get(norm_issuer)
        if cached and not force_refresh and cached[0] > now:
            return cached[1]

        url = f"{norm_issuer}/.well-known/openid-configuration"
        try:
            resp = await self._client.get(url, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OIDCError(
                "temporarily_unavailable",
                f"Could not reach single sign-on provider at {norm_issuer}: {exc}",
                status_code=503,
            ) from exc

        if resp.status_code == 503:
            err, desc = _extract_oauth_error(resp)
            raise OIDCError(
                err or "temporarily_unavailable",
                desc or "Single sign-on is currently unavailable; please try again later.",
                status_code=503,
            )
        if resp.status_code >= 400:
            err, desc = _extract_oauth_error(resp)
            raise OIDCError(
                err,
                desc or f"OIDC discovery failed with HTTP {resp.status_code}.",
                status_code=502,
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise OIDCError(
                "invalid_discovery",
                "OIDC discovery endpoint returned invalid JSON.",
                status_code=502,
            ) from exc

        discovered_issuer = str(data.get("issuer") or norm_issuer).strip().rstrip("/")
        if discovered_issuer != norm_issuer:
            raise OIDCError(
                "invalid_issuer",
                "OIDC discovery issuer does not match the configured issuer address.",
                status_code=502,
            )

        doc = OIDCDiscoveryDoc(
            issuer=discovered_issuer,
            authorization_endpoint=str(
                data.get("authorization_endpoint") or f"{norm_issuer}/oauth/authorize"
            ),
            token_endpoint=str(data.get("token_endpoint") or f"{norm_issuer}/oauth/token"),
            userinfo_endpoint=str(data.get("userinfo_endpoint") or f"{norm_issuer}/oauth/userinfo"),
            jwks_uri=str(data.get("jwks_uri") or f"{norm_issuer}/oauth/jwks"),
            revocation_endpoint=str(
                data.get("revocation_endpoint") or f"{norm_issuer}/oauth/revoke"
            ),
            end_session_endpoint=str(
                data.get("end_session_endpoint") or f"{norm_issuer}/oauth/end-session"
            ),
        )
        self._discovery_cache[norm_issuer] = (now + DISCOVERY_CACHE_TTL_SECONDS, doc)
        return doc

    async def _get_jwks(
        self,
        jwks_uri: str,
        *,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = self._jwks_cache.get(jwks_uri)
        if cached and not force_refresh and cached[0] > now:
            return cached[1]

        try:
            resp = await self._client.get(jwks_uri, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OIDCError(
                "temporarily_unavailable",
                f"Could not fetch OIDC signing keys: {exc}",
                status_code=503,
            ) from exc

        if resp.status_code == 503:
            raise OIDCError(
                "temporarily_unavailable",
                "Single sign-on is temporarily unavailable; please try again later.",
                status_code=503,
            )
        if resp.status_code >= 400:
            raise OIDCError(
                "jwks_error",
                f"OIDC JWKS endpoint returned HTTP {resp.status_code}.",
                status_code=502,
            )

        try:
            payload = resp.json()
            keys = payload.get("keys")
            if not isinstance(keys, list):
                raise ValueError("Missing keys list")
        except (ValueError, AttributeError) as exc:
            raise OIDCError(
                "jwks_error",
                "OIDC JWKS response was malformed.",
                status_code=502,
            ) from exc

        parsed_keys = [k for k in keys if isinstance(k, dict)]
        self._jwks_cache[jwks_uri] = (now + JWKS_CACHE_TTL_SECONDS, parsed_keys)
        return parsed_keys

    def _select_rsa_key(
        self,
        keys: list[dict[str, Any]],
        kid: str | None,
    ) -> rsa.RSAPublicKey | None:
        candidates: list[dict[str, Any]] = []
        for k in keys:
            if k.get("kty") != "RSA":
                continue
            use = k.get("use")
            if use and use != "sig":
                continue
            if not kid or k.get("kid") == kid:
                candidates.append(k)

        for k in candidates:
            n_b64 = k.get("n")
            e_b64 = k.get("e")
            if not isinstance(n_b64, str) or not isinstance(e_b64, str):
                continue
            try:
                n_int = int.from_bytes(_b64url_decode(n_b64), "big")
                e_int = int.from_bytes(_b64url_decode(e_b64), "big")
                return rsa.RSAPublicNumbers(e_int, n_int).public_key()
            except Exception:
                continue
        return None

    async def verify_id_token(
        self,
        id_token: str,
        *,
        settings: RuntimeSettings,
        discovery: OIDCDiscoveryDoc,
        expected_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Verify an RS256 ID token against JWKS and validate iss, aud, azp, exp, iat, and nonce."""
        parts = id_token.split(".")
        if len(parts) != 3:
            raise OIDCError("invalid_id_token", "ID token is malformed.", status_code=401)
        header_b64, payload_b64, sig_b64 = parts

        try:
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
            claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
            signature = _b64url_decode(sig_b64)
        except Exception as exc:
            raise OIDCError("invalid_id_token", "Could not decode ID token.", status_code=401) from exc

        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise OIDCError("invalid_id_token", "ID token structure is invalid.", status_code=401)

        if header.get("alg") != "RS256":
            raise OIDCError(
                "invalid_id_token",
                "Unsupported ID token signing algorithm.",
                status_code=401,
            )

        kid = header.get("kid")
        kid_str = str(kid) if isinstance(kid, str) and kid else None
        keys = await self._get_jwks(discovery.jwks_uri, force_refresh=False)
        public_key = self._select_rsa_key(keys, kid_str)
        if public_key is None:
            keys = await self._get_jwks(discovery.jwks_uri, force_refresh=True)
            public_key = self._select_rsa_key(keys, kid_str)
        if public_key is None:
            raise OIDCError(
                "invalid_id_token",
                "No matching signing key found in OIDC JWKS.",
                status_code=401,
            )

        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        try:
            public_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature as exc:
            raise OIDCError(
                "invalid_id_token",
                "ID token signature verification failed.",
                status_code=401,
            ) from exc

        token_iss = str(claims.get("iss") or "").strip().rstrip("/")
        if token_iss != discovery.issuer:
            raise OIDCError("invalid_id_token", "ID token issuer mismatch.", status_code=401)

        aud = claims.get("aud")
        client_id = settings.sso_client_id.strip()
        if isinstance(aud, str):
            aud_ok = aud == client_id
        elif isinstance(aud, list):
            aud_ok = client_id in aud
        else:
            aud_ok = False
        if not aud_ok:
            raise OIDCError("invalid_id_token", "ID token audience mismatch.", status_code=401)

        azp = claims.get("azp")
        if azp is not None and str(azp) != client_id:
            raise OIDCError(
                "invalid_id_token",
                "ID token authorized party (azp) mismatch.",
                status_code=401,
            )

        now_ts = time.time()
        exp = claims.get("exp")
        if not isinstance(exp, int | float) or exp < now_ts - JWT_CLOCK_SKEW_SECONDS:
            raise OIDCError("invalid_id_token", "ID token has expired.", status_code=401)

        iat = claims.get("iat")
        if isinstance(iat, int | float) and iat > now_ts + 300:
            raise OIDCError("invalid_id_token", "ID token issued-at time is invalid.", status_code=401)

        if expected_nonce is not None and claims.get("nonce") != expected_nonce:
            raise OIDCError("invalid_id_token", "ID token nonce mismatch.", status_code=401)

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise OIDCError("invalid_id_token", "ID token is missing required sub claim.", status_code=401)

        return claims

    def _build_client_auth(
        self,
        settings: RuntimeSettings,
        form: dict[str, str],
    ) -> dict[str, str]:
        """Attach client_secret_basic header for confidential clients or client_id form param for public clients."""
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        client_id = settings.sso_client_id.strip()
        client_secret = settings.sso_client_secret.strip()
        if client_secret:
            # RFC 6749 section 2.3.1 client_secret_basic encoding
            encoded_id = quote(client_id, safe="")
            encoded_secret = quote(client_secret, safe="")
            basic = base64.b64encode(f"{encoded_id}:{encoded_secret}".encode()).decode("ascii")
            headers["Authorization"] = f"Basic {basic}"
        else:
            form["client_id"] = client_id
        return headers

    async def build_authorization_url(
        self,
        *,
        redirect_uri: str,
        next_url: str = "/",
        prompt: str | None = None,
        login_hint: str | None = None,
    ) -> tuple[str, str]:
        """Start an Authorization Code + PKCE S256 login flow and return `(authorize_url, state)`."""
        settings = self._require_sso_settings()
        discovery = await self.get_discovery(settings.sso_issuer)

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = generate_pkce_verifier()
        code_challenge = compute_pkce_challenge(code_verifier)

        clean_prompt = prompt.strip() if isinstance(prompt, str) and prompt.strip() else None
        if clean_prompt is not None and clean_prompt not in ALLOWED_PROMPTS:
            clean_prompt = None

        self._users_repo.save_oidc_auth_state(
            state=state,
            nonce=nonce,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            next_url=next_url,
            prompt=clean_prompt,
        )

        params: dict[str, str] = {
            "client_id": settings.sso_client_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(settings.effective_sso_scopes),
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "nonce": nonce,
        }
        if clean_prompt:
            params["prompt"] = clean_prompt
        if isinstance(login_hint, str) and login_hint.strip():
            params["login_hint"] = login_hint.strip()[:512]

        sep = "&" if "?" in discovery.authorization_endpoint else "?"
        return f"{discovery.authorization_endpoint}{sep}{urlencode(params)}", state

    async def _fetch_userinfo(
        self,
        userinfo_endpoint: str,
        access_token: str,
    ) -> dict[str, Any] | None:
        try:
            resp = await self._client.get(
                userinfo_endpoint,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError:
            return None
        if resp.status_code == 401:
            raise OIDCError("invalid_token", "Access token is expired or revoked.", status_code=401)
        if resp.status_code >= 400:
            return None
        try:
            data = resp.json()
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def _extract_profile_claims(
        self,
        id_claims: dict[str, Any],
        userinfo: dict[str, Any] | None = None,
    ) -> tuple[str, str, str | None, list[str]]:
        merged = dict(id_claims)
        if userinfo:
            for k, v in userinfo.items():
                if k == "sub":
                    continue
                if v is not None:
                    merged[k] = v

        sub = str(id_claims["sub"]).strip()
        username = str(
            merged.get("preferred_username")
            or merged.get("name")
            or merged.get("email")
            or f"user_{sub[:8]}"
        ).strip()
        email_raw = merged.get("email")
        email = str(email_raw).strip() if isinstance(email_raw, str) and email_raw.strip() else None

        raw_groups = merged.get("groups")
        if isinstance(raw_groups, list):
            groups = [str(g).strip() for g in raw_groups if str(g).strip()]
        elif isinstance(raw_groups, str) and raw_groups.strip():
            groups = [raw_groups.strip()]
        else:
            groups = []
        return sub, username, email, groups

    async def complete_callback(
        self,
        *,
        code: str,
        state: str,
        iss: str | None = None,
    ) -> tuple[UserRecord, str, str]:
        """Exchange authorization code with PKCE verifier, validate ID token, upsert user, and open a session.

        Parameters:
            code: Single-use authorization code returned by openWeightGym.
            state: Opaque state value matched against single-use pending flow state.
            iss: Issuer query parameter returned by openWeightGym (verified when present).
        Returns:
            Tuple of `(UserRecord, raw_session_token, next_url)`.
        Side effects:
            Exchanges code at token endpoint, verifies JWKS, upserts user, and persists encrypted session tokens.
        """
        settings = self._require_sso_settings()
        norm_issuer = settings.sso_issuer.strip().rstrip("/")
        if iss is not None and iss.strip().rstrip("/") != norm_issuer:
            raise OIDCError(
                "invalid_issuer",
                "Sign-in callback issuer did not match the configured SSO provider.",
                status_code=400,
            )

        pending = self._users_repo.consume_oidc_auth_state(state)
        if pending is None:
            raise OIDCError(
                "invalid_state",
                "Sign-in session expired or state mismatch. Please try signing in again.",
                status_code=400,
            )

        discovery = await self.get_discovery(norm_issuer)
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "code_verifier": pending.code_verifier,
        }
        headers = self._build_client_auth(settings, form)
        try:
            resp = await self._client.post(discovery.token_endpoint, data=form, headers=headers)
        except httpx.HTTPError as exc:
            raise OIDCError(
                "temporarily_unavailable",
                f"Could not contact OIDC token endpoint: {exc}",
                status_code=503,
            ) from exc

        if resp.status_code >= 400:
            err, desc = _extract_oauth_error(resp)
            raise OIDCError(
                err,
                desc or "Failed to exchange authorization code for tokens.",
                status_code=503 if resp.status_code == 503 else 401,
            )

        try:
            tok_data = resp.json()
        except ValueError as exc:
            raise OIDCError("invalid_token_response", "Token endpoint returned invalid JSON.", status_code=502) from exc

        access_token = str(tok_data.get("access_token") or "")
        id_token = str(tok_data.get("id_token") or "")
        refresh_token = str(tok_data.get("refresh_token") or "") or None
        granted_scope = str(tok_data.get("scope") or " ".join(settings.effective_sso_scopes))
        expires_in = tok_data.get("expires_in")
        if not access_token or not id_token:
            raise OIDCError(
                "invalid_token_response",
                "Token response was missing access_token or id_token.",
                status_code=502,
            )

        id_claims = await self.verify_id_token(
            id_token,
            settings=settings,
            discovery=discovery,
            expected_nonce=pending.nonce,
        )

        userinfo: dict[str, Any] | None = None
        if not id_claims.get("preferred_username") or "groups" not in id_claims:
            try:
                userinfo = await self._fetch_userinfo(discovery.userinfo_endpoint, access_token)
                if userinfo and userinfo.get("sub") and str(userinfo["sub"]) != str(id_claims["sub"]):
                    raise OIDCError(
                        "invalid_id_token",
                        "Userinfo subject did not match ID token subject.",
                        status_code=401,
                    )
            except OIDCError as exc:
                if exc.code == "invalid_id_token":
                    raise
                userinfo = None

        sub, username, email, groups = self._extract_profile_claims(id_claims, userinfo)
        user = self._users_repo.upsert_oidc_user(
            issuer=discovery.issuer,
            sub=sub,
            username=username,
            email=email,
            groups=groups,
            admin_groups=settings.admin_group_set,
        )
        if not user.is_active:
            raise OIDCError(
                "account_disabled",
                "Your account has been disabled by an administrator.",
                status_code=403,
            )

        ttl_sec = int(expires_in) if isinstance(expires_in, int | float) and expires_in > 0 else 300
        access_expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_sec)).isoformat()
        sid = str(id_claims["sid"]) if id_claims.get("sid") else None

        session_token = self._users_repo.create_oidc_session(
            user.id,
            access_token=access_token,
            refresh_token=refresh_token,
            id_token=id_token,
            access_expires_at=access_expires_at,
            scope=granted_scope,
            sid=sid,
        )
        return user, session_token, pending.next_url

    def _is_access_token_fresh(self, expires_at_iso: str | None) -> bool:
        if not expires_at_iso:
            return False
        try:
            exp = datetime.fromisoformat(expires_at_iso)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
        except ValueError:
            return False
        return exp > datetime.now(UTC) + timedelta(seconds=ACCESS_TOKEN_REFRESH_LEEWAY_SECONDS)

    async def ensure_fresh_session(
        self,
        session: SessionRecord,
        *,
        force_refresh: bool = False,
    ) -> SessionRecord | None:
        """Ensure an OIDC session's access token is fresh, rotating refresh tokens safely under a per-session lock.

        Parameters:
            session: Active SessionRecord loaded from SQLite.
            force_refresh: When True, bypass expiry check and immediately refresh (e.g. after upstream 401).
        Returns:
            Fresh SessionRecord, or None if the session was revoked (`invalid_grant` / `401 invalid_token`).
        Side effects:
            Calls `/oauth/token` or `/oauth/userinfo`, persists rotated tokens, syncs user claims, or deletes revoked sessions.
        """
        if session.auth_provider != "oidc":
            return session

        if not force_refresh and self._is_access_token_fresh(session.oidc_access_expires_at):
            return session

        lock = self._get_refresh_lock(session.token_hash)
        async with lock:
            # Re-read inside lock in case a concurrent request already rotated the tokens.
            latest = self._users_repo.get_session_by_hash(session.token_hash)
            if latest is None:
                return None
            if not force_refresh and self._is_access_token_fresh(latest.oidc_access_expires_at):
                return latest

            settings = self._settings_repo.get_runtime_settings()
            if not settings.sso_configured:
                return latest

            try:
                discovery = await self.get_discovery(settings.sso_issuer)
            except OIDCError as exc:
                if exc.status_code == 503:
                    logger.warning("OIDC discovery unavailable during token refresh: %s", exc.code)
                    return latest if not force_refresh else None
                raise

            if not latest.oidc_refresh_token:
                try:
                    await self._fetch_userinfo(discovery.userinfo_endpoint, latest.oidc_access_token)
                except OIDCError:
                    self._users_repo.delete_session_by_hash(latest.token_hash)
                    self._refresh_locks.pop(latest.token_hash, None)
                    return None
                return latest

            form = {
                "grant_type": "refresh_token",
                "refresh_token": latest.oidc_refresh_token,
            }
            headers = self._build_client_auth(settings, form)
            try:
                resp = await self._client.post(discovery.token_endpoint, data=form, headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("Transient HTTP error refreshing OIDC session: %s", exc)
                return latest if not force_refresh else None

            if resp.status_code in (400, 401):
                err, _desc = _extract_oauth_error(resp)
                if err in {"invalid_grant", "invalid_token", "access_denied", "invalid_client"}:
                    self._users_repo.delete_session_by_hash(latest.token_hash)
                    self._refresh_locks.pop(latest.token_hash, None)
                    return None
                return None

            if resp.status_code >= 500:
                logger.warning("OIDC token refresh returned HTTP %s", resp.status_code)
                return latest if not force_refresh else None

            try:
                tok_data = resp.json()
            except ValueError:
                return latest

            new_access = str(tok_data.get("access_token") or "")
            if not new_access:
                return latest
            # Always keep the newly rotated refresh token and discard the spent one.
            new_refresh = str(tok_data.get("refresh_token") or "") or None
            new_id_token = str(tok_data.get("id_token") or "") or None
            new_scope = str(tok_data.get("scope") or latest.oidc_scope)
            expires_in = tok_data.get("expires_in")
            ttl_sec = int(expires_in) if isinstance(expires_in, int | float) and expires_in > 0 else 300
            new_expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_sec)).isoformat()

            self._users_repo.update_session_oidc_tokens(
                latest.token_hash,
                access_token=new_access,
                refresh_token=new_refresh,
                id_token=new_id_token,
                access_expires_at=new_expires_at,
                scope=new_scope,
            )

            # Sync updated username/groups/role from fresh ID token if provided.
            if new_id_token:
                try:
                    claims = await self.verify_id_token(
                        new_id_token,
                        settings=settings,
                        discovery=discovery,
                        expected_nonce=None,
                    )
                    sub, username, email, groups = self._extract_profile_claims(claims)
                    updated_user = self._users_repo.upsert_oidc_user(
                        issuer=discovery.issuer,
                        sub=sub,
                        username=username,
                        email=email,
                        groups=groups,
                        admin_groups=settings.admin_group_set,
                    )
                    if not updated_user.is_active:
                        self._users_repo.delete_session_by_hash(latest.token_hash)
                        self._refresh_locks.pop(latest.token_hash, None)
                        return None
                except OIDCError:
                    logger.warning("Could not verify refreshed ID token claims; keeping session tokens.")

            return self._users_repo.get_session_by_hash(latest.token_hash)

    def get_model_api_token(self, session: SessionRecord | None) -> str | None:
        """Return the user's OIDC access token for model API calls when `owg-models` is enabled & granted."""
        if session is None or session.auth_provider != "oidc":
            return None
        settings = self._settings_repo.get_runtime_settings()
        if not settings.sso_configured or not settings.sso_use_model_token:
            return None
        if "owg-models" not in session.scopes:
            return None
        return session.oidc_access_token or None

    async def build_end_session_url(
        self,
        *,
        id_token_hint: str | None,
        post_logout_redirect_uri: str,
    ) -> str | None:
        """Build the openWeightGym `/oauth/end-session` redirect URL to end the shared SSO sign-in."""
        settings = self._settings_repo.get_runtime_settings()
        if not settings.sso_configured:
            return None
        try:
            discovery = await self.get_discovery(settings.sso_issuer)
        except OIDCError:
            return None

        params: dict[str, str] = {
            "post_logout_redirect_uri": post_logout_redirect_uri,
            "state": secrets.token_urlsafe(16),
        }
        if id_token_hint:
            params["id_token_hint"] = id_token_hint
        else:
            params["client_id"] = settings.sso_client_id.strip()

        sep = "&" if "?" in discovery.end_session_endpoint else "?"
        return f"{discovery.end_session_endpoint}{sep}{urlencode(params)}"

    async def revoke_token(self, token: str) -> None:
        """Best-effort revoke a refresh or access token via `/oauth/revoke`."""
        if not token:
            return
        settings = self._settings_repo.get_runtime_settings()
        if not settings.sso_configured:
            return
        try:
            discovery = await self.get_discovery(settings.sso_issuer)
            form = {"token": token}
            headers = self._build_client_auth(settings, form)
            await self._client.post(discovery.revocation_endpoint, data=form, headers=headers)
        except Exception:
            logger.debug("Best-effort OIDC token revocation failed", exc_info=True)

    async def test_discovery(self, issuer_override: str | None = None) -> dict[str, Any]:
        """Probe OIDC discovery and JWKS endpoints for Admin UI verification."""
        settings = self._settings_repo.get_runtime_settings()
        issuer = (issuer_override or settings.sso_issuer).strip().rstrip("/")
        if not issuer:
            raise OIDCError(
                "sso_not_configured",
                "Enter an OIDC issuer URL before testing SSO discovery.",
                status_code=400,
            )
        doc = await self.get_discovery(issuer, force_refresh=True)
        keys = await self._get_jwks(doc.jwks_uri, force_refresh=True)
        rsa_sig_keys = [
            k for k in keys if k.get("kty") == "RSA" and (not k.get("use") or k.get("use") == "sig")
        ]
        return {
            "ok": True,
            "issuer": doc.issuer,
            "authorization_endpoint": doc.authorization_endpoint,
            "token_endpoint": doc.token_endpoint,
            "userinfo_endpoint": doc.userinfo_endpoint,
            "jwks_uri": doc.jwks_uri,
            "end_session_endpoint": doc.end_session_endpoint,
            "jwks_key_count": len(rsa_sig_keys),
        }

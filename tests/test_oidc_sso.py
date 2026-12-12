"""
Purpose: Integration and unit tests for openWeightGym OpenID Connect SSO, PKCE, RS256 JWKS verification, rotating refresh tokens, owg-models token forwarding, end-session logout, and per-user debate isolation.
Role: test
Patterns: contract-first-test, thin-router, service-layer
Depends on: app.config, app.main, app.services.oidc, cryptography, httpx, pytest
Exposes: test_oidc_full_login_flow_and_per_user_isolation, test_oidc_rename_preserves_history_via_sub, test_oidc_callback_security_and_key_rotation, test_oidc_refresh_rotation_invalid_grant_and_owg_models, test_oidc_end_session_logout_and_admin_settings
Tests: tests/test_oidc_sso.py
Invariants: Uses isolated temp directories, real RSA keypairs generated in-process, and mocked HTTP transports with zero external network calls.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.config import AppConfig
from app.main import create_app


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_to_b64url(val: int) -> str:
    length = max(1, (val.bit_length() + 7) // 8)
    return _b64url(val.to_bytes(length, "big"))


class MockOIDCProvider:
    """In-memory mock of openWeightGym's OpenID Connect provider and model API."""

    def __init__(
        self,
        *,
        issuer: str = "https://auth.example.com",
        client_id: str = "owg_test_client",
        client_secret: str = "owgs_test_secret",
        discovery_unavailable: bool = False,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.discovery_unavailable = discovery_unavailable

        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "key-1"
        self.jwks_requests = 0
        self.refresh_requests = 0
        self.seen_model_auth_headers: list[str] = []

        self.active_codes: dict[str, dict[str, Any]] = {}
        self.active_refresh_tokens: dict[str, dict[str, Any]] = {}
        self.spent_refresh_tokens: set[str] = set()
        self.revoked_sessions: set[str] = set()
        self.force_refresh_invalid_grant = False
        self.tamper_id_token_sig = False
        self.override_id_token_nonce: str | None = None
        self.override_id_token_alg: str | None = None
        self.next_access_ttl = 300
        self.next_granted_scope: str | None = None

    def rotate_key(self, new_kid: str = "key-2") -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = new_kid

    def jwk(self) -> dict[str, str]:
        pub = self.private_key.public_key().public_numbers()
        return {
            "kty": "RSA",
            "use": "sig",
            "alg": "RS256",
            "kid": self.kid,
            "n": _int_to_b64url(pub.n),
            "e": _int_to_b64url(pub.e),
        }

    def sign_id_token(self, claims: dict[str, Any]) -> str:
        alg = self.override_id_token_alg or "RS256"
        header = {"alg": alg, "typ": "JWT", "kid": self.kid}
        header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        payload_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        if alg == "none":
            return f"{header_b64}.{payload_b64}."
        sig = self.private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        if self.tamper_id_token_sig:
            sig = bytes([sig[0] ^ 0xFF]) + sig[1:]
        return f"{header_b64}.{payload_b64}.{_b64url(sig)}"

    def issue_auth_code(
        self,
        *,
        code: str,
        sub: str,
        username: str,
        email: str | None,
        groups: list[str],
        redirect_uri: str,
        code_challenge: str,
        nonce: str,
        scope: str,
    ) -> None:
        self.active_codes[code] = {
            "sub": sub,
            "username": username,
            "email": email,
            "groups": groups,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "nonce": nonce,
            "scope": scope,
        }

    def _check_client_auth(self, request: httpx.Request, form: dict[str, list[str]]) -> bool:
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Basic "):
            raw = base64.b64decode(auth_header[6:]).decode("utf-8")
            cid, csec = raw.split(":", 1)
            return cid == self.client_id and csec == self.client_secret
        cid = (form.get("client_id") or [""])[0]
        csec = (form.get("client_secret") or [""])[0]
        if not self.client_secret:
            return cid == self.client_id
        return cid == self.client_id and csec == self.client_secret

    def handle_oidc(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.discovery_unavailable and path == "/.well-known/openid-configuration":
            return httpx.Response(
                503,
                json={"error": "temporarily_unavailable", "error_description": "SSO switched off"},
            )

        if path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{self.issuer}/oauth/authorize",
                    "token_endpoint": f"{self.issuer}/oauth/token",
                    "userinfo_endpoint": f"{self.issuer}/oauth/userinfo",
                    "jwks_uri": f"{self.issuer}/oauth/jwks",
                    "revocation_endpoint": f"{self.issuer}/oauth/revoke",
                    "end_session_endpoint": f"{self.issuer}/oauth/end-session",
                },
            )

        if path == "/oauth/jwks":
            self.jwks_requests += 1
            return httpx.Response(200, json={"keys": [self.jwk()]})

        if path == "/oauth/token":
            form = parse_qs(request.content.decode("utf-8"))
            if not self._check_client_auth(request, form):
                return httpx.Response(401, json={"error": "invalid_client"})

            grant_type = (form.get("grant_type") or [""])[0]
            if grant_type == "authorization_code":
                code = (form.get("code") or [""])[0]
                verifier = (form.get("code_verifier") or [""])[0]
                redirect_uri = (form.get("redirect_uri") or [""])[0]
                entry = self.active_codes.pop(code, None)
                if entry is None:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                if entry["redirect_uri"] != redirect_uri:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                expected_challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
                if expected_challenge != entry["code_challenge"]:
                    return httpx.Response(
                        400,
                        json={"error": "invalid_grant", "error_description": "PKCE mismatch"},
                    )

                now = int(time.time())
                granted_scope = self.next_granted_scope or entry["scope"]
                access_tok = f"lc_access_{entry['sub']}_{now}"
                refresh_tok = f"owgr_ref_{entry['sub']}_1"
                claims: dict[str, Any] = {
                    "iss": self.issuer,
                    "sub": entry["sub"],
                    "aud": self.client_id,
                    "azp": self.client_id,
                    "exp": now + 300,
                    "iat": now,
                    "auth_time": now,
                    "sid": f"sid_{entry['sub']}",
                    "amr": ["pwd"],
                    "nonce": self.override_id_token_nonce or entry["nonce"],
                    "preferred_username": entry["username"],
                    "name": entry["username"],
                    "groups": entry["groups"],
                }
                if entry["email"]:
                    claims["email"] = entry["email"]
                    claims["email_verified"] = True

                self.active_refresh_tokens[refresh_tok] = {
                    "sub": entry["sub"],
                    "username": entry["username"],
                    "email": entry["email"],
                    "groups": entry["groups"],
                    "scope": granted_scope,
                    "seq": 1,
                }
                return httpx.Response(
                    200,
                    headers={"Cache-Control": "no-store"},
                    json={
                        "access_token": access_tok,
                        "token_type": "Bearer",
                        "expires_in": self.next_access_ttl,
                        "refresh_token": refresh_tok,
                        "id_token": self.sign_id_token(claims),
                        "scope": granted_scope,
                    },
                )

            if grant_type == "refresh_token":
                self.refresh_requests += 1
                if self.force_refresh_invalid_grant:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                old_refresh = (form.get("refresh_token") or [""])[0]
                if old_refresh in self.spent_refresh_tokens:
                    return httpx.Response(
                        400,
                        json={"error": "invalid_grant", "error_description": "Refresh token reused"},
                    )
                rec = self.active_refresh_tokens.pop(old_refresh, None)
                if rec is None:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.spent_refresh_tokens.add(old_refresh)
                new_seq = rec["seq"] + 1
                new_refresh = f"owgr_ref_{rec['sub']}_{new_seq}"
                new_access = f"lc_access_{rec['sub']}_v{new_seq}"
                rec["seq"] = new_seq
                self.active_refresh_tokens[new_refresh] = rec
                now = int(time.time())
                claims = {
                    "iss": self.issuer,
                    "sub": rec["sub"],
                    "aud": self.client_id,
                    "azp": self.client_id,
                    "exp": now + 300,
                    "iat": now,
                    "preferred_username": rec["username"],
                    "name": rec["username"],
                    "groups": rec["groups"],
                }
                return httpx.Response(
                    200,
                    headers={"Cache-Control": "no-store"},
                    json={
                        "access_token": new_access,
                        "token_type": "Bearer",
                        "expires_in": 300,
                        "refresh_token": new_refresh,
                        "id_token": self.sign_id_token(claims),
                        "scope": rec["scope"],
                    },
                )

            return httpx.Response(400, json={"error": "unsupported_grant_type"})

        if path == "/oauth/revoke":
            return httpx.Response(200)

        return httpx.Response(404, json={"error": "not_found"})

    def handle_models(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            self.seen_model_auth_headers.append(request.headers.get("authorization", ""))
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "id": "demo-chat-model",
                            "owned_by": "loadcoach",
                            "capabilities": {"chat": True, "streaming": True},
                        }
                    ],
                },
            )
        return httpx.Response(404)


def _make_sso_config(
    tmp_path: Path,
    *,
    issuer: str = "https://auth.example.com",
    client_id: str = "owg_test_client",
    client_secret: str = "owgs_test_secret",
    admin_groups: str = "admins",
    use_model_token: bool = True,
) -> AppConfig:
    return AppConfig(
        owg_protocol="http",
        owg_host="mock-owg",
        owg_port=8442,
        owg_api_key="app-fallback-api-key",
        suite_application="ai-debate",
        data_dir=tmp_path,
        sso_enabled=True,
        sso_issuer=issuer,
        sso_client_id=client_id,
        sso_client_secret=client_secret,
        sso_redirect_uri="http://test/api/auth/sso/callback",
        sso_post_logout_redirect_uri="http://test/login?logged_out=1",
        sso_use_model_token=use_model_token,
        sso_admin_groups=admin_groups,
    )


async def _perform_sso_login(
    client: httpx.AsyncClient,
    provider: MockOIDCProvider,
    *,
    code: str,
    sub: str,
    username: str,
    email: str | None = None,
    groups: list[str] | None = None,
) -> httpx.Response:
    r_login = await client.get("/api/auth/sso/login", follow_redirects=False)
    assert r_login.status_code == 302
    loc = r_login.headers["location"]
    parsed = urlparse(loc)
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.example.com"
    assert parsed.path == "/oauth/authorize"
    assert qs["response_type"] == ["code"]
    assert qs["code_challenge_method"] == ["S256"]
    assert "openid" in qs["scope"][0].split()

    provider.issue_auth_code(
        code=code,
        sub=sub,
        username=username,
        email=email,
        groups=groups or [],
        redirect_uri=qs["redirect_uri"][0],
        code_challenge=qs["code_challenge"][0],
        nonce=qs["nonce"][0],
        scope=qs["scope"][0],
    )
    return await client.get(
        "/api/auth/sso/callback",
        params={"code": code, "state": qs["state"][0], "iss": provider.issuer},
        follow_redirects=False,
    )


@pytest.mark.asyncio
async def test_oidc_full_login_flow_and_per_user_isolation(tmp_path: Path) -> None:
    provider = MockOIDCProvider()
    cfg = _make_sso_config(tmp_path)
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        app.state.oidc_service.set_transport(httpx.MockTransport(provider.handle_oidc))
        app.state.llm_client._transport = httpx.MockTransport(provider.handle_models)
        await app.state.llm_client.configure(
            base_url=app.state.llm_client.base_url + "/x",
            api_key=app.state.llm_client._api_key,
        )
        await app.state.llm_client.configure(
            base_url="http://mock-owg:8442",
            api_key="app-fallback-api-key",
        )

        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test") as alice_client,
            httpx.AsyncClient(transport=transport, base_url="http://test") as bob_client,
            httpx.AsyncClient(transport=transport, base_url="http://test") as anon_client,
        ):
            # Status advertises SSO-first mode and hides local auth
            st = (await anon_client.get("/api/auth/status")).json()
            assert st["sso_enabled"] is True
            assert st["local_auth_enabled"] is False

            # Local password register/login are rejected while SSO is enabled
            assert (
                await anon_client.post(
                    "/api/auth/register",
                    json={"username": "local", "password": "password123"},
                )
            ).status_code == 403
            assert (
                await anon_client.post(
                    "/api/auth/login",
                    json={"username": "local", "password": "password123"},
                )
            ).status_code == 403

            # Unauthenticated `/` redirects straight to SSO login
            r_home = await anon_client.get("/", follow_redirects=False)
            assert r_home.status_code == 302
            assert r_home.headers["location"].startswith("/api/auth/sso/login")

            # Alice (admin group) and Bob (regular group) sign in via OIDC
            r_cb_a = await _perform_sso_login(
                alice_client,
                provider,
                code="code_alice",
                sub="sub-alice-001",
                username="alice",
                email="alice@example.com",
                groups=["admins"],
            )
            assert r_cb_a.status_code == 302
            assert r_cb_a.headers["location"] == "/"

            r_cb_b = await _perform_sso_login(
                bob_client,
                provider,
                code="code_bob",
                sub="sub-bob-002",
                username="bob",
                email="bob@example.com",
                groups=["members"],
            )
            assert r_cb_b.status_code == 302

            me_a = (await alice_client.get("/api/auth/me")).json()
            me_b = (await bob_client.get("/api/auth/me")).json()
            assert me_a["username"] == "alice"
            assert me_a["role"] == "admin"
            assert me_a["auth_provider"] == "oidc"
            assert me_a["email"] == "alice@example.com"
            assert me_b["username"] == "bob"
            assert me_b["role"] == "user"

            # Alice creates a debate; Bob has completely separate conversation history
            r_deb_a = await alice_client.post(
                "/api/debates",
                json={"title": "Alice Private Debate", "scene_prompt": "Topic A"},
            )
            assert r_deb_a.status_code == 201
            alice_debate_id = r_deb_a.json()["id"]

            r_deb_b = await bob_client.post(
                "/api/debates",
                json={"title": "Bob Private Debate", "scene_prompt": "Topic B"},
            )
            assert r_deb_b.status_code == 201
            bob_debate_id = r_deb_b.json()["id"]

            alice_list = [d["id"] for d in (await alice_client.get("/api/debates")).json()]
            bob_list = [d["id"] for d in (await bob_client.get("/api/debates")).json()]
            assert alice_list == [alice_debate_id]
            assert bob_list == [bob_debate_id]
            assert (await bob_client.get(f"/api/debates/{alice_debate_id}")).status_code == 404
            assert (await alice_client.get(f"/api/debates/{bob_debate_id}")).status_code == 404

            # Role enforcement: Alice accesses admin settings, Bob is forbidden
            assert (await alice_client.get("/api/admin/settings")).status_code == 200
            assert (await bob_client.get("/api/admin/settings")).status_code == 403


@pytest.mark.asyncio
async def test_oidc_rename_preserves_history_via_sub(tmp_path: Path) -> None:
    provider = MockOIDCProvider()
    cfg = _make_sso_config(tmp_path)
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        app.state.oidc_service.set_transport(httpx.MockTransport(provider.handle_oidc))
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client1:
            r1 = await _perform_sso_login(
                client1,
                provider,
                code="c1",
                sub="immutable-sub-99",
                username="original_name",
                groups=["members"],
            )
            assert r1.status_code == 302
            u1 = (await client1.get("/api/auth/me")).json()
            deb = (
                await client1.post(
                    "/api/debates",
                    json={"title": "Must Survive Rename", "scene_prompt": "Check sub keying"},
                )
            ).json()

        # Same person signs in from a fresh browser after renaming account in openWeightGym
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client2:
            r2 = await _perform_sso_login(
                client2,
                provider,
                code="c2",
                sub="immutable-sub-99",
                username="renamed_person",
                groups=["admins"],
            )
            assert r2.status_code == 302
            u2 = (await client2.get("/api/auth/me")).json()
            assert u2["id"] == u1["id"]
            assert u2["username"] == "renamed_person"
            assert u2["role"] == "admin"

            debates = (await client2.get("/api/debates")).json()
            assert [d["id"] for d in debates] == [deb["id"]]


@pytest.mark.asyncio
async def test_oidc_callback_security_and_key_rotation(tmp_path: Path) -> None:
    provider = MockOIDCProvider()
    cfg = _make_sso_config(tmp_path)
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        app.state.oidc_service.set_transport(httpx.MockTransport(provider.handle_oidc))
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Wrong issuer in callback
            r_login = await client.get("/api/auth/sso/login", follow_redirects=False)
            qs = parse_qs(urlparse(r_login.headers["location"]).query)
            r_bad_iss = await client.get(
                "/api/auth/sso/callback",
                params={"code": "x", "state": qs["state"][0], "iss": "https://evil.example.com"},
                follow_redirects=False,
            )
            assert r_bad_iss.status_code == 302
            assert "sso_error=invalid_issuer" in r_bad_iss.headers["location"]

            # 2. Tampered ID token signature is rejected
            provider.tamper_id_token_sig = True
            r_bad_sig = await _perform_sso_login(
                client,
                provider,
                code="code_bad_sig",
                sub="sub-sec",
                username="secuser",
            )
            assert r_bad_sig.status_code == 302
            assert "sso_error=invalid_id_token" in r_bad_sig.headers["location"]
            assert (await client.get("/api/auth/me")).status_code == 401
            provider.tamper_id_token_sig = False

            # 3. Nonce mismatch is rejected
            provider.override_id_token_nonce = "wrong-nonce"
            r_bad_nonce = await _perform_sso_login(
                client,
                provider,
                code="code_bad_nonce",
                sub="sub-sec",
                username="secuser",
            )
            assert "sso_error=invalid_id_token" in r_bad_nonce.headers["location"]
            provider.override_id_token_nonce = None

            # 4. OAuth error callback (access_denied) redirects cleanly to /login
            r_login2 = await client.get("/api/auth/sso/login", follow_redirects=False)
            qs2 = parse_qs(urlparse(r_login2.headers["location"]).query)
            r_denied = await client.get(
                "/api/auth/sso/callback",
                params={
                    "error": "access_denied",
                    "error_description": "Group not permitted",
                    "state": qs2["state"][0],
                    "iss": provider.issuer,
                },
                follow_redirects=False,
            )
            assert r_denied.status_code == 302
            assert "sso_error=access_denied" in r_denied.headers["location"]

            # 5. Successful login populates JWKS cache; key rotation triggers automatic JWKS refetch
            r_ok1 = await _perform_sso_login(
                client, provider, code="code_k1", sub="sub-rot", username="rotuser"
            )
            assert r_ok1.headers["location"] == "/"
            jwks_before = provider.jwks_requests

            provider.rotate_key("key-2")
            r_ok2 = await _perform_sso_login(
                client, provider, code="code_k2", sub="sub-rot", username="rotuser"
            )
            assert r_ok2.headers["location"] == "/"
            assert provider.jwks_requests == jwks_before + 1


@pytest.mark.asyncio
async def test_oidc_refresh_rotation_invalid_grant_and_owg_models(tmp_path: Path) -> None:
    provider = MockOIDCProvider()
    provider.next_access_ttl = 1  # expires immediately so next request must refresh
    cfg = _make_sso_config(tmp_path, use_model_token=True)
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        app.state.oidc_service.set_transport(httpx.MockTransport(provider.handle_oidc))
        app.state.llm_client._transport = httpx.MockTransport(provider.handle_models)
        await app.state.llm_client.configure(
            base_url="http://mock-owg:8443",
            api_key="app-fallback-api-key",
        )
        await app.state.llm_client.configure(
            base_url="http://mock-owg:8442",
            api_key="app-fallback-api-key",
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_cb = await _perform_sso_login(
                client,
                provider,
                code="code_refresh",
                sub="sub-ref",
                username="refuser",
                groups=["members"],
            )
            assert r_cb.status_code == 302

            # Concurrent requests while access token is near expiry must refresh ONLY ONCE
            # (never double-spending the rotating refresh token!)
            results = await asyncio.gather(
                client.get("/api/models"),
                client.get("/api/models"),
                client.get("/api/auth/me"),
            )
            assert all(r.status_code == 200 for r in results)
            assert provider.refresh_requests == 1
            # Model API received the refreshed user OIDC access token, NOT the app fallback key
            assert len(provider.seen_model_auth_headers) == 2
            assert all(
                hdr == "Bearer lc_access_sub-ref_v2" for hdr in provider.seen_model_auth_headers
            )

            # Force session expiry + invalid_grant from issuer -> treated as signed out!
            conn = sqlite3.connect(str(cfg.db_path))
            conn.execute("UPDATE sessions SET oidc_access_expires_at = '2000-01-01T00:00:00+00:00'")
            conn.commit()
            conn.close()

            provider.force_refresh_invalid_grant = True
            r_after_revoke = await client.get("/api/auth/me")
            assert r_after_revoke.status_code == 401

            # Local session row was removed
            conn = sqlite3.connect(str(cfg.db_path))
            remaining = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            conn.close()
            assert remaining == 0


@pytest.mark.asyncio
async def test_oidc_end_session_logout_and_admin_settings(tmp_path: Path) -> None:
    provider = MockOIDCProvider()
    cfg = _make_sso_config(tmp_path)
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        app.state.oidc_service.set_transport(httpx.MockTransport(provider.handle_oidc))
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as admin_client:
            await _perform_sso_login(
                admin_client,
                provider,
                code="code_adm",
                sub="sub-adm",
                username="admin_sso",
                groups=["admins"],
            )

            # Admin settings redact sso_client_secret and encrypt it at rest
            r_patch = await admin_client.patch(
                "/api/admin/settings",
                json={
                    "sso_client_secret": "owgs_brand_new_secret",
                    "sso_admin_groups": "admins,ops",
                },
            )
            assert r_patch.status_code == 200
            assert "owgs_brand_new_secret" not in r_patch.text
            assert r_patch.json()["sso_client_secret_configured"] is True

            conn = sqlite3.connect(str(cfg.db_path))
            enc = conn.execute(
                "SELECT sso_client_secret_encrypted FROM app_settings WHERE id = 1"
            ).fetchone()[0]
            conn.close()
            assert enc and "owgs_brand_new_secret" not in enc

            # Test SSO discovery endpoint
            r_test_sso = await admin_client.post("/api/admin/test-sso", json={})
            assert r_test_sso.status_code == 200
            assert r_test_sso.json()["ok"] is True
            assert r_test_sso.json()["jwks_key_count"] == 1

            # Logout returns openWeightGym end-session URL with id_token_hint & post_logout_redirect_uri
            r_logout = await admin_client.post("/api/auth/logout")
            assert r_logout.status_code == 200
            redirect_url = r_logout.json()["redirect_url"]
            parsed = urlparse(redirect_url)
            qs = parse_qs(parsed.query)
            assert parsed.path == "/oauth/end-session"
            assert "id_token_hint" in qs and qs["id_token_hint"][0]
            assert qs["post_logout_redirect_uri"] == ["http://test/login?logged_out=1"]
            assert "state" in qs and qs["state"][0]

            # Session is now cleared
            assert (await admin_client.get("/api/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_existing_db_seeds_sso_from_env_without_overwriting_api_settings(
    tmp_path: Path,
) -> None:
    # Step 1: Initialize an existing deployment with no SSO configured
    old_cfg = AppConfig(
        owg_protocol="http",
        owg_host="10.77.10.42",
        owg_port=8442,
        owg_api_key="existing-api-key",
        data_dir=tmp_path,
    )
    app1 = create_app(old_cfg)
    async with app1.router.lifespan_context(app1):
        rt1 = app1.state.settings_repo.get_runtime_settings()
        assert rt1.sso_configured is False
        assert rt1.api_host == "10.77.10.42"

    # Step 2: Restart against the same DB with OWG_SSO_* configured in env
    upgraded_cfg = AppConfig(
        owg_protocol="http",
        owg_host="127.0.0.1",
        owg_port=8442,
        owg_api_key="",
        data_dir=tmp_path,
        sso_enabled=True,
        sso_issuer="https://auth.example.com",
        sso_client_id="owg_upgraded",
        sso_client_secret="owgs_upgraded_secret",
        sso_redirect_uri="https://debate.example.com/api/auth/sso/callback",
        sso_admin_groups="admins",
    )
    app2 = create_app(upgraded_cfg)
    async with app2.router.lifespan_context(app2):
        rt2 = app2.state.settings_repo.get_runtime_settings()
        # Existing API settings preserved
        assert rt2.api_host == "10.77.10.42"
        assert rt2.api_key == "existing-api-key"
        # Empty SSO settings seeded from env
        assert rt2.sso_configured is True
        assert rt2.sso_issuer == "https://auth.example.com"
        assert rt2.sso_client_id == "owg_upgraded"
        assert rt2.sso_client_secret == "owgs_upgraded_secret"
        assert rt2.sso_redirect_uri == "https://debate.example.com/api/auth/sso/callback"


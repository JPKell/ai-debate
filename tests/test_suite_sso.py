"""Real suite cookies, PKCE, the standard /auth/callback and CSRF with a fake issuer."""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

# Reuse the isolated app fixture; the raw app has no identity overrides.
from test_suite_backend import suite_client  # noqa: F401


def test_suite_sso_standard_callback_and_csrf(suite_client):  # noqa: F811 - imported pytest fixture
    app = suite_client.raw_app
    auth = app.state.suite_auth
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test-key", alg="RS256", use="sig")
    pending = {}

    def handler(request):
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://auth.jpk.sh",
                    "code_challenge_methods_supported": ["S256"],
                    "authorization_endpoint": "https://auth.jpk.sh/authorize",
                    "token_endpoint": "https://auth.jpk.sh/token",
                    "jwks_uri": "https://auth.jpk.sh/jwks",
                    "userinfo_endpoint": "https://auth.jpk.sh/userinfo",
                },
            )
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path == "/token":
            form = parse_qs(request.content.decode())
            assert form["redirect_uri"] == ["https://aidebate.test/auth/callback"]
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest())
                .decode()
                .rstrip("=")
            )
            assert challenge == pending["code_challenge"][0]
            token = jwt.encode(
                {
                    "iss": "https://auth.jpk.sh",
                    "aud": "ai-debate",
                    "sub": "issuer-sub",
                    "nonce": pending["nonce"][0],
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 300,
                },
                key,
                algorithm="RS256",
                headers={"kid": "test-key"},
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "test-model-token",
                    "id_token": token,
                    "expires_in": 300,
                    "scope": "openid profile groups owg-models",
                },
            )
        if request.url.path == "/userinfo":
            return httpx.Response(200, json={"sub": "issuer-sub", "name": "Example", "groups": []})
        raise AssertionError(request.url.path)

    auth.issuer.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with TestClient(app, base_url="https://aidebate.test") as client:
        login = client.get("/auth/login", follow_redirects=False)
        assert login.status_code == 302
        pending.update(parse_qs(urlsplit(login.headers["location"]).query))
        assert pending["redirect_uri"] == ["https://aidebate.test/auth/callback"]
        legacy = client.get(
            "/api/auth/sso/callback",
            params={"code": "fake-code", "state": pending["state"][0], "iss": "https://auth.jpk.sh"},
            follow_redirects=False,
        )
        assert legacy.status_code == 404, "the legacy callback alias is retired"
        callback = client.get(
            "/auth/callback",
            params={"code": "fake-code", "state": pending["state"][0], "iss": "https://auth.jpk.sh"},
            follow_redirects=False,
        )
        assert callback.status_code == 302, callback.text
        cookie = callback.headers["set-cookie"]
        assert "__Host-session" in cookie and "Secure" in cookie and "HttpOnly" in cookie
        info = client.get("/auth/session").json()
        assert info["user"]["sub"] == "issuer-sub"
        assert client.post("/api/v1/debates", json={}).status_code == 403
        created = client.post("/api/v1/debates", json={"title": "Owned"}, headers={"X-CSRF-Token": info["csrf_token"]})
        assert created.status_code == 201, created.text
        assert created.json()["user_id"] == "issuer-sub"

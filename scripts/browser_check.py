"""Browser smoke test with real CSP, suite sessions and isolated Postgres/model fakes.

Run after the web build. No test routes or authentication bypasses enter application code.
"""

import asyncio
import json
import logging
import os
import socket
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from playwright.async_api import async_playwright, expect
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from suite_auth import TokenSet
from suite_common.db import Base

from app.suite.llm import ModelClient
from app.suite.main import build
from app.suite.settings import Settings


async def check():
    with tempfile.TemporaryDirectory(prefix="ai-debate-browser-") as directory:
        tmp = Path(directory)
        (tmp / "session").write_text("synthetic-test-secret-" * 3)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(minutes=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        (tmp / "key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        (tmp / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"https://127.0.0.1:{port}"
        settings = Settings(
            public_url=url, env="test", oidc_client_id="ai-debate", session_secret_file=tmp / "session", data_dir=tmp
        )
        engine = create_async_engine(os.environ["TEST_DATABASE_URL"], poolclass=NullPool, hide_parameters=True)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

        def models(request):
            assert request.headers["authorization"] == "Bearer browser-test-token"
            assert request.headers["x-suite-sensitivity"] == "s2"
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": name,
                                "owned_by": "loadcoach",
                                "capabilities": {"chat": True, "streaming": True},
                                "context_window": 8192,
                            }
                            for name in ["model-alpha", "model-beta"]
                        ]
                    },
                )
            body = json.loads(request.content)
            if body.get("stream"):
                chunks = [
                    {"choices": [{"delta": {"reasoning_content": "private reasoning"}, "finish_reason": None}]},
                    {
                        "choices": [{"delta": {"content": "Argument from " + body["model"]}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                    },
                ]
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream", "X-LoadCoach-Context-Tokens": "8192"},
                    content="".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n",
                )
            return httpx.Response(200, json={"choices": [{"message": {"content": "A neutral summary"}}]})

        llm = ModelClient(settings)
        await llm._client.aclose()
        llm._client = httpx.AsyncClient(base_url="https://fake-models", transport=httpx.MockTransport(models))
        app = build(settings, engine, llm)
        sid, _ = await app.state.suite_auth.store.create(
            {"sub": "browser-test-person", "name": "Example person", "groups": ["ai-debate-admin"]},
            TokenSet("browser-test-token", time.time() + 3600),
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                ssl_keyfile=str(tmp / "key.pem"),
                ssl_certfile=str(tmp / "cert.pem"),
                log_level="warning",
                access_log=False,
            )
        )
        task = asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.05)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                ctx = await browser.new_context(ignore_https_errors=True, viewport={"width": 1600, "height": 1000})
                await ctx.add_cookies(
                    [
                        {
                            "name": "__Host-session",
                            "value": sid,
                            "url": url,
                            "secure": True,
                            "httpOnly": True,
                            "sameSite": "Lax",
                        }
                    ]
                )
                page = await ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                response = await page.goto(url)
                assert "content-security-policy" in response.headers
                await expect(page.get_by_role("heading", name="Live model debate arena")).to_be_visible()
                for label, model in [("Model A model", "model-alpha"), ("Model B model", "model-beta")]:
                    await page.get_by_label(label, exact=True).click()
                    await page.get_by_role("option", name=model, exact=True).click()
                await page.get_by_label("Debate title", exact=True).fill("Browser parity check")
                await page.get_by_label("Scene or topic", exact=True).fill("Two positions, with an action narrator.")
                await page.get_by_role("button", name="Limits, opening speaker and compaction").click()
                await page.get_by_label("Turn limit", exact=True).fill("4")
                await page.get_by_label("Enable third action narrator", exact=True).click()
                await page.get_by_label("Narrator model", exact=True).click()
                await page.get_by_role("option", name="model-alpha", exact=True).click()
                await page.get_by_role("button", name="Start", exact=True).click()
                await expect(page.get_by_text("limit reached", exact=True)).to_be_visible(timeout=15000)
                await expect(page.get_by_text("Argument from model-beta", exact=True).first).to_be_visible()
                await page.get_by_placeholder("Interject as moderator").fill("Moderator direction")
                await page.get_by_placeholder("Interject as moderator").press("Enter")
                await expect(page.get_by_text("Moderator direction", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Compact context", exact=True).click()
                await expect(page.get_by_role("heading", name="Context compacted").first).to_be_visible()
                await page.get_by_role("button", name="Export", exact=True).click()
                async with page.expect_download() as download:
                    await page.get_by_role("button", name="Download JSON").click()
                exported = json.loads(Path(await (await download.value).path()).read_text())
                assert len(exported["messages"]) >= 5 and exported["compactions"]
                await page.get_by_role("button", name="Preferences", exact=True).click()
                await page.get_by_label("Light or dark", exact=True).click()
                await page.get_by_role("option", name="Light", exact=True).click()
                await page.get_by_role("button", name="Close", exact=True).click()
                await expect(page.locator("html")).to_have_attribute("data-mode", "light")
                if os.environ.get("UPDATE_SCREENSHOTS") == "1":
                    await page.screenshot(path="docs/screenshot-light.png", full_page=True)
                await page.get_by_role("button", name="Preferences", exact=True).click()
                await page.get_by_label("Light or dark", exact=True).click()
                async with page.expect_response(
                    lambda r: (
                        r.url.endswith("/api/v1/preferences")
                        and r.request.method == "PATCH"
                        and '"mode":"dark"' in (r.request.post_data or "")
                    )
                ):
                    await page.get_by_role("option", name="Dark", exact=True).click()
                await page.get_by_role("button", name="Close", exact=True).click()
                if os.environ.get("UPDATE_SCREENSHOTS") == "1":
                    await page.screenshot(path="docs/screenshot-dark.png", full_page=True)
                await page.reload()
                await expect(page.get_by_text("Moderator direction", exact=True)).to_be_visible()
                await expect(page.locator("html")).to_have_attribute("data-mode", "dark")
                await page.set_viewport_size({"width": 390, "height": 844})
                await page.get_by_role("button", name="Model A settings", exact=True).click()
                await expect(
                    page.get_by_role("dialog", name="Model A settings", exact=True).get_by_label(
                        "Model A model", exact=True
                    )
                ).to_be_visible()
                await page.get_by_role("button", name="Close", exact=True).click()
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                    "Mobile page overflows"
                )
                if os.environ.get("UPDATE_SCREENSHOTS") == "1":
                    await page.screenshot(path="docs/screenshot-mobile.png", full_page=True)
                assert not errors, errors
                await browser.close()
                logging.getLogger(__name__).info(
                    "Browser checks passed: CSP, signed-in sessions, streaming/narrator, moderator, compaction, JSON export, themes, reconnect and mobile drawers."
                )
        finally:
            server.should_exit = True
            await task
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(check())

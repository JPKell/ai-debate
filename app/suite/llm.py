"""Preserve OpenAI streaming compatibility with suite TLS, trace and S2 headers."""

import json
from contextvars import ContextVar
from uuid import uuid4

import httpx
from suite_common import context

from app.services.llm_client import OpenWeightGymClient

SUMMARY_META = ContextVar("ai_debate_summary_meta", default=None)


class ModelClient(OpenWeightGymClient):
    """Per-person tokens only; no app API key fallback, no prompt logging."""

    def __init__(self, settings):
        self.settings = settings
        super().__init__(
            base_url=str(settings.suite_api_url or "http://127.0.0.1:8442"),
            api_key="",
            suite_application=settings.app_name,
            default_priority=settings.default_priority,
            default_node=settings.default_node,
            log_off=True,
        )

    def _make_client(self, base_url):
        from suite_common.http import suite_client

        client = suite_client(self.settings, base_url=base_url, sensitivity="s2")
        client.timeout = httpx.Timeout(connect=15, read=300, write=30, pool=15)
        client.event_hooks.setdefault("response", []).append(self._capture_summary)
        return client

    def _base_headers(self, trace_id=None, api_key_override=None):
        if not api_key_override:
            from suite_common import SuiteError

            raise SuiteError("unauthenticated", status=401)
        headers = super()._base_headers(trace_id=trace_id, api_key_override=api_key_override)
        headers["X-Suite-Sensitivity"] = "s2"
        headers["X-Request-ID"] = context.request_id.get() or str(uuid4())
        return headers

    async def _capture_summary(self, response):
        if response.request.url.path != "/v1/chat/completions" or response.status_code >= 400:
            return
        payload = json.loads(response.request.content)
        if payload.get("stream"):
            return
        await response.aread()
        body = response.json()
        SUMMARY_META.set(
            {
                "request_id": response.headers.get("x-request-id") or context.request_id.get(),
                "response_id": body.get("id"),
            }
        )

    @property
    def summary_metadata(self):
        return SUMMARY_META.get() or {}

    async def complete_summary(self, **kwargs):
        SUMMARY_META.set({})
        return await super().complete_summary(**kwargs)

    async def stream_chat_completion(self, **kwargs):
        async for event in super().stream_chat_completion(**kwargs):
            if event.kind in {"meta", "done"} and not event.meta.get("request_id"):
                event.meta["request_id"] = context.request_id.get()
            yield event

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from scb.analyzers import EmotionAnalyzer
from scb.app import create_app
from scb.config import Settings


@pytest.fixture(scope="session")
def emotion():
    return EmotionAnalyzer()


class FakeUpstream:
    """Stands in for the LLM provider; records what the wrapper actually sent."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status_for: dict[str, int] = {}
        self.raise_error: Exception | None = None

    @property
    def last(self) -> dict:
        return self.requests[-1]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.raise_error:
            raise self.raise_error
        body = json.loads(request.content)
        self.requests.append({"body": body, "auth": request.headers.get("authorization"), "url": str(request.url)})
        status = self.status_for.get(body["model"], 200)
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "rate limited"}}, headers={"retry-after": "7"})
        if body.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=STREAM_BYTES)
        return httpx.Response(
            200,
            json={
                "id": "cmpl-1",
                "object": "chat.completion",
                "model": body["model"],
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "hello!"}, "finish_reason": "stop"}
                ],
            },
        )


STREAM_BYTES = (
    b'data: {"choices":[{"delta":{"content":"hel"}}]}\n\n'
    b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
    b"data: [DONE]\n\n"
)


@pytest.fixture
def upstream():
    return FakeUpstream()


@pytest.fixture
def make_client(upstream, emotion):
    clients = []

    def _make(**overrides) -> TestClient:
        settings = Settings(
            upstream_base_url="https://upstream.test/v1",
            upstream_api_key="owner-key",
            models=["model-a", "model-b"],
            demo_requests_per_ip_per_hour=100,
            demo_requests_per_day=1000,
            metrics_token=None,
        )
        for k, v in overrides.items():
            setattr(settings, k, v)
        client = TestClient(create_app(settings, analyzers=[emotion], transport=httpx.MockTransport(upstream.handler)))
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def chat(client: TestClient, text: str, headers: dict | None = None, **body):
    payload = {"model": "auto", "messages": [{"role": "user", "content": text}], **body}
    return client.post("/v1/chat/completions", json=payload, headers=headers or {})

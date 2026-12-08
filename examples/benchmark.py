"""Measure what the wrapper itself costs: analysis + redaction before the request is forwarded.

The upstream is mocked (it answers instantly), so the numbers are the wrapper's own
overhead, not the LLM's latency.

    uv run examples/benchmark.py
"""

import platform
import statistics

import httpx
from fastapi.testclient import TestClient

from scb.app import create_app
from scb.config import Settings

SHORT = "Ugh, nothing works and I'm so annoyed right now"
LONG = " ".join(["I have been trying to fix this deployment all afternoon and every attempt fails"] * 8)
N = 300


def instant(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}]})


def run(client: TestClient, text: str) -> list[float]:
    body = {"model": "auto", "messages": [{"role": "user", "content": text + " mail me at a@b.co"}]}
    headers = {"Authorization": "Bearer my-key"}  # BYOK path: no demo rate limit
    for _ in range(20):  # warm-up
        client.post("/v1/chat/completions", json=body, headers=headers)
    return [
        float(client.post("/v1/chat/completions", json=body, headers=headers).headers["X-SCb-Overhead-Ms"])
        for _ in range(N)
    ]


def pct(xs: list[float], p: float) -> float:
    return statistics.quantiles(xs, n=100)[int(p) - 1]


if __name__ == "__main__":
    settings = Settings(upstream_base_url="https://mock.invalid/v1", upstream_api_key=None, models=["m"])
    with TestClient(create_app(settings, transport=httpx.MockTransport(instant))) as client:
        print(f"{platform.processor() or platform.machine()} | Python {platform.python_version()} | 1 ONNX thread")
        for label, text in (("short message (9 words)", SHORT), ("long message (~120 words)", LONG)):
            xs = run(client, text)
            print(
                f"{label:26s} overhead p50 {pct(xs, 50):5.1f} ms   p95 {pct(xs, 95):5.1f} ms   p99 {pct(xs, 99):5.1f} ms"
            )

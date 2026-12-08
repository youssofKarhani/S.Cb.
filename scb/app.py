"""The wrapper: an OpenAI-compatible endpoint in front of any OpenAI-compatible LLM.

Per request: analyze the latest user message locally -> add a tone hint (optional) ->
redact PII/secrets -> forward upstream (falling back to the next model on 429) ->
report everything it did in `X-SCb-*` response headers. Nothing is written to disk.
"""

import json
import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter as PCounter, Histogram, generate_latest
from starlette.background import BackgroundTask

from scb import __version__
from scb.analyzers import Analyzer, EmotionAnalyzer
from scb.config import Settings
from scb.pii import redact_messages
from scb.state import SessionStore

log = logging.getLogger("scb")
DEMO_PAGE = Path(__file__).parent / "demo" / "index.html"
HINT_PREFIX = "Context from a local analysis of the user's recent messages (do not mention it unless asked): "


def _error(status: int, message: str, code: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": "scb_error", "code": code}}, status, headers=headers)


def _client_ip(request: Request) -> str:
    if ip := request.headers.get("x-real-ip"):
        return ip.strip()
    if fwd := request.headers.get("x-forwarded-for"):
        return fwd.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


class DemoLimiter:
    """Guards the owner's key: N requests per IP per hour and M per UTC day overall."""

    def __init__(self, per_ip_hour: int, per_day: int):
        self.per_ip_hour, self.per_day = per_ip_hour, per_day
        self._ip: dict[str, deque] = defaultdict(deque)
        self._day, self._day_count = None, 0

    def check(self, ip: str) -> tuple[str, int] | None:
        """Return (scope, retry_after_s) if the request is over a limit, else record it."""
        now = time.time()
        today = datetime.now(UTC).date()
        if today != self._day:
            self._day, self._day_count = today, 0
        if self._day_count >= self.per_day:
            tomorrow = datetime.combine(today, datetime.min.time(), UTC).timestamp() + 86400
            return "global", int(tomorrow - now) + 1
        hits = self._ip[ip]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= self.per_ip_hour:
            return "ip", int(3600 - (now - hits[0])) + 1
        hits.append(now)
        self._day_count += 1
        return None


def create_app(
    settings: Settings | None = None,
    analyzers: list[Analyzer] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings()
    analyzers = analyzers if analyzers is not None else [EmotionAnalyzer()]
    store = SessionStore(settings.session_ttl_s, settings.max_sessions, settings.history_size)
    limiter = DemoLimiter(settings.demo_requests_per_ip_per_hour, settings.demo_requests_per_day)

    registry = CollectorRegistry()
    m_requests = PCounter("scb_requests_total", "Chat requests", ["mode", "status"], registry=registry)
    m_latency = Histogram("scb_request_seconds", "End-to-end request latency", ["mode"], registry=registry)
    m_overhead = Histogram(
        "scb_overhead_seconds",
        "Time the wrapper adds before forwarding (analysis + redaction)",
        buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25),
        registry=registry,
    )
    m_analyzer = Histogram(
        "scb_analyzer_seconds",
        "Analyzer latency",
        ["analyzer"],
        buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1),
        registry=registry,
    )
    m_redactions = PCounter("scb_redactions_total", "Redacted items", ["kind"], registry=registry)
    m_fallbacks = PCounter("scb_fallbacks_total", "Rate-limited models skipped", registry=registry)
    m_upstream_errors = PCounter("scb_upstream_errors_total", "Upstream failures", ["reason"], registry=registry)
    m_limited = PCounter("scb_demo_rate_limited_total", "Demo requests refused", ["scope"], registry=registry)
    m_adapted = PCounter("scb_adapted_total", "Requests given a tone hint", ["label"], registry=registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.client = httpx.AsyncClient(
            base_url=settings.upstream_base_url,
            timeout=settings.upstream_timeout_s,
            transport=transport,
            headers={"User-Agent": f"scb-wrapper/{__version__}"},
        )
        yield
        await app.state.client.aclose()

    app = FastAPI(title="S.Cb. wrapper", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id", "Retry-After", "X-SCb-*"],
    )
    app.state.settings, app.state.store, app.state.registry = settings, store, registry

    @app.get("/", include_in_schema=False)
    async def demo():
        return FileResponse(DEMO_PAGE, media_type="text/html")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": __version__, "analyzers": [a.name for a in analyzers]}

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request):
        if settings.metrics_token and request.headers.get("authorization") != f"Bearer {settings.metrics_token}":
            return _error(401, "metrics token required", "unauthorized")
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/models")
    async def models():
        ids = ["auto", *settings.models]
        return {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "scb"} for m in ids]}

    @app.delete("/v1/sessions/{session_id}")
    async def forget_session(session_id: str):
        """Drop everything the wrapper remembers about a session (it is in memory only)."""
        return {"forgotten": store.forget(session_id)}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        started = time.perf_counter()
        request_id = uuid.uuid4().hex
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "request body must be JSON", "invalid_json")
        messages = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(messages, list) or not messages:
            return _error(400, "`messages` must be a non-empty list", "invalid_messages")

        # Who pays: the caller's own provider key (BYOK), or the owner's key with demo limits.
        auth = request.headers.get("authorization", "")
        caller_key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        mode = "byok" if caller_key and caller_key != "demo" else "demo"
        requested = body.get("model") or "auto"
        if mode == "demo":
            if not settings.upstream_api_key:
                return _error(401, "no demo key configured; send your own provider key as a Bearer token", "no_key")
            if requested != "auto" and requested not in settings.models:
                return _error(400, f"the demo supports: auto, {', '.join(settings.models)}", "model_not_allowed")
            if sum(len(_text_of(m)) for m in messages if isinstance(m, dict)) > settings.demo_max_input_chars:
                return _error(400, f"demo input is limited to {settings.demo_max_input_chars} characters", "too_long")
            if limited := limiter.check(_client_ip(request)):
                scope, retry = limited
                m_limited.labels(scope).inc()
                return _error(
                    429,
                    f"demo limit reached ({scope}); try later or bring your own key",
                    "demo_limit",
                    {"Retry-After": str(retry), "X-Request-Id": request_id},
                )
            cap = settings.demo_max_tokens
            asked = body.pop("max_tokens", None) or body.get("max_completion_tokens") or cap
            body["max_completion_tokens"] = min(int(asked), cap)
        upstream_key = caller_key if mode == "byok" else settings.upstream_api_key

        # 1) Local analysis of the latest user message (opt out with X-SCb-Analysis: off).
        analysis_on = request.headers.get("x-scb-analysis", "on").lower() != "off"
        adapt_on = request.headers.get("x-scb-adapt", "on").lower() != "off"
        session_id = (request.headers.get("x-scb-session") or "")[:128] or None
        results, hints, adapted = {}, [], []
        if analysis_on:
            last_user = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user"), None)
            text = _text_of(last_user) if last_user else ""
            if text.strip():
                for analyzer in analyzers:
                    history = store.history(session_id, analyzer.name) if session_id else []
                    t = time.perf_counter()
                    result = analyzer.analyze(text, history)
                    m_analyzer.labels(analyzer.name).observe(time.perf_counter() - t)
                    if session_id:
                        store.append(session_id, analyzer.name, result)
                    results[analyzer.name] = result.public()
                    if adapt_on and result.hint:
                        hints.append(result.hint)
                        adapted.append(f"{analyzer.name}:{result.label}")
                        m_adapted.labels(result.label).inc()

        # 2) Redact PII/secrets from everything that leaves for the provider.
        messages, redactions = redact_messages([m for m in messages if isinstance(m, dict)])
        for kind, n in redactions.items():
            m_redactions.labels(kind).inc(n)

        # 3) Tone hint, inserted after the caller's own system messages.
        if hints:
            at = next((i for i, m in enumerate(messages) if m.get("role") != "system"), len(messages))
            messages.insert(at, {"role": "system", "content": HINT_PREFIX + " ".join(hints)})
        body["messages"] = messages
        overhead = time.perf_counter() - started
        m_overhead.observe(overhead)

        # 4) Forward, falling back to the next model when one is rate-limited.
        chain = settings.models if requested == "auto" else [requested]
        stream = bool(body.get("stream"))
        response, model_used, fell_back = None, None, False
        for i, model in enumerate(chain):
            attempt = dict(body, model=model)
            if requested == "auto" and settings.upstream_is_groq and model.startswith("openai/gpt-oss"):
                attempt.setdefault("reasoning_effort", "low")
                if "reasoning_format" not in attempt:
                    attempt.setdefault("include_reasoning", False)
            req = request.app.state.client.build_request(
                "POST", "chat/completions", json=attempt, headers={"Authorization": f"Bearer {upstream_key}"}
            )
            try:
                response = await request.app.state.client.send(req, stream=True)
            except httpx.HTTPError as exc:
                m_upstream_errors.labels(type(exc).__name__).inc()
                m_requests.labels(mode, "502").inc()
                log.warning(json.dumps({"request_id": request_id, "event": "upstream_unreachable", "error": str(exc)}))
                return _error(
                    502,
                    "the upstream provider could not be reached",
                    "upstream_unreachable",
                    {"X-Request-Id": request_id},
                )
            model_used = model
            if response.status_code == 429 and i < len(chain) - 1:
                await response.aclose()
                m_fallbacks.inc()
                fell_back = True
                continue
            break

        meta = {
            "request_id": request_id,
            "mode": mode,
            "analysis": results if analysis_on else None,
            "adapted": adapted,
            "redactions": dict(redactions),
            "model": model_used,
            "fallback": fell_back,
            "overhead_ms": round(overhead * 1000, 2),
        }
        headers = {
            "X-Request-Id": request_id,
            "X-SCb-Mode": mode,
            "X-SCb-Analysis-Result": json.dumps(results, separators=(",", ":")) if analysis_on else "off",
            "X-SCb-Adapted": ",".join(adapted) or "none",
            "X-SCb-Redactions": str(sum(redactions.values())),
            "X-SCb-Model": model_used or "",
            "X-SCb-Fallback": str(fell_back).lower(),
            "X-SCb-Overhead-Ms": f"{overhead * 1000:.2f}",
        }

        def finish(status: int) -> None:
            m_requests.labels(mode, str(status)).inc()
            m_latency.labels(mode).observe(time.perf_counter() - started)
            log.info(
                json.dumps(
                    {
                        **{k: v for k, v in meta.items() if k != "analysis"},
                        "status": status,
                        "labels": {k: v["label"] for k, v in results.items()},
                        "total_ms": round((time.perf_counter() - started) * 1000, 1),
                    }
                )
            )

        if response.status_code != 200:
            content = await response.aread()
            await response.aclose()
            if response.status_code >= 500:
                m_upstream_errors.labels(f"http_{response.status_code}").inc()
            finish(response.status_code)
            passthrough = {k: v for k, v in response.headers.items() if k.lower() == "retry-after"}
            return Response(
                content,
                response.status_code,
                headers={**headers, **passthrough},
                media_type=response.headers.get("content-type", "application/json"),
            )

        if stream:

            async def relay():
                try:
                    # aiter_bytes (not aiter_raw): decoded, since Content-Encoding is not forwarded
                    async for chunk in response.aiter_bytes():
                        yield chunk
                finally:
                    finish(200)

            return StreamingResponse(
                relay(),
                headers=headers,
                background=BackgroundTask(response.aclose),
                media_type=response.headers.get("content-type", "text/event-stream"),
            )

        data = json.loads(await response.aread())
        await response.aclose()
        data["scb"] = meta
        finish(200)
        return JSONResponse(data, headers=headers)

    return app

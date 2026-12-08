"""Settings, read from the environment (and `.env` for local runs)."""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class Settings:
    # Upstream provider. Any OpenAI-compatible API works; Groq is the default.
    upstream_base_url: str = field(
        default_factory=lambda: os.getenv("UPSTREAM_BASE_URL", "https://api.groq.com/openai/v1")
    )
    # Owner key, used only for the rate-limited demo path (callers can bring their own key).
    upstream_api_key: str | None = field(default_factory=lambda: os.getenv("GROQ_API_KEY"))
    # Models tried in order for `model: "auto"`; the next one is used when one is rate-limited.
    models: list[str] = field(
        default_factory=lambda: [
            m.strip() for m in os.getenv("SCB_MODELS", "openai/gpt-oss-120b,openai/gpt-oss-20b").split(",") if m.strip()
        ]
    )
    upstream_timeout_s: float = 60.0

    # Session memory (in-process only, never persisted).
    session_ttl_s: int = field(default_factory=lambda: _int("SCB_SESSION_TTL_S", 1800))
    max_sessions: int = field(default_factory=lambda: _int("SCB_MAX_SESSIONS", 10_000))
    history_size: int = 4  # previous messages feeding the rolling emotional state

    # Demo path guards (requests that use the owner's key).
    demo_requests_per_ip_per_hour: int = field(default_factory=lambda: _int("SCB_DEMO_PER_IP_HOUR", 20))
    demo_requests_per_day: int = field(default_factory=lambda: _int("SCB_DEMO_PER_DAY", 300))
    demo_max_tokens: int = field(default_factory=lambda: _int("SCB_DEMO_MAX_TOKENS", 500))
    demo_max_input_chars: int = field(default_factory=lambda: _int("SCB_DEMO_MAX_CHARS", 6000))

    # If set, /metrics requires `Authorization: Bearer <token>`.
    metrics_token: str | None = field(default_factory=lambda: os.getenv("SCB_METRICS_TOKEN"))

    @property
    def upstream_is_groq(self) -> bool:
        return "groq.com" in self.upstream_base_url

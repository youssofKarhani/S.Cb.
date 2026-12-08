"""Regex-based PII and secret redaction, applied before anything leaves for the provider.

Deliberately simple and transparent: it catches common, well-structured identifiers
(emails, phone numbers, IBANs, card numbers, API keys/tokens). It does NOT detect names,
addresses or free-text personal details; see the README's limitations section.
"""

import re
from collections import Counter

_SECRET = re.compile(
    r"\b(?:sk|gsk|pk|rk)[-_][A-Za-z0-9_-]{16,}"  # OpenAI/Groq/Stripe-style keys
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS access key id
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"  # GitHub tokens
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"  # Slack tokens
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"  # JWT
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/-]{20,}=*"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,4})?\b")
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_PHONE = re.compile(r"(?<![\w+])(?:\+|00)?\d[\d ().-]{6,18}\d(?!\w)")


def _luhn(number: str) -> bool:
    digits = [int(d) for d in number if d.isdigit()]
    checksum = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d *= 2
            d -= 9 if d > 9 else 0
        checksum += d
    return checksum % 10 == 0


def redact(text: str) -> tuple[str, Counter]:
    """Return the redacted text and a count of what was replaced, by kind."""
    counts: Counter = Counter()

    def sub(pattern, kind, text, check=None):
        def repl(m):
            if check and not check(m.group(0)):
                return m.group(0)
            counts[kind] += 1
            return f"[{kind}]"

        return pattern.sub(repl, text)

    text = sub(_SECRET, "SECRET", text)
    text = sub(_EMAIL, "EMAIL", text)
    text = sub(_IBAN, "IBAN", text)
    text = sub(_CARD, "CARD", text, check=_luhn)
    text = sub(
        _PHONE,
        "PHONE",
        text,
        # 9–15 digits, and either written with a + / 00 prefix or with separators
        # (so plain numbers such as order ids or timestamps are left alone).
        check=lambda s: (
            9 <= sum(c.isdigit() for c in s) <= 15 and (s.startswith(("+", "00")) or any(c in s for c in " ().-"))
        ),
    )
    return text, counts


def redact_messages(messages: list[dict]) -> tuple[list[dict], Counter]:
    """Redact the text content of every message (string or OpenAI content-parts form)."""
    total: Counter = Counter()
    out = []
    for msg in messages:
        msg = dict(msg)
        content = msg.get("content")
        if isinstance(content, str):
            msg["content"], c = redact(content)
            total += c
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    part = dict(part)
                    part["text"], c = redact(part["text"])
                    total += c
                parts.append(part)
            msg["content"] = parts
        out.append(msg)
    return out, total

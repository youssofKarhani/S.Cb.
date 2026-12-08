import pytest

from scb.pii import redact, redact_messages


@pytest.mark.parametrize(
    "text,kind",
    [
        ("mail me at jane.doe+work@example.co.uk please", "EMAIL"),
        ("call +49 151 23456789 tonight", "PHONE"),
        ("my number is (030) 1234-5678", "PHONE"),
        ("IBAN DE89 3704 0044 0532 0130 00", "IBAN"),
        ("IBAN DE89370400440532013000", "IBAN"),
        ("card 4111 1111 1111 1111 exp 12/29", "CARD"),
        ("key gsk_abcDEF1234567890abcdef0123", "SECRET"),
        ("aws AKIAIOSFODNN7EXAMPLE", "SECRET"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "SECRET"),
    ],
)
def test_redacts(text, kind):
    out, counts = redact(text)
    assert counts[kind] == 1, (out, counts)
    assert f"[{kind}]" in out


@pytest.mark.parametrize(
    "text",
    [
        "the meeting is on 2026-12-08 at 14:30",
        "order 123456 shipped",
        "version 3.13.1 and port 8000",
        "4111 1111 1111 1112 is not a valid card",  # fails the Luhn check
        "I feel 100% fine, scored 98765432 points",  # long plain number, no separators
    ],
)
def test_leaves_ordinary_numbers_alone(text):
    out, counts = redact(text)
    assert out == text and not counts


def test_redacts_all_messages_and_content_parts():
    messages = [
        {"role": "system", "content": "owner: admin@example.com"},
        {"role": "user", "content": [{"type": "text", "text": "I'm bob@example.com"}, {"type": "image_url"}]},
    ]
    out, counts = redact_messages(messages)
    assert counts["EMAIL"] == 2
    assert out[0]["content"] == "owner: [EMAIL]"
    assert out[1]["content"][0]["text"] == "I'm [EMAIL]"
    assert out[1]["content"][1] == {"type": "image_url"}
    assert messages[0]["content"] == "owner: admin@example.com"  # input is not mutated

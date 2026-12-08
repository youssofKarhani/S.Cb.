import json

import httpx

from tests.conftest import STREAM_BYTES, chat


def test_pii_is_redacted_before_it_reaches_the_provider(make_client, upstream):
    r = chat(make_client(), "email me at jane@example.com or call +49 151 23456789")
    assert r.status_code == 200
    sent = upstream.last["body"]["messages"][-1]["content"]
    assert "jane@example.com" not in sent and "[EMAIL]" in sent and "[PHONE]" in sent
    assert r.headers["X-SCb-Redactions"] == "2"
    assert r.json()["scb"]["redactions"] == {"EMAIL": 1, "PHONE": 1}


def test_angry_message_is_analyzed_and_tone_hint_added(make_client, upstream):
    client = make_client()
    payload = {
        "model": "auto",
        "messages": [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "this is stupid, I hate it, nothing works"},
        ],
    }
    r = client.post("/v1/chat/completions", json=payload)
    assert r.status_code == 200
    analysis = json.loads(r.headers["X-SCb-Analysis-Result"])
    assert analysis["emotion"]["label"] == "anger"
    assert r.headers["X-SCb-Adapted"] == "emotion:anger"
    sent = upstream.last["body"]["messages"]
    assert [m["role"] for m in sent] == ["system", "system", "user"]  # hint goes after the caller's system prompt
    assert "frustrated" in sent[1]["content"]


def test_analysis_off_is_a_plain_proxy(make_client, upstream):
    r = chat(make_client(), "this is stupid, I hate it", headers={"X-SCb-Analysis": "off"})
    assert r.headers["X-SCb-Analysis-Result"] == "off"
    assert r.headers["X-SCb-Adapted"] == "none"
    assert [m["role"] for m in upstream.last["body"]["messages"]] == ["user"]


def test_adapt_off_still_reports_analysis(make_client, upstream):
    r = chat(make_client(), "this is stupid, I hate it", headers={"X-SCb-Adapt": "off"})
    assert json.loads(r.headers["X-SCb-Analysis-Result"])["emotion"]["label"] == "anger"
    assert r.headers["X-SCb-Adapted"] == "none"
    assert len(upstream.last["body"]["messages"]) == 1


def test_falls_back_to_next_model_on_429(make_client, upstream):
    upstream.status_for["model-a"] = 429
    r = chat(make_client(), "hi")
    assert r.status_code == 200
    assert r.headers["X-SCb-Model"] == "model-b" and r.headers["X-SCb-Fallback"] == "true"
    assert [q["body"]["model"] for q in upstream.requests] == ["model-a", "model-b"]


def test_all_models_rate_limited_passes_429_through(make_client, upstream):
    upstream.status_for.update({"model-a": 429, "model-b": 429})
    r = chat(make_client(), "hi")
    assert r.status_code == 429 and r.headers["retry-after"] == "7"


def test_explicit_model_is_not_swapped(make_client, upstream):
    upstream.status_for["model-a"] = 429
    r = chat(make_client(), "hi", model="model-a")
    assert r.status_code == 429 and len(upstream.requests) == 1


def test_streaming_is_passed_through_unchanged(make_client):
    r = chat(make_client(), "hello there", stream=True)
    assert r.status_code == 200
    assert r.content == STREAM_BYTES
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "X-SCb-Analysis-Result" in r.headers


def test_demo_rate_limit_per_ip(make_client):
    client = make_client(demo_requests_per_ip_per_hour=2)
    assert [chat(client, "hi").status_code for _ in range(3)] == [200, 200, 429]
    r = chat(client, "hi")
    assert r.json()["error"]["code"] == "demo_limit" and int(r.headers["Retry-After"]) > 0


def test_demo_global_daily_cap(make_client):
    client = make_client(demo_requests_per_day=1)
    assert chat(client, "hi", headers={"X-Real-IP": "1.1.1.1"}).status_code == 200
    assert chat(client, "hi", headers={"X-Real-IP": "2.2.2.2"}).status_code == 429


def test_bring_your_own_key_is_forwarded_and_not_rate_limited(make_client, upstream):
    client = make_client(demo_requests_per_ip_per_hour=1)
    for _ in range(3):
        r = chat(client, "hi", headers={"Authorization": "Bearer my-own-key"})
        assert r.status_code == 200 and r.headers["X-SCb-Mode"] == "byok"
    assert upstream.last["auth"] == "Bearer my-own-key"


def test_demo_uses_owner_key_and_caps_tokens(make_client, upstream):
    chat(make_client(demo_max_tokens=300), "hi", max_tokens=5000)
    sent = upstream.last
    assert sent["auth"] == "Bearer owner-key"
    assert sent["body"]["max_completion_tokens"] == 300 and "max_tokens" not in sent["body"]


def test_demo_rejects_other_models_and_long_input(make_client):
    client = make_client(demo_max_input_chars=10)
    assert chat(client, "hi", model="gpt-5").json()["error"]["code"] == "model_not_allowed"
    assert chat(client, "x" * 11).json()["error"]["code"] == "too_long"


def test_no_owner_key_requires_byok(make_client):
    r = chat(make_client(upstream_api_key=None), "hi")
    assert r.status_code == 401 and r.json()["error"]["code"] == "no_key"


def test_upstream_unreachable_returns_502(make_client, upstream):
    upstream.raise_error = httpx.ConnectError("down")
    r = chat(make_client(), "hi")
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unreachable"


def test_session_history_and_forget(make_client):
    client = make_client()
    h = {"X-SCb-Session": "abc"}
    chat(client, "I am happy", headers=h)
    r = chat(client, "I am really happy", headers=h)
    assert json.loads(r.headers["X-SCb-Analysis-Result"])["emotion"]["history_used"] == 1
    assert client.delete("/v1/sessions/abc").json() == {"forgotten": True}
    r = chat(client, "I am happy", headers=h)
    assert json.loads(r.headers["X-SCb-Analysis-Result"])["emotion"]["history_used"] == 0


def test_gpt_oss_reasoning_params_only_for_auto(make_client, upstream):
    client = make_client(upstream_base_url="https://api.groq.com/openai/v1", models=["openai/gpt-oss-120b"])
    chat(client, "hi")
    assert upstream.last["body"]["reasoning_effort"] == "low"
    chat(client, "hi", headers={"Authorization": "Bearer mine"}, model="openai/gpt-oss-120b")
    assert "reasoning_effort" not in upstream.last["body"]


def test_metrics_health_models_and_demo_page(make_client):
    client = make_client()
    chat(client, "hello")
    assert "scb_requests_total" in client.get("/metrics").text
    assert client.get("/healthz").json()["analyzers"] == ["emotion"]
    assert [m["id"] for m in client.get("/v1/models").json()["data"]] == ["auto", "model-a", "model-b"]
    assert client.get("/").headers["content-type"].startswith("text/html")


def test_metrics_token(make_client):
    client = make_client(metrics_token="s3cret")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_bad_requests(make_client):
    client = make_client()
    assert client.post("/v1/chat/completions", content=b"nope").status_code == 400
    assert client.post("/v1/chat/completions", json={"messages": []}).status_code == 400

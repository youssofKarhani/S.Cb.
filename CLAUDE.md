# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

S.Cb. is a privacy-first, **OpenAI-compatible wrapper** (FastAPI) that sits in front of any OpenAI-compatible LLM:
- it runs local "analyzers" on the latest user message (the reference one is a 6-class bidirectional-GRU emotion model on ONNX Runtime);
- it adds a tone hint as a system message;
- it regex-redacts PII and secrets;
- it forwards upstream (Groq by default) with 429 fallback;
- it reports everything in `X-SCb-*` headers.

It is stateless (no DB) and deployed on Railway as one container that also serves a demo page. Python 3.13, `uv`.

## Commands

```bash
uv sync                                  # installs deps + the scb package (editable) + dev tools
uv run pytest                            # full suite; offline (upstream mocked via httpx.MockTransport)
uv run pytest tests/test_app.py::test_falls_back_to_next_model_on_429   # single test
uv run ruff check . && uv run ruff format .
uv run main.py                           # serves on $PORT (default 8000); needs GROQ_API_KEY for the demo path
uv run examples/mock_upstream.py         # fake provider on :8001 (use UPSTREAM_BASE_URL=http://127.0.0.1:8001/v1)
uv run examples/benchmark.py             # wrapper overhead p50/p95/p99
uv export --format requirements-txt --no-emit-project --no-dev --output-file requirements.txt   # after dep changes
```

`.claude/launch.json` has `scb` (real upstream) and `scb-mock` (mock upstream + wrapper) preview configs.

## Architecture

`main.py` → `uvicorn scb.app:create_app` (factory). `create_app(settings, analyzers, transport)` builds everything. Tests inject `Settings(...)`, analyzers, and an `httpx.MockTransport`.

Request flow in `scb/app.py` `chat()`:
1. **Mode.** A Bearer key that is not `demo` means BYOK (forwarded as-is, no limits). Otherwise demo mode: the owner key from `GROQ_API_KEY`, `DemoLimiter` per-IP/hour + global/day caps, `max_completion_tokens` clamp, input-char cap, and only `auto` or the configured models.
2. **Analyzers** run on the last user message unless `X-SCb-Analysis: off`. Per-session history comes from `SessionStore` (`scb/state.py`: in-memory OrderedDict, TTL + LRU cap, keyed by the `X-SCb-Session` header; no header means no history).
3. **Redaction.** `scb/pii.redact_messages` covers all messages, including content-parts form.
4. **Tone hint.** Hints are inserted as a system message after the caller's leading system messages, unless `X-SCb-Adapt: off`.
5. **Forwarding.** `model: "auto"` walks `settings.models`, moving to the next one only on 429. Only when the wrapper chose the model on Groq do gpt-oss models get `reasoning_effort: low` and `include_reasoning: false`. Responses are streamed with `aiter_bytes()`, not `aiter_raw()`, because Content-Encoding is not forwarded. Non-stream JSON gets an extra `scb` metadata field; all responses get the `X-SCb-*` headers.

`scb/analyzers.py`:
- The `Analyzer` protocol is `name` + `analyze(text, history) -> Analysis(label, scores, hint, extra)`.
- `EmotionAnalyzer` tokenizes with a reimplementation of the Keras Tokenizer (`assets/emotion_tokenizer.json`; parity-verified, so there's no keras dependency).
- It pre-pads with zeros to `len(words) + PAD_STEPS(128)`, capped at 500. The model was trained with 500-step pre-padding; 128 zero steps reproduce the 500-step output (verified, see the comment and tests). Don't lower `PAD_STEPS` without re-verifying.
- The ONNX graph has dynamic sequence length; it was re-exported from the original Keras `my_model.h5`, which is still in git history.

`scb/state.rolling_state` is the original S.Cb. weighting (frequency, neutral and recency multipliers, 0.9 decay), generalised to 0–4 previous items. With exactly 4 it matches the original (tested). Labels: message threshold 0.5, session-mood threshold 0.65.

**Emotion order** `[anger, sadness, fear, joy, surprise, love]` is a fixed contract between the model output, `EMOTIONS`, and the demo page.

`scb/demo/index.html` is a self-contained page (vanilla JS, no build). The guide's system prompt lives in the page. The page uses non-streaming calls and renders `data.scb`. Each page load starts a new session.

Privacy invariants (see `docs/adr-001-ai-act-scope.md`), which must hold for any change:
- never store or log message content;
- emotion results go only to the caller (no cross-user or admin views);
- keep the opt-out headers working.

`jupyter/` holds the original training notebooks (not runtime; excluded from ruff). `GEMINI.md` is stale (describes the old Discord bot).

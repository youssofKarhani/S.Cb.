# S.Cb. — make any LLM emotion-aware, privately

S.Cb. is a small **OpenAI-compatible wrapper** that sits in front of any LLM. For every message it:

1. **reads the user's mood locally**, using a bidirectional-GRU emotion model running in-process on CPU (ONNX);
2. **adapts the model's tone**, adding a short system hint when the conversation's mood is clear (frustrated → concise and calm, anxious → reassuring, …);
3. **redacts personal data** (emails, phone numbers, IBANs, card numbers, API keys) before anything leaves for the provider;
4. **forwards** the request, falling back to a second model when the first is rate-limited;
5. **reports every decision** in `X-SCb-*` response headers. Nothing is stored.

Any app that speaks the OpenAI API can use it by changing one line: the `base_url`.

**▶ Live demo: [scb-production-d0f60573.up.railway.app](https://scb-production-d0f60573.up.railway.app)** — a model connected through the wrapper explains how it works, while a panel shows live what the wrapper did with each message.

```python
from openai import OpenAI

client = OpenAI(base_url="https://scb-production-d0f60573.up.railway.app/v1", api_key="demo")  # or your Groq key
client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "nothing works, I'm so annoyed"}])
```

## Why

Most LLM apps ignore *how* the person is doing, and most "emotion AI" ignores privacy. S.Cb. shows both can be had cheaply. The analysis is local and transparent, the user can switch it off, and the provider only ever sees a redacted prompt. It's also a **template**: the emotion model is just the first *analyzer*, and you can plug in your own (toxicity, urgency, topic, …) with a few lines of Python.

## How it works

```mermaid
flowchart LR
    C[Any OpenAI client<br/>SDK · chat UI · demo page] -->|POST /v1/chat/completions| W
    subgraph W[S.Cb. wrapper · one small container]
        A[Analyzers<br/>emotion GRU, ONNX, CPU] --> S[Rolling mood<br/>last 4 msgs, RAM only, 30 min TTL]
        S --> H[Tone hint<br/>system message]
        H --> R[PII / secret redaction]
    end
    R -->|redacted prompt| P[LLM provider<br/>Groq gpt-oss-120b → 20b on 429]
    P --> W
    W -->|reply + X-SCb-* headers| C
```

| Header | Meaning |
|---|---|
| `X-SCb-Analysis-Result` | JSON per analyzer: session mood label + scores, this message's label + scores, history used |
| `X-SCb-Adapted` | which analyzer changed the prompt (e.g. `emotion:anger`), or `none` |
| `X-SCb-Redactions` | number of items redacted before forwarding |
| `X-SCb-Model` / `X-SCb-Fallback` | model that answered, and whether a rate-limited one was skipped |
| `X-SCb-Overhead-Ms` | time the wrapper added before forwarding |
| `X-Request-Id` | correlates with the wrapper's logs |

Request headers: `X-SCb-Session` (keeps a rolling mood across calls), `X-SCb-Analysis: off` (plain proxy), `X-SCb-Adapt: off` (analyze, but never touch the prompt).

## Design decisions

- **Stateless and private by design.** Message content is never written anywhere. The rolling mood is 4 score vectors per session, held in memory with a 30-minute idle TTL, and deletable immediately via `DELETE /v1/sessions/{id}`. A restart forgets everything, on purpose.
- **Bring your own key.** A caller's `Authorization: Bearer <provider key>` is forwarded and never stored. Without one (`api_key="demo"`), the owner's key is used under strict guards: per-IP and global daily request caps, a max-token clamp, an input-size cap, and only the configured models. That's what keeps a public demo at roughly $0.
- **Fallback, not retries.** On HTTP 429 the next model in `SCB_MODELS` is tried at once. Other errors are passed through unchanged with the wrapper's headers, and an unreachable provider returns `502`.
- **Streaming pass-through.** `stream: true` responses are relayed chunk by chunk. All decisions are made before the upstream call, so the headers are already final when streaming starts.
- **EU AI Act / GDPR.** The AI Act's "emotion recognition" covers inference from *biometric* data; S.Cb. reads text only. It's still built as if the strictest reading applied: self-use only (no way to view anyone else's mood), transparency headers, opt-out, data minimisation. See [ADR 001](docs/adr-001-ai-act-scope.md).

## Measured results

| What | Result |
|---|---|
| Wrapper overhead in production (Railway, 0.5 vCPU, short message) | **5.7–8.3 ms** (5 live requests) |
| Wrapper overhead on a laptop, short message (benchmark script) | p50 22 ms · p95 23 ms |
| Wrapper overhead on a laptop, ~120-word message | p50 39 ms · p95 41 ms |
| ONNX export vs. original Keras model | max probability difference < 1e-3 (golden tests) |
| Padding to *words + 128* instead of 500 steps | 1606/1606 labels identical, max diff 2.7e-4, **~3.5× faster** for short messages |
| Tokenizer reimplementation vs. Keras | 3008/3008 sequences identical. Drops TensorFlow and keras-preprocessing from runtime: 7 runtime dependencies, ~150 MB RAM |

Overhead is the wrapper's own cost before forwarding (analysis + redaction), not the LLM's latency. The production figure is the `X-SCb-Overhead-Ms` header from live requests. The laptop figures come from `uv run examples/benchmark.py` (mocked instant upstream, 300 requests, one ONNX thread, Windows), which is noticeably slower than the Linux server.

The emotion model is a bidirectional GRU (128 units, frozen 300-d embeddings) trained on the 6-class English *emotion* dataset (anger, sadness, fear, joy, surprise, love). It reached ~93% accuracy on the held-out split during training ([notebook](jupyter/Model_2_training.ipynb)). That split was also used for validation, so treat the number as optimistic.

## Use it as a template

```python
from scb.analyzers import Analysis, EmotionAnalyzer
from scb.app import create_app

class ShoutingAnalyzer:
    name = "shouting"
    def analyze(self, text, history) -> Analysis:
        caps = sum(c.isupper() for c in text) / max(1, sum(c.isalpha() for c in text))
        return Analysis(label="shouting" if caps > 0.6 else "calm", scores={"shouting": caps},
                        hint="The user is typing in all caps; keep it calm and short." if caps > 0.6 else None)

app = create_app(analyzers=[EmotionAnalyzer(), ShoutingAnalyzer()])
```

The full version is in [examples/custom_analyzer.py](examples/custom_analyzer.py). Analyzer results appear in `X-SCb-Analysis-Result`, and their hints are given to the model.

## Run it

```bash
uv sync
uv run pytest                                   # 56 tests, no network or API key needed
uv run examples/mock_upstream.py &              # optional: fake provider that echoes what it received
UPSTREAM_BASE_URL=http://127.0.0.1:8001/v1 GROQ_API_KEY=mock SCB_MODELS=mock-a uv run main.py
# open http://localhost:8000 for the demo; or with a real key:
GROQ_API_KEY=gsk_... uv run main.py
uv run --with openai examples/quickstart.py
```

| Env var | Default | |
|---|---|---|
| `GROQ_API_KEY` | none | owner key for the demo path; without it, callers must bring their own key |
| `UPSTREAM_BASE_URL` | `https://api.groq.com/openai/v1` | any OpenAI-compatible provider |
| `SCB_MODELS` | `openai/gpt-oss-120b,openai/gpt-oss-20b` | fallback order for `model: "auto"` |
| `SCB_DEMO_PER_IP_HOUR` / `SCB_DEMO_PER_DAY` | 20 / 300 | demo request caps |
| `SCB_DEMO_MAX_TOKENS` / `SCB_DEMO_MAX_CHARS` | 500 / 6000 | demo output and input caps |
| `SCB_METRICS_TOKEN` | none | if set, `/metrics` requires it as a Bearer token |

Endpoints: `POST /v1/chat/completions`, `GET /v1/models`, `DELETE /v1/sessions/{id}`, `GET /healthz`, `GET /metrics` (Prometheus: latency, overhead, analyzer time, fallbacks, redactions, rate-limit hits), `GET /` (demo), `GET /docs` (OpenAPI).

Deploys as a single small container (e.g. Railway: `Procfile` → `python main.py`, which binds `$PORT`). No database, no volume.

## Limitations

- The emotion model was trained on short English sentences. Sarcasm, other languages, code and long technical text confuse it. It's a mood signal, not a diagnosis.
- Redaction is pattern-based. It misses names, addresses and free-text personal details, and can't catch secrets in unusual formats.
- Rate limits and session memory are per process. Running several replicas would need a shared store such as Redis.
- Only the OpenAI-style `chat/completions` API is wrapped. Tools that speak only Anthropic's API (or others) can't point at it yet.

**Next:** OpenTelemetry traces, an evaluation set of real chat-style messages (to measure the domain gap), and a confidence-based cascade that hands uncertain messages to an LLM classifier.

## History

S.Cb. began as a Discord chatbot pairing GPT-3 with this GRU emotion model and a MySQL history. In 2026 it was rebuilt as a provider-agnostic wrapper. The model was converted from Keras 2 to ONNX (outputs verified), the TensorFlow runtime was dropped, the weighting algorithm was fixed (it crashed for users with fewer than 4 messages), and the Discord and database layers were removed in favour of a stateless design.

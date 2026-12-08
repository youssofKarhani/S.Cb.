"""A fake OpenAI-compatible provider that replies with exactly what it received.

Useful to try S.Cb. without any API key, and to *see* what reaches the provider
after the wrapper is done (redacted text, injected tone hint).

    uv run examples/mock_upstream.py                      # listens on :8001
    UPSTREAM_BASE_URL=http://127.0.0.1:8001/v1 GROQ_API_KEY=mock uv run main.py
"""

import json
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()


def describe(body: dict) -> str:
    msgs = body.get("messages", [])
    last = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
    hints = [m["content"] for m in msgs if m.get("role") == "system" and "local analysis" in str(m.get("content"))]
    lines = [
        f"(mock model `{body.get('model')}`) This is what reached the provider:",
        f"- your last message: **{last}**",
        f"- tone hint: {hints[0].split(': ', 1)[-1] if hints else 'none'}",
        f"- {len(msgs)} messages in total",
    ]
    return "\n".join(lines)


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    text = describe(body)
    if body.get("stream"):

        def events():
            for word in text.split(" "):
                chunk = {"choices": [{"index": 0, "delta": {"content": word + " "}}]}
                yield f"data: {json.dumps(chunk)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")
    return JSONResponse(
        {
            "id": "mock-1",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
    )


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001, log_level="warning")

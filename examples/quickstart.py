"""Use S.Cb. from the official OpenAI SDK: only the base_url changes.

    uv run --with openai examples/quickstart.py                         # local wrapper
    SCB_URL=https://<your-deployment>/v1 uv run --with openai examples/quickstart.py

api_key: "demo" uses the wrapper's rate-limited demo key; pass your own provider
(e.g. Groq) key instead to use your own quota.
"""

import json
import os

from openai import OpenAI

client = OpenAI(base_url=os.getenv("SCB_URL", "http://localhost:8000/v1"), api_key=os.getenv("SCB_KEY", "demo"))

raw = client.chat.completions.with_raw_response.create(
    model="auto",
    messages=[
        {
            "role": "user",
            "content": "I've been stuck on this bug for hours and I'm losing my mind. "
            "My email is dev@example.com if you need it.",
        }
    ],
    extra_headers={"X-SCb-Session": "quickstart-demo"},  # optional: keeps a rolling mood across calls
)
reply = raw.parse()

print("Reply:", reply.choices[0].message.content, "\n")
print("What the wrapper did:")
for name in ("X-SCb-Analysis-Result", "X-SCb-Adapted", "X-SCb-Redactions", "X-SCb-Model", "X-SCb-Overhead-Ms"):
    value = raw.headers.get(name)
    if name == "X-SCb-Analysis-Result" and value not in (None, "off"):
        value = json.dumps(json.loads(value)["emotion"]["message_scores"])
    print(f"  {name}: {value}")

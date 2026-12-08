"""S.Cb. as a template: add your own analyzer next to the emotion model.

An analyzer is any object with a `name` and an `analyze(text, history) -> Analysis` method.
Its result appears in the `X-SCb-Analysis-Result` header, and its `hint` (if any) is given
to the LLM as a system message. This one flags messages typed in ALL CAPS.

    uv run examples/custom_analyzer.py        # serves on :8000 with both analyzers
"""

import uvicorn

from scb.analyzers import Analysis, EmotionAnalyzer
from scb.app import create_app


class ShoutingAnalyzer:
    name = "shouting"

    def analyze(self, text: str, history: list[Analysis]) -> Analysis:
        letters = [c for c in text if c.isalpha()]
        caps = sum(c.isupper() for c in letters) / len(letters) if letters else 0.0
        bangs = min(text.count("!") / 3, 1.0)
        score = round(0.8 * caps + 0.2 * bangs, 3)
        # Escalate only if the user has been shouting for a while (history is oldest-first).
        streak = sum(h.label == "shouting" for h in history[-2:])
        shouting = score > 0.6
        return Analysis(
            label="shouting" if shouting else "calm",
            scores={"shouting": score},
            hint=(
                "The user is typing in all caps. Keep your reply calm, short and to the point."
                + (
                    " They have been doing this for several messages; gently check if they're okay."
                    if streak >= 2
                    else ""
                )
            )
            if shouting
            else None,
            extra={"streak": streak},
        )


if __name__ == "__main__":
    app = create_app(analyzers=[EmotionAnalyzer(), ShoutingAnalyzer()])
    uvicorn.run(app, host="127.0.0.1", port=8000)

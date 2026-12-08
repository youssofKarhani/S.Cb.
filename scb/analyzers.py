"""Analyzers: local models that look at each user message before it reaches the LLM.

An analyzer returns an `Analysis`. Its optional `hint` is added to the conversation as a
system message, so the LLM can adapt its tone. Write your own by implementing `Analyzer`
(see examples/custom_analyzer.py) and passing it to `create_app(analyzers=[...])`.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort

from scb.state import EMOTIONS, rolling_state

ASSETS = Path(__file__).parent / "assets"


@dataclass
class Analysis:
    label: str
    scores: dict[str, float]
    hint: str | None = None  # optional system-prompt hint for the LLM
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        """What the wrapper reports back to the caller (rounded, JSON-safe)."""
        return {
            "label": self.label,
            "scores": {k: round(float(v), 3) for k, v in self.scores.items()},
            **self.extra,
        }


class Analyzer(Protocol):
    name: str

    def analyze(self, text: str, history: list[Analysis]) -> Analysis:
        """`history` holds this analyzer's previous results for the session, oldest first."""
        ...


class EmotionAnalyzer:
    """Bidirectional-GRU emotion classifier (6 classes), run with ONNX Runtime on CPU.

    Trained on short English sentences (the "emotion" dataset). The per-message prediction
    is combined with the last few messages into a rolling emotional state, and the state
    decides the tone hint.
    """

    name = "emotion"
    MAXLEN = 500
    # The model was trained on sequences pre-padded with zeros to 500 steps. The GRU's state
    # settles while it reads that padding, so `words + 128` zero steps give the same result
    # as the full 500 (max prob. difference 2.7e-4, 1606/1606 labels identical in our check).
    # Latency is linear in steps, so a short message runs ~3.5x faster (e.g. 144 vs 500 steps:
    # 21 ms vs 72 ms on one laptop core). The ONNX graph accepts any length.
    PAD_STEPS = 128
    MESSAGE_THRESHOLD = 0.5
    STATE_THRESHOLD = 0.65
    HINTS = {
        "anger": "The user seems frustrated. Acknowledge it briefly, stay calm, and be concise and concrete.",
        "sadness": "The user seems down. Be warm and supportive without being dramatic.",
        "fear": "The user seems anxious. Be reassuring and give clear, simple next steps.",
        "joy": "The user seems in a good mood. Match their positive energy.",
        "surprise": "The user seems surprised. Briefly clarify what happened before going further.",
        "love": "The user is expressing warmth. Respond kindly.",
    }

    def __init__(self, model_path: Path | None = None, tokenizer_path: Path | None = None):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_path or ASSETS / "emotion_gru.onnx"),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._input = self._session.get_inputs()[0].name
        tok = json.loads((tokenizer_path or ASSETS / "emotion_tokenizer.json").read_text("utf-8"))
        self._lower = tok["lower"]
        self._split = tok["split"]
        self._table = str.maketrans(tok["filters"], tok["split"] * len(tok["filters"]))
        self._word_index: dict[str, int] = tok["word_index"]

    def _encode(self, text: str, length: int | None = None) -> np.ndarray:
        """Keras Tokenizer.texts_to_sequences + pad_sequences (pre-pad, pre-truncate)."""
        if self._lower:
            text = text.lower()
        ids = [self._word_index[w] for w in text.translate(self._table).split(self._split) if w in self._word_index]
        ids = ids[-self.MAXLEN :]
        length = length or min(self.MAXLEN, len(ids) + self.PAD_STEPS)
        out = np.zeros((1, length), dtype=np.float32)
        if ids:
            out[0, -len(ids) :] = ids
        return out

    def predict(self, text: str) -> list[float]:
        return self._session.run(None, {self._input: self._encode(text)})[0][0].tolist()

    def _label(self, scores: list[float], threshold: float) -> str:
        i = int(np.argmax(scores))
        return EMOTIONS[i] if scores[i] > threshold else "neutral"

    def analyze(self, text: str, history: list[Analysis]) -> Analysis:
        current = self.predict(text)
        message_label = self._label(current, self.MESSAGE_THRESHOLD)
        previous = history[::-1]  # most recent first
        state = rolling_state(
            current,
            [[h.extra["message_scores"][e] for e in EMOTIONS] for h in previous],
            [message_label] + [h.extra["message_label"] for h in previous],
        )
        state_label = self._label(state, self.STATE_THRESHOLD)
        return Analysis(
            label=state_label,
            scores=dict(zip(EMOTIONS, state)),
            hint=self.HINTS.get(state_label),
            extra={
                "message_label": message_label,
                "message_scores": {e: round(float(s), 4) for e, s in zip(EMOTIONS, current)},
                "history_used": len(previous),
            },
        )

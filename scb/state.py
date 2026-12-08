"""Rolling emotional state and the in-memory, time-limited session store."""

import time
from collections import OrderedDict, deque
from threading import Lock

EMOTIONS = ["anger", "sadness", "fear", "joy", "surprise", "love"]


def rolling_state(current: list[float], previous: list[list[float]], labels: list[str]) -> list[float]:
    """Weighted average of the current scores and up to 4 previous ones.

    `previous` is most-recent-first; `labels` is [current_label, *previous_labels].
    Same rules as the original S.Cb. algorithm (frequency, neutral and recency
    multipliers, 0.9 decay per step), generalised so it also works with fewer than
    4 previous messages. With exactly 4 it gives the same numbers as the original.
    """
    n = 1 + len(previous)
    neutral = labels.count("neutral")
    out = []
    for i, emotion in enumerate(EMOTIONS):
        weight = 1.0
        count = labels.count(emotion)
        if count == 3:
            weight *= 1.1
        elif count == 2:
            weight *= 1.05
        elif count == 0:
            weight *= 0.9
        if neutral >= 4:
            weight *= 1.4
        elif neutral == 3:
            weight *= 1.25
        elif neutral == 2:
            weight *= 1.1
        if len(labels) > 1 and labels[0] == emotion and labels[1] == emotion:
            weight *= 1.2
        if labels[0] == emotion:
            weight *= 1.1
        series = [current[i]] + [p[i] for p in previous]
        out.append(sum(x * weight * 0.9**k for k, x in enumerate(series)) / n)
    return out


class SessionStore:
    """Per-session analyzer history, kept only in memory and dropped after `ttl_s` idle."""

    def __init__(self, ttl_s: int, max_sessions: int, history_size: int):
        self.ttl_s = ttl_s
        self.max_sessions = max_sessions
        self.history_size = history_size
        self._data: OrderedDict[str, tuple[float, dict[str, deque]]] = OrderedDict()
        self._lock = Lock()

    def _evict(self, now: float) -> None:
        while self._data:
            sid, (seen, _) = next(iter(self._data.items()))
            if now - seen > self.ttl_s or len(self._data) > self.max_sessions:
                self._data.pop(sid)
            else:
                break

    def history(self, session_id: str, analyzer: str) -> list:
        with self._lock:
            self._evict(time.monotonic())
            entry = self._data.get(session_id)
            return list(entry[1].get(analyzer, ())) if entry else []

    def append(self, session_id: str, analyzer: str, item) -> None:
        with self._lock:
            now = time.monotonic()
            _, per_analyzer = self._data.pop(session_id, (now, {}))
            per_analyzer.setdefault(analyzer, deque(maxlen=self.history_size)).append(item)
            self._data[session_id] = (now, per_analyzer)
            self._evict(now)

    def forget(self, session_id: str) -> bool:
        with self._lock:
            return self._data.pop(session_id, None) is not None

    def __len__(self) -> int:
        return len(self._data)

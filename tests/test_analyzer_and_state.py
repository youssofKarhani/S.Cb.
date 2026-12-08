import pytest

from scb.state import EMOTIONS, SessionStore, rolling_state

# Scores recorded from the original Keras model (my_model.h5) before the ONNX conversion.
GOLDEN = {
    "I am so happy today, this is amazing!": [0.003, 0.002, 0.003, 0.979, 0.011, 0.003],
    "I miss her so much, I feel empty": [0.0, 0.995, 0.003, 0.001, 0.001, 0.0],
    "I hate this, it makes me furious": [0.904, 0.01, 0.055, 0.019, 0.008, 0.003],
    "I'm scared of what might happen tomorrow": [0.023, 0.006, 0.938, 0.018, 0.015, 0.001],
}


@pytest.mark.parametrize("text,expected", GOLDEN.items())
def test_onnx_matches_original_keras_model(emotion, text, expected):
    assert emotion.predict(text) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize("text", [*GOLDEN, "ok", "", "word " * 450, "Ugh, nothing works and I'm so annoyed"])
def test_short_padding_matches_full_500_step_padding(emotion, text):
    run = emotion._session.run
    full = run(None, {emotion._input: emotion._encode(text, length=500)})[0][0]
    short = run(None, {emotion._input: emotion._encode(text)})[0][0]
    assert short == pytest.approx(full, abs=1e-3)
    assert short.argmax() == full.argmax()


def test_tokenizer_ignores_punctuation_case_and_unknown_words(emotion):
    assert (emotion._encode("I FEEL... great!!") == emotion._encode("i feel great")).all()
    assert not emotion._encode("zzqxw blorf").any()


def _original_algorithm(current, previous, labels):
    """The pre-refactor S.Cb. weighting, which only worked with exactly 4 previous rows."""
    out = []
    for i, e in enumerate(EMOTIONS):
        x = [current[i]] + [p[i] for p in previous]
        w1 = 1
        c = labels.count(e)
        w1 *= 1.1 if c == 3 else 1.05 if c == 2 else 0.9 if c == 0 else 1
        n = labels.count("neutral")
        w1 *= 1.4 if n >= 4 else 1.25 if n == 3 else 1.1 if n == 2 else 1
        if labels[0] == e and labels[1] == e:
            w1 *= 1.2
        if labels[0] == e:
            w1 *= 1.1
        w = [w1 * 0.9**k for k in range(5)]
        out.append(sum(a * b for a, b in zip(x, w)) / 5)
    return out


def test_rolling_state_matches_original_with_full_history():
    current = [0.7, 0.1, 0.05, 0.1, 0.03, 0.02]
    previous = [
        [0.6, 0.2, 0.1, 0.05, 0.03, 0.02],
        [0.1, 0.1, 0.1, 0.6, 0.05, 0.05],
        [0.2, 0.5, 0.1, 0.1, 0.05, 0.05],
        [0.3, 0.2, 0.2, 0.2, 0.05, 0.05],
    ]
    labels = ["anger", "anger", "joy", "sadness", "neutral"]
    assert rolling_state(current, previous, labels) == pytest.approx(_original_algorithm(current, previous, labels))


@pytest.mark.parametrize("n_previous", [0, 1, 2, 3])
def test_rolling_state_works_with_short_history(n_previous):
    """The original crashed with IndexError for every user with fewer than 4 messages."""
    current = [0.8, 0.05, 0.05, 0.05, 0.03, 0.02]
    state = rolling_state(current, [current] * n_previous, ["anger"] * (1 + n_previous))
    assert len(state) == 6
    assert max(range(6), key=state.__getitem__) == 0


def test_history_changes_the_state(emotion):
    calm = emotion.analyze("thank you, that is lovely and kind", [])
    angry_alone = emotion.analyze("this is stupid and I hate it", [])
    angry_after_calm = emotion.analyze("this is stupid and I hate it", [calm, calm, calm])
    assert angry_after_calm.extra["history_used"] == 3
    assert angry_after_calm.scores["anger"] < angry_alone.scores["anger"]


def test_session_store_keeps_last_n_and_forgets():
    store = SessionStore(ttl_s=60, max_sessions=10, history_size=2)
    for i in range(3):
        store.append("s1", "emotion", i)
    assert store.history("s1", "emotion") == [1, 2]
    assert store.forget("s1") is True
    assert store.history("s1", "emotion") == []


def test_session_store_expires_idle_sessions_and_caps_size():
    store = SessionStore(ttl_s=0, max_sessions=10, history_size=4)
    store.append("old", "emotion", 1)
    assert store.history("old", "emotion") == []
    capped = SessionStore(ttl_s=60, max_sessions=2, history_size=4)
    for sid in ("a", "b", "c"):
        capped.append(sid, "emotion", 1)
    assert len(capped) == 2 and capped.history("a", "emotion") == []

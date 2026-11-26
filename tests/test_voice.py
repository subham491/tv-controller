"""Voice recognition, tested with a computer-made voice and noise: no microphone needed."""
import numpy as np
import pytest

import voice


def tone(seconds, pitch, loudness=0.2):
    t = np.arange(int(seconds * voice.RATE)) / voice.RATE
    return (loudness * np.sin(2 * np.pi * pitch * t)).astype(np.float32)


def silence(seconds):
    rng = np.random.default_rng(0)
    return (0.0005 * rng.standard_normal(int(seconds * voice.RATE))).astype(np.float32)


def test_speech_only_drops_the_silence():
    clip = np.concatenate([silence(2), tone(1, 200), silence(2)])
    kept = len(voice.speech_only(clip)) / voice.RATE
    assert 0.9 < kept < 1.1
    assert len(voice.speech_only(silence(3))) == 0


def test_best_match_names_the_closest_voice_or_nobody():
    a = np.array([1, 0, 0], dtype=np.float32)
    b = np.array([0, 1, 0], dtype=np.float32)
    voices = {"subham": a, "guest": b}
    near_a = np.array([0.9, 0.1, 0.42], dtype=np.float32)
    near_a /= np.linalg.norm(near_a)
    assert voice.best_match(near_a, voices)[0] == "subham"
    stranger = np.array([0, 0, 1], dtype=np.float32)
    assert voice.best_match(stranger, voices) == (None, 0.0)
    assert voice.best_match(a, {}) == (None, 0.0)


def test_enroll_refuses_silence_and_bad_names(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "VOICES", str(tmp_path))
    with pytest.raises(ValueError, match="speech"):
        voice.enroll("subham", silence(20))
    with pytest.raises(ValueError, match="simple name"):
        voice.enroll("../evil", tone(20, 200))
    assert list(tmp_path.iterdir()) == []


def test_who_ignores_silence(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "VOICES", str(tmp_path))
    assert voice.who(silence(4)) is None

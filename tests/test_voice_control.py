"""Voice control against the mock TV. The voice and speech models are faked: no microphone needed."""
import numpy as np
import pytest

import voice
import voice_control
from conftest import wait_for

OWNER_PRINT = np.array([1, 0, 0], dtype=np.float32)
STRANGER_PRINT = np.array([0, 1, 0], dtype=np.float32)
CLIP = np.zeros(voice.RATE, dtype=np.float32)  # 1 s; its content is irrelevant with fakes


@pytest.mark.parametrize("heard, command", [
    ("TV mute", "mute"),
    ("TV, volume up.", "vol+"),
    ("TV volume down 3", "vol-" + " 3"),
    ("TV volume up five", "vol+ 5"),
    ("TV volume of 3.", "vol+ 3"),  # heard this way in the live test
    ("T.V. pause", "pause"),
    ("TV pass", "pause"),
    ("Hey TV, open YouTube", "youtube"),
    ("Samsung, volume down", "vol-"),
    # mishearings from the owner's own recordings
    ("Samsung Volume Town.", "vol-"),
    ("Samsung volume up tree.", "vol+ 3"),
    ("Samsung paused.", "pause"),
    ("Samsung Mule", "mute"),
    ("Samsung quitter", "vol-"),
    ("Samsung quite a", "vol-"),
    ("Samsung Bars.", "pause"),
    ("Samsung boss", "pause"),
    ("TV Open Netflix", "netflix"),
    ("TV open Apple TV", "appletv"),
    ("TV go home", "home"),
    ("TV turn off", "off"),
    ("TV turn the volume up", "vol+"),
    ("TV up", "up"),
    # not addressed to the TV, or no command in it
    ("Go back and play the next one.", None),
    ("mute", None),
    ("What time is the meeting tomorrow?", None),
    ("TV hello there", None),
    ("", None),
])
def test_parse_command(heard, command):
    assert voice_control.parse_command(heard) == command


def speak(monkeypatch, voiceprint, text):
    """Fake the two models: the clip 'sounds like' voiceprint and 'says' text."""
    monkeypatch.setattr(voice, "embed", lambda samples: voiceprint)
    monkeypatch.setattr(voice_control, "transcribe", lambda samples: text)


def test_owner_voice_controls_the_tv(tv, mock, monkeypatch):
    speak(monkeypatch, OWNER_PRINT, "TV volume up 3")
    line = voice_control.handle(CLIP, tv, "Subham", OWNER_PRINT)
    assert "-> vol+ x3" in line
    assert wait_for(lambda: mock.volume == 23)


def test_commands_said_without_a_pause_all_run(tv, mock, monkeypatch):
    # heard exactly like this in the live test: three commands, one sentence
    speak(monkeypatch, OWNER_PRINT, "Samsung mute, Samsung volume up 3, Samsung pause.")
    line = voice_control.handle(CLIP, tv, "Subham", OWNER_PRINT)
    assert wait_for(lambda: mock.keys == ["KEY_MUTE"] + ["KEY_VOLUP"] * 3 + ["KEY_PAUSE"]), line


def test_other_voices_are_ignored_and_never_transcribed(tv, mock, monkeypatch):
    speak(monkeypatch, STRANGER_PRINT, "TV volume up 3")

    def no_transcribing(samples):
        raise AssertionError("a stranger's words must not be turned into text")
    monkeypatch.setattr(voice_control, "transcribe", no_transcribing)
    line = voice_control.handle(CLIP, tv, "Subham", OWNER_PRINT)
    assert "not Subham" in line
    assert mock.keys == [] and mock.prompts == 0  # never even connected to the TV


def test_owner_talking_normally_does_nothing(tv, mock, monkeypatch):
    speak(monkeypatch, OWNER_PRINT, "Go back and play the next one.")
    line = voice_control.handle(CLIP, tv, "Subham", OWNER_PRINT)
    assert "not a TV command" in line
    assert mock.keys == [] and mock.prompts == 0

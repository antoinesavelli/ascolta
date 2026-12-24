"""The transcribe stage with Whisper faked: who is on which channel, one track for a mixed recording, and a
model that is pinned and never downloaded. `test_stereo.py` and `test_end_to_end.py` run the real model."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from conftest import load, write_stereo

from ascolta import calls, transcribe

SECOND = 16000


@pytest.fixture
def whisper(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every sound becomes one segment whose text is its pitch; returns how the model was loaded."""
    import faster_whisper

    loaded: dict[str, Any] = {}

    class FakeWhisper:
        def __init__(self, name: str, **kwargs: Any) -> None:
            loaded.update(kwargs, name=name)

        def detect_language(self, audio: np.ndarray) -> tuple[str, float, list[tuple[str, float]]]:
            return "en", 0.99, [("en", 0.99)]

        def transcribe(self, piece: np.ndarray, **kwargs: Any) -> tuple[list[Any], None]:
            hz = int(np.abs(np.fft.rfft(piece)).argmax() * SECOND / len(piece))
            seg = SimpleNamespace(
                start=0.0, end=1.0, text=f"{hz} Hz", no_speech_prob=0.0, avg_logprob=0.0
            )
            return [seg], None

    def chunks(audio: np.ndarray) -> list[tuple[int, int]]:
        loud = np.flatnonzero(np.abs(audio) > 0.05)
        return [(int(loud[0]), int(loud[-1]) + 1)] if len(loud) else []

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisper)
    monkeypatch.setattr(transcribe, "chunks", chunks)
    return loaded


def tone(hz: int, start: int) -> np.ndarray:
    """A second of a tone after `start` seconds of silence."""
    wave = 0.4 * np.sin(2 * np.pi * hz * np.arange(SECOND) / SECOND)
    return np.concatenate([np.zeros(start * SECOND), wave]).astype(np.float32)


def transcribed(call) -> list[tuple[str, str]]:
    transcribe.run(call)
    return [(s["speaker"], s["text"]) for s in load(call / "segments.json")["segments"]]


def test_left_is_me_and_right_is_the_other_person(data, whisper) -> None:
    call = calls.new_call("tester", consent=True)
    write_stereo(call / "audio.wav", tone(300, 0), tone(800, 2))
    assert transcribed(call) == [("me", "300 Hz"), ("remote", "800 Hz")]


def test_a_mixed_recording_is_one_track_said_once(data, whisper, capsys) -> None:
    call = calls.new_call("tester", consent=True)
    write_stereo(call / "audio.wav", tone(300, 0), tone(300, 0))
    calls.update_run(call, source="/somewhere/interview.wav")
    assert transcribed(call) == [("me", "300 Hz"), ("remote", "300 Hz")]
    assert (
        "process --mixed" in capsys.readouterr().err
    )  # an imported stereo file says how to fix it
    calls.update_run(call, mixed=True)
    assert transcribed(call) == [("unknown", "300 Hz")]
    assert "process --mixed" not in capsys.readouterr().err


def test_a_recorded_call_gets_no_import_notice(data, whisper, capsys) -> None:
    call = calls.new_call("tester", consent=True)
    write_stereo(call / "audio.wav", tone(300, 0), tone(800, 2))
    transcribe.run(call)
    assert "--mixed" not in capsys.readouterr().err


def test_the_model_is_pinned_and_never_downloaded(data, whisper) -> None:
    call = calls.new_call("tester", consent=True)
    write_stereo(call / "audio.wav", tone(300, 0), tone(800, 2))
    transcribe.run(call)
    pinned = calls.load_models()["transcriber"]
    assert whisper["local_files_only"] is True
    assert (whisper["name"], whisper["revision"]) == (pinned["name"], pinned["revision"])

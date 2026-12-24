"""Unit tests for the helpers and guards the pipeline tests reach only through the GPU, Ollama or PipeWire."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from conftest import fake_call, load, segment

from ascolta import ollama, record, summarize, transcribe
from ascolta.calls import StageError, load_models

POINT = {"text": "They agreed on a date.", "ts": "00:04", "quote": "we can do it on Tuesday then"}
ITEM = {"owner": "remote", **POINT}


# summarize.validate


def test_validate_keeps_summary_and_action_items_only() -> None:
    content = json.dumps({"summary": [POINT], "action_items": [ITEM], "extra": 1})
    assert summarize.validate(content) == {"summary": [POINT], "action_items": [ITEM]}


def test_validate_accepts_no_action_items() -> None:
    assert (
        summarize.validate(json.dumps({"summary": [POINT], "action_items": []}))["action_items"]
        == []
    )


def test_validate_rejects_invalid_json() -> None:
    with pytest.raises(StageError, match="invalid JSON"):
        summarize.validate('{"summary": [')


@pytest.mark.parametrize(
    ("result", "key"),
    [
        ({"action_items": []}, "summary"),
        ({"summary": [POINT]}, "action_items"),
        ({"summary": POINT, "action_items": []}, "summary"),
        ({"summary": ["a point"], "action_items": []}, "summary"),
        (
            {"summary": [{k: v for k, v in POINT.items() if k != "quote"}], "action_items": []},
            "summary",
        ),
        ({"summary": [POINT], "action_items": [POINT]}, "action_items"),
        (
            {"summary": [POINT], "action_items": [{k: v for k, v in ITEM.items() if k != "ts"}]},
            "action_items",
        ),
    ],
)
def test_validate_rejects_a_missing_field(result: dict, key: str) -> None:
    with pytest.raises(StageError, match=f"summarizer's {key} is missing required fields"):
        summarize.validate(json.dumps(result))


# summarize.run guards


@pytest.fixture
def summarizer(data: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Fakes Ollama: `reply` is what chat returns (tests change it), `calls` counts the chat calls."""
    fake = {
        "calls": 0,
        "reply": {
            "message": {"content": json.dumps({"summary": [POINT], "action_items": []})},
            "done_reason": "stop",
            "prompt_eval_count": 100,
        },
    }

    def chat(name, messages, options, **kwargs):
        assert options["num_ctx"] == NUM_CTX
        fake["calls"] += 1
        return fake["reply"]

    monkeypatch.setattr(ollama, "check_pin", lambda name, digest: None)
    monkeypatch.setattr(ollama, "chat", chat)
    return fake


NUM_CTX = load_models()["summarizer"]["num_ctx"]


def test_summarize_writes_the_validated_summary(data: Path, summarizer: dict) -> None:
    call = short_call(data)
    meta = summarize.run(call)
    assert summarizer["calls"] == 1
    assert load(call / "summary.json") == {"summary": [POINT], "action_items": []}
    assert meta["counts"] == {"points": 1, "action items": 0, "prompt tokens": 100}


def test_too_long_a_transcript_stops_before_any_chat(data: Path, summarizer: dict) -> None:
    words = "word " * (int(summarize.MAX_PROMPT_SHARE * NUM_CTX) * summarize.CHARS_PER_TOKEN // 5)
    call = fake_call(data, [segment(4.0, words)])
    with pytest.raises(StageError, match="transcript too long") as err:
        summarize.run(call)
    assert summarizer["calls"] == 0 and "word" not in str(err.value)
    assert not (call / "summary.json").exists()


def test_a_transcript_just_under_the_limit_reaches_the_model(data: Path, summarizer: dict) -> None:
    words = "word " * (
        int(summarize.MAX_PROMPT_SHARE * NUM_CTX) * summarize.CHARS_PER_TOKEN // 5
        - 200
        - len(json.dumps(summarize.SCHEMA)) // 5
    )
    summarize.run(fake_call(data, [segment(4.0, words)]))
    assert summarizer["calls"] == 1


def short_call(data: Path) -> Path:
    return fake_call(data, [segment(4.0, "we can do it on Tuesday then")])


def test_a_reply_cut_off_at_num_predict_is_refused(data: Path, summarizer: dict) -> None:
    summarizer["reply"]["done_reason"] = "length"
    call = short_call(data)
    with pytest.raises(StageError, match="cut off at num_predict"):
        summarize.run(call)
    assert not (call / "summary.json").exists()


@pytest.mark.parametrize(
    ("tokens", "refused"),
    [
        (math.ceil(summarize.TRUNCATED_SHARE * NUM_CTX), True),
        (NUM_CTX, True),
        (math.ceil(summarize.TRUNCATED_SHARE * NUM_CTX) - 1, False),
    ],
)
def test_a_prompt_that_filled_the_context_is_refused(
    data: Path, summarizer: dict, tokens: int, refused: bool
) -> None:
    summarizer["reply"]["prompt_eval_count"] = tokens
    call = short_call(data)
    if refused:
        with pytest.raises(StageError, match="may be truncated"):
            summarize.run(call)
    else:
        summarize.run(call)
    assert (call / "summary.json").exists() is not refused


# transcribe.chunk_flags and choose_language


@pytest.mark.parametrize(
    ("lang_prob", "runner_up", "mass", "flags"),
    [
        (transcribe.LOW_LANGUAGE, transcribe.MIXED - 1e-6, transcribe.OTHER_LANGUAGE, []),
        (0.99, 0.01, transcribe.OTHER_LANGUAGE - 1e-6, ["other language"]),
        (transcribe.LOW_LANGUAGE, transcribe.MIXED, 0.99, ["mixed"]),
        (transcribe.LOW_LANGUAGE - 1e-6, 0.01, 0.99, ["low language confidence"]),
        (0.4, 0.35, 0.1, ["other language", "mixed", "low language confidence"]),
    ],
)
def test_chunk_flags_thresholds(
    lang_prob: float, runner_up: float, mass: float, flags: list[str]
) -> None:
    assert transcribe.chunk_flags(lang_prob, runner_up, mass) == flags


class FakeWhisper:
    def __init__(self, probs: list[tuple[str, float]]) -> None:
        self.probs = probs

    def detect_language(self, audio: np.ndarray) -> tuple[str, float, list[tuple[str, float]]]:
        return self.probs[0][0], self.probs[0][1], self.probs


def test_choose_language_renormalizes_over_en_fr_es() -> None:
    model = FakeWhisper([("de", 0.4), ("fr", 0.3), ("en", 0.2), ("es", 0.1)])
    lang, prob, runner_up, mass = transcribe.choose_language(model, np.zeros(16000, np.float32))
    assert lang == "fr"
    assert prob == pytest.approx(0.5) and runner_up == pytest.approx(1 / 3)
    assert mass == pytest.approx(0.6)


def test_choose_language_with_no_en_fr_es_mass_is_flagged() -> None:
    model = FakeWhisper([("de", 0.7), ("it", 0.3)])
    lang, prob, runner_up, mass = transcribe.choose_language(model, np.zeros(16000, np.float32))
    assert lang in transcribe.LANGS and mass == 0
    assert prob == pytest.approx(1 / 3) and runner_up == pytest.approx(1 / 3)
    assert transcribe.chunk_flags(prob, runner_up, mass) == [
        "other language",
        "mixed",
        "low language confidence",
    ]


# record.LevelWatch


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(record, "notify", sent.append)
    return sent


def tenth(left: int, right: int) -> np.ndarray:
    """0.1 s of stereo s16 at a constant level per channel."""
    frames = record.RATE // 10
    return np.tile(np.array([left, right], dtype=np.int16), (frames, 1))


def feed(watch: record.LevelWatch, seconds: float, left: int, right: int) -> None:
    for _ in range(round(seconds * 10)):
        watch.feed(tenth(left, right))


def test_digital_silence_alerts_once_per_episode_and_rearms(notes: list[str]) -> None:
    watch, loud = record.LevelWatch(), 1000
    feed(watch, 4.8, 0, loud)
    assert notes == []
    feed(watch, 2, 0, loud)
    assert notes == ["mic (left) is muted or unlinked (5 s of digital silence)"]
    feed(watch, 10, 0, loud)
    assert len(notes) == 1
    feed(watch, 0.1, loud, loud)
    feed(watch, 4.8, 0, loud)
    assert len(notes) == 1
    feed(watch, 0.5, 0, loud)
    assert notes == ["mic (left) is muted or unlinked (5 s of digital silence)"] * 2


def test_quiet_but_not_zero_alerts_after_three_minutes(notes: list[str]) -> None:
    watch, loud, hiss = record.LevelWatch(), 1000, record.PEAK_FLOOR - 1
    feed(watch, record.QUIET_S - 1, loud, hiss)
    assert notes == []
    feed(watch, 2, loud, hiss)
    assert notes == ["call (right) has been silent for 3 minutes"]


def test_sound_on_one_channel_does_not_reset_the_other(notes: list[str]) -> None:
    watch = record.LevelWatch()
    for i in range(60):
        watch.feed(tenth(0, 1000 if i % 2 else 0))
    assert notes == ["mic (left) is muted or unlinked (5 s of digital silence)"]


def test_a_call_that_has_not_made_a_sound_yet_is_not_called_unlinked(notes: list[str]) -> None:
    watch, loud = record.LevelWatch(), 1000
    feed(watch, 60, loud, 0)  # before the other person joins
    assert notes == []
    feed(watch, 1, loud, loud)
    feed(watch, 6, loud, 0)
    assert notes == ["call (right) is muted or unlinked (5 s of digital silence)"]


def test_a_call_that_never_makes_a_sound_is_flagged_after_three_minutes(notes: list[str]) -> None:
    watch = record.LevelWatch()
    feed(watch, record.QUIET_S + 1, 1000, 0)
    assert notes == ["call (right) has been silent for 3 minutes"]


# record.live_recording


def test_no_pid_file_means_no_recording() -> None:
    assert not record.pid_file().exists()
    assert record.live_recording() is None


@pytest.fixture
def fake_pw_record():
    """A real process whose command line starts with pw-record (it is `sleep`), so no PipeWire is needed."""
    proc = subprocess.Popen(["pw-record", "30"], executable=shutil.which("sleep"))
    yield proc
    proc.kill()
    proc.wait()


def test_a_running_pw_record_is_the_live_recording(fake_pw_record: subprocess.Popen) -> None:
    pid = fake_pw_record.pid
    record.pid_file().write_text(f"{pid} {record._start_time(pid)}\n")
    assert record.live_recording() == pid
    assert record.pid_file().exists()


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads Linux /proc")
def test_a_stop_mark_leaves_the_recording_live(fake_pw_record: subprocess.Popen) -> None:
    """Between `ascolta stop` and pw-record's exit the PID file carries the mark; it is not stale."""
    pid = fake_pw_record.pid
    record.pid_file().write_text(f"{pid} {record._start_time(pid)}\n{record.STOP_MARK}\n")
    assert record.live_recording() == pid


def test_a_reused_pid_is_stale(
    fake_pw_record: subprocess.Popen, capsys: pytest.CaptureFixture[str]
) -> None:
    record.pid_file().write_text(f"{fake_pw_record.pid} 1\n")
    assert record.live_recording() is None
    assert not record.pid_file().exists()
    assert "removed a stale recording PID file" in capsys.readouterr().err


def test_a_pid_that_is_not_pw_record_is_stale(capsys: pytest.CaptureFixture[str]) -> None:
    pid = os.getpid()
    record.pid_file().write_text(f"{pid} {record._start_time(pid)}\n")
    assert record.live_recording() is None
    assert not record.pid_file().exists()
    assert "removed a stale recording PID file" in capsys.readouterr().err

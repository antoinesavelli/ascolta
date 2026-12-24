"""translate.todo / relabel_all / needs_gpu: one rule for which segments go to the translator."""

from __future__ import annotations

from pathlib import Path

from conftest import segment

from ascolta import translate
from ascolta.calls import new_call, write_json

FRENCH_AS_EN = "Je suis très content de vous voir et merci pour tout"


def call_with(segments: list[dict]) -> Path:
    call = new_call("tester", consent=True)
    write_json(call / "segments.json", {"duration_s": 20, "segments": segments})
    return call


def test_all_english_needs_nothing() -> None:
    segments = [segment(0, "Hello there."), segment(5, "How are you today?")]
    assert translate.todo(segments) == []
    assert translate.needs_gpu(call_with(segments)) is False


def test_french_segment_is_listed() -> None:
    segments = [segment(0, "Hello there."), segment(5, "Bonjour", lang="fr")]
    assert translate.todo(segments) == [1]
    assert translate.needs_gpu(call_with(segments)) is True


def test_low_probability_english_segment_is_listed() -> None:
    segments = [segment(0, "Hello there."), segment(5, "Maybe.", lang_prob=0.5)]
    assert translate.todo(segments) == [1]
    assert translate.needs_gpu(call_with(segments)) is True


def test_relabelled_segment_is_listed_by_needs_gpu_and_run_s_todo() -> None:
    segments = [segment(0, "Hello there."), segment(5, FRENCH_AS_EN)]
    assert translate.todo(segments) == []  # not yet relabelled
    assert translate.needs_gpu(call_with(segments)) is True
    translate.relabel_all(segments)
    assert segments[1]["lang"] == "fr"
    assert segments[1]["flags"] == ["language relabelled"]
    assert translate.todo(segments) == [1]


def test_needs_gpu_does_not_modify_segments_json() -> None:
    call = call_with([segment(0, FRENCH_AS_EN)])
    before = (call / "segments.json").read_bytes()
    assert translate.needs_gpu(call) is True
    assert (call / "segments.json").read_bytes() == before

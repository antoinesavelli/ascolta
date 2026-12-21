"""transcribe.chunks: a short span joins its closer neighbour only across a short gap."""

from __future__ import annotations

import numpy as np
import pytest
from faster_whisper import vad

from ascolta import transcribe
from ascolta.transcribe import SR


def run_chunks(
    monkeypatch: pytest.MonkeyPatch, spans_s: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """chunks() over fixed VAD spans given in seconds; the result back in seconds."""
    spans = [{"start": round(a * SR), "end": round(b * SR)} for a, b in spans_s]
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda *args, **kwargs: spans)
    return [(a / SR, b / SR) for a, b in transcribe.chunks(np.zeros(1, dtype=np.float32))]


def test_short_span_far_from_its_neighbour_stays_its_own_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert run_chunks(monkeypatch, [(0, 8), (60, 60.5)]) == [(0, 8), (60, 60.5)]


def test_isolated_short_answers_each_stay_a_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    yeses = [(t, t + 0.4) for t in range(0, 100, 20)]
    assert run_chunks(monkeypatch, yeses) == yeses


def test_short_span_close_after_a_long_one_merges(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_chunks(monkeypatch, [(0, 5), (5.3, 5.8)]) == [(0, 5.8)]


def test_short_span_joins_the_closer_neighbour(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_chunks(monkeypatch, [(0, 5), (6, 6.5), (6.8, 10)]) == [(0, 5), (6, 10)]
    assert run_chunks(monkeypatch, [(0, 5), (5.2, 5.7), (6.5, 10)]) == [(0, 5.7), (6.5, 10)]


def test_merge_past_the_length_cap_does_not_happen(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_chunks(monkeypatch, [(0, 9.8), (10, 10.5)]) == [(0, 9.8), (10, 10.5)]
    assert run_chunks(monkeypatch, [(0, 0.5), (0.7, 10.5)]) == [(0, 0.5), (0.7, 10.5)]


def test_short_span_falls_back_to_the_other_neighbour(monkeypatch: pytest.MonkeyPatch) -> None:
    spans = [(0, 9.8), (10.0, 10.5), (10.7, 12)]
    assert run_chunks(monkeypatch, spans) == [(0, 9.8), (10.0, 12)]


def test_no_speech_gives_no_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_chunks(monkeypatch, []) == []

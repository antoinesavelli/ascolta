"""TRANSCRIBER stage: per-channel speech chunks, an en/fr/es language per chunk, faster-whisper decoding.

Depends on: faster-whisper (Silero VAD, detect_language), PyAV, models.yaml `transcriber`.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import av
import numpy as np

from ascolta.calls import (
    audio_file,
    load_models,
    load_profile,
    notify,
    person_of,
    read_run,
    write_json,
)

SR = 16000
LANGS = ("en", "fr", "es")
VAD = {"min_silence_duration_ms": 300, "max_speech_duration_s": 10, "min_speech_duration_ms": 250}
MERGE_GAP_S = 1.0  # longest silence a short span is merged across (D-014)
OTHER_LANGUAGE, MIXED, LOW_LANGUAGE = 0.5, 0.3, 0.7
NO_SPEECH, LOW_LOGPROB = 0.6, -1.0


def speakers(path: Path, mixed: bool = False) -> list[tuple[str, np.ndarray]]:
    """Stereo calls: left = me, right = remote. A `mixed` one, or anything else, is one `unknown` track."""
    from faster_whisper import decode_audio

    with av.open(str(path)) as container:
        channels = container.streams.audio[0].channels
    if channels == 2 and not mixed:
        left, right = decode_audio(str(path), sampling_rate=SR, split_stereo=True)
        return [("me", left), ("remote", right)]
    return [("unknown", decode_audio(str(path), sampling_rate=SR))]


def chunks(audio: np.ndarray) -> list[tuple[int, int]]:
    """VAD speech spans in samples. A span under 1 s tries the neighbour with the smaller gap
    (the previous one on a tie), then the other, and joins the first whose gap is at most
    MERGE_GAP_S and whose merged chunk stays within max_speech_duration_s; with neither it stays
    a chunk of its own, so a chunk never bridges a long silence where the language may switch."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    spans = [
        (s["start"], s["end"])
        for s in get_speech_timestamps(audio, VadOptions(**VAD), sampling_rate=SR)
    ]
    merged: list[tuple[int, int]] = []
    carry: int | None = None  # start of a short span that joins the next one
    for i, (start, end) in enumerate(spans):
        start, carry = (start if carry is None else carry), None
        side = _short_joins(start, end, merged[-1] if merged else None, spans[i + 1 : i + 2])
        if side == "prev":
            merged[-1] = (merged[-1][0], end)
        elif side == "next":
            carry = start
        else:
            merged.append((start, end))
    return merged


def _short_joins(
    start: int, end: int, prev: tuple[int, int] | None, after: list[tuple[int, int]]
) -> Literal["prev", "next"] | None:
    """Which neighbour a span joins under chunks()' merge rule: the preferred one (smaller gap,
    the previous on a tie) if it qualifies, else the other one, else None to keep it apart."""
    if end - start >= SR:
        return None
    max_gap, max_len = MERGE_GAP_S * SR, VAD["max_speech_duration_s"] * SR
    prev_gap = start - prev[1] if prev else math.inf
    next_gap = after[0][0] - end if after else math.inf
    prev_ok = prev is not None and prev_gap <= max_gap and end - prev[0] <= max_len
    next_ok = bool(after) and next_gap <= max_gap and after[0][1] - start <= max_len
    if prev_ok and (prev_gap <= next_gap or not next_ok):
        return "prev"
    return "next" if next_ok else None


def choose_language(model: Any, audio: np.ndarray) -> tuple[str, float, float, float]:
    """(language, its probability renormalized over en/fr/es, the runner-up's, raw en+fr+es mass)."""
    _, _, probs = model.detect_language(audio=audio)
    raw = {code: p for code, p in probs if code in LANGS}
    mass = sum(raw.values())
    norm = {c: raw.get(c, 0.0) / mass if mass else 1 / len(LANGS) for c in LANGS}
    first, second = sorted(LANGS, key=norm.__getitem__, reverse=True)[:2]
    return first, norm[first], norm[second], mass


def chunk_flags(lang_prob: float, runner_up: float, mass: float) -> list[str]:
    flags = []
    if mass < OTHER_LANGUAGE:
        flags.append("other language")
    if runner_up >= MIXED:
        flags.append("mixed")
    if lang_prob < LOW_LANGUAGE:
        flags.append("low language confidence")
    return flags


def run(call: Path) -> dict[str, Any]:
    from faster_whisper import WhisperModel

    cfg = load_models()["transcriber"]
    profile, _ = load_profile(person_of(call))
    model = WhisperModel(
        cfg["name"],
        device="cuda",
        compute_type="float16",
        local_files_only=True,
        revision=cfg["revision"],
    )
    hotwords = " ".join(profile["hotwords"]) or None
    segments, duration = [], 0.0
    record = read_run(call)
    tracks = speakers(audio_file(call), mixed=bool(record.get("mixed")))
    if "source" in record and len(tracks) == 2:
        notify(
            f"{call.name}: imported stereo, so left is taken as me and right as the other person; "
            "for an ordinary stereo recording run: ascolta process --mixed <call folder>"
        )
    for speaker, audio in tracks:
        duration = max(duration, len(audio) / SR)
        for start, end in chunks(audio):
            piece, offset = audio[start:end], start / SR
            lang, lang_prob, runner_up, mass = choose_language(model, piece)
            flags = chunk_flags(lang_prob, runner_up, mass)
            decoded, _ = model.transcribe(
                piece,
                language=lang,
                hotwords=hotwords,
                condition_on_previous_text=False,
                vad_filter=False,
            )
            for seg in decoded:
                if not seg.text.strip():
                    continue
                seg_flags = list(flags)
                if seg.no_speech_prob > NO_SPEECH:
                    seg_flags.append("maybe not speech")
                if seg.avg_logprob < LOW_LOGPROB:
                    seg_flags.append("low confidence")
                segments.append(
                    {
                        "start": round(offset + seg.start, 2),
                        "end": round(offset + seg.end, 2),
                        "speaker": speaker,
                        "lang": lang,
                        "lang_prob": round(lang_prob, 3),
                        "lang_mass": round(mass, 3),
                        "text": seg.text.strip(),
                        "en": None,
                        "flags": seg_flags,
                    }
                )
    segments.sort(key=lambda s: (s["start"], s["speaker"]))
    write_json(call / "segments.json", {"duration_s": round(duration, 2), "segments": segments})
    return {
        "model": cfg["name"],
        "pin": cfg["revision"],
        "params": {**VAD, "langs": LANGS, "hotwords": len(profile["hotwords"])},
        "counts": {"segments": len(segments), "⚠": sum(bool(s["flags"]) for s in segments)},
    }

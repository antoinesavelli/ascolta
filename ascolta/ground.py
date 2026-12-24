"""Grounding check, in code: every cited quote must be in the transcript word for word near its timestamp; failures stay visible.

Depends on: summary.json and transcript.json in the call folder.
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from ascolta.calls import write_atomic
from ascolta.translate import mmss, one_line

MIN_WORDS, WINDOW_S, NEAR_RATIO = 6, 30, 0.9
SAME = str.maketrans({"’": "'", "‘": "'", "−": "-", "–": "-"})  # one apostrophe, one minus sign
EDGE_LEFT = re.compile(r"""^(?:["'“”„«»(\[{¿¡…]|[.,;:!?](?!\d)|-(?![\d.,$€£]))+""")
EDGE_RIGHT = re.compile(r"""["'“”„«»)\]}….,;:!?-]+$""")


def tokens(text: str) -> list[tuple[str, str]]:
    """Each word as (the form that is compared, the word as written).

    Comparing ignores letter case, and the sentence punctuation and quote marks at a word's edges.
    Nothing else: the inside of a word stays (can't, 1.5, 3/4), and so does a sign, % or currency
    symbol on a number, so "-5", "5%" and "$5" are never the same word as "5".
    """
    out = []
    for raw in text.replace("—", " ").split():
        word = EDGE_RIGHT.sub("", EDGE_LEFT.sub("", raw.casefold().translate(SAME)))
        if word:
            out.append((word, raw))
    return out


def parse_ts(ts: str) -> int | None:
    match = re.fullmatch(r"(\d{1,3}):([0-5]\d)", ts.strip())
    return int(match[1]) * 60 + int(match[2]) if match else None


def best_window(
    quote: list[str], segments: list[dict[str, Any]], field: str
) -> tuple[float, list[dict[str, Any]], str]:
    """The run of as many words, joined across segments in time order, that is closest to the quote.

    Returns its difflib ratio (1.0 only when the words are the same), the segments it lies in, and
    its words as written.
    """
    words, raws, owners = [], [], []
    for s in segments:
        for word, raw in tokens(s.get(field) or ""):
            words.append(word)
            raws.append(raw)
            owners.append(s)
    target, best, at = " ".join(quote), 0.0, 0
    for i in range(max(len(words) - len(quote), 0) + 1):
        window = words[i : i + len(quote)]
        ratio = SequenceMatcher(None, target, " ".join(window)).ratio() if window else 0.0
        if ratio > best:
            best, at = ratio, i
    span = slice(at, at + len(quote))
    return best, owners[span], " ".join(raws[span])


def locate(words: list[str], near: list[dict[str, Any]]) -> str:
    """`quote found` or `found in translation` for the same words; else a near match with what was said."""
    close = []
    for field, label, source in (
        ("text", "quote found", "transcript"),
        ("en", "found in translation", "translation"),
    ):
        ratio, hit, said = best_window(words, near, field)
        flags = "".join(f" ⚠ {f}" for f in sorted({f for s in hit for f in s["flags"]}))
        if ratio == 1.0:
            return label + flags
        if ratio >= NEAR_RATIO:
            close.append(f'⚠ near match; the {source} says: "{said}"' + flags)
    return close[0] if close else "⚠ quote not found"


def check(item: dict[str, Any], segments: list[dict[str, Any]], duration: float) -> str:
    """The label shown under an item: `quote found`, `found in translation`, or a ⚠ reason."""
    quote, ts = str(item.get("quote") or ""), str(item.get("ts") or "")
    if not quote.strip() or not ts.strip():
        return "⚠ uncited"
    at = parse_ts(ts)
    if at is None or at > duration + 1:
        return "⚠ bad timestamp"
    words = [word for word, _ in tokens(quote)]
    if len(words) < MIN_WORDS:
        return "⚠ quote too short"
    near = [s for s in segments if s["start"] <= at + WINDOW_S and s["end"] >= at - WINDOW_S]
    return locate(words, near)


def render(
    call: Path, result: dict[str, list[dict[str, Any]]], labels: dict[str, list[str]]
) -> str:
    def cited(item: dict[str, Any], label: str) -> str:
        return f'  > "{one_line(item["quote"])}" [{one_line(item["ts"])}] — {label}'

    out = [f"# Summary — {call.name}", "", "## Summary"]
    for item, label in zip(result["summary"], labels["summary"], strict=True):
        out += [f"- {one_line(item['text'])}", cited(item, label)]
    out += ["", "## Action items"]
    for item, label in zip(result["action_items"], labels["action_items"], strict=True):
        out += [f"- ({item['owner']}) {one_line(item['text'])}", cited(item, label)]
    if not result["action_items"]:
        out.append("- none")
    return "\n".join(out) + "\n"


def run(call: Path) -> dict[str, Any]:
    transcript = json.loads((call / "transcript.json").read_text())
    result = json.loads((call / "summary.json").read_text())
    segments, duration = transcript["segments"], transcript["duration_s"]
    labels = {
        key: [check(item, segments, duration) for item in result[key]]
        for key in ("summary", "action_items")
    }
    write_atomic(call / "summary.md", render(call, result, labels))
    all_labels = labels["summary"] + labels["action_items"]
    return {
        "params": {
            "min_words": MIN_WORDS,
            "window_s": WINDOW_S,
            "match": "exact",
            "min_ratio": NEAR_RATIO,  # at or above it, a quote that is not exact is a near match
            "length_s": mmss(duration),
        },
        "counts": {
            "action items": len(result["action_items"]),
            "⚠": sum("⚠" in label for label in all_labels),
        },
    }

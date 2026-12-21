"""Hardening: best-effort notifications, stale PID files, the summary's field types and translator echoes.

The Ollama client is replaced here: it is the external dependency, not the unit under test.
"""

from __future__ import annotations

import json

import pytest
from conftest import segment

from ascolta import calls, ollama, record, summarize, translate
from ascolta.calls import StageError


def test_notify_without_notify_send_still_prints(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("ASCOLTA_NOTIFY", "1")
    monkeypatch.setenv("PATH", str(tmp_path))  # an empty folder: no notify-send on PATH
    calls.notify("3 action items")
    assert "ascolta: 3 action items" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "12345\n", "not-a-pid 99\n", "1 2 3\n"])
def test_malformed_pid_file_is_stale(data, content, capsys) -> None:
    path = record.pid_file()
    path.write_text(content)
    assert record.live_recording() is None
    assert not path.exists()
    assert "removed a stale recording PID file" in capsys.readouterr().err


def item(**fields: object) -> dict[str, object]:
    return {
        "owner": "me",
        "text": "Send the contract",
        "ts": "01:05",
        "quote": "I send it",
        **fields,
    }


@pytest.mark.parametrize(
    ("key", "bad", "field"),
    [
        ("summary", {"quote": 424242}, "quote"),
        ("summary", {"text": ["424242"]}, "text"),
        ("action_items", {"ts": 424242}, "ts"),
        ("action_items", {"owner": 424242}, "owner"),
    ],
)
def test_non_string_field_is_named_not_shown(key, bad, field) -> None:
    reply = {"summary": [], "action_items": [], key: [item(**bad)]}
    with pytest.raises(StageError) as err:
        summarize.validate(json.dumps(reply))
    assert field in str(err.value) and "424242" not in str(err.value)


def test_owner_outside_the_enum_is_rejected_without_its_value() -> None:
    reply = {"summary": [], "action_items": [item(owner="boss")]}
    with pytest.raises(StageError) as err:
        summarize.validate(json.dumps(reply))
    assert "owner" in str(err.value) and "boss" not in str(err.value)


def test_reply_that_is_not_an_object_is_rejected() -> None:
    with pytest.raises(StageError):
        summarize.validate("[]")


CONTEXT_LINE = "I will send you the contract tomorrow morning."
TARGET = "Je vais appeler la banque lundi matin."


@pytest.mark.parametrize(
    ("reply", "accepted"),
    [
        (CONTEXT_LINE, False),  # echoes the CONTEXT line
        ("i will SEND you the contract  tomorrow morning", False),  # case and spacing differ
        ("Okay, I will call the bank on Monday morning.", True),  # "Okay." is too short to count
        ("I will call the bank on Monday morning.", True),
    ],
)
def test_reply_echoing_a_context_line_is_untranslated(monkeypatch, reply, accepted) -> None:
    segments = [segment(0, CONTEXT_LINE), segment(4, "Okay."), segment(8, TARGET, lang="fr")]
    monkeypatch.setattr(ollama, "chat", lambda *a, **k: {"message": {"content": reply}})
    translate.translate_all(segments, [2], "model", {})
    target = segments[2]
    assert (target["en"] == reply, "untranslated" in target["flags"]) == (accepted, not accepted)

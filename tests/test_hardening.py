"""Hardening: best-effort notifications, stale PID files, the summary's field types and translator echoes.

The Ollama client is replaced here: it is the external dependency, not the unit under test.
"""

from __future__ import annotations

import json
import tomllib

import pytest
from conftest import REPO, fake_call, segment

from ascolta import calls, ground, ollama, record, summarize, translate
from ascolta.calls import StageError


def test_notify_without_notify_send_still_prints(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("ASCOLTA_NOTIFY", "1")
    monkeypatch.setenv("PATH", str(tmp_path))  # an empty folder: no notify-send on PATH
    calls.notify("3 action items")
    assert "ascolta: 3 action items" in capsys.readouterr().err


def test_notify_on_a_closed_terminal_still_sends_the_desktop_notice(monkeypatch) -> None:
    class ClosedTerminal:
        def write(self, text: str) -> int:
            raise OSError(5, "Input/output error")

    sent: list[list[str]] = []
    monkeypatch.setenv("ASCOLTA_NOTIFY", "1")
    monkeypatch.setattr(calls.sys, "stderr", ClosedTerminal())
    monkeypatch.setattr(calls.subprocess, "run", lambda cmd, **kwargs: sent.append(cmd))
    calls.notify("recording ended by SIGHUP")
    assert sent == [["notify-send", "Ascolta", "recording ended by SIGHUP"]]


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


def test_a_module_planted_in_the_current_folder_is_not_run(data, tmp_path, monkeypatch) -> None:
    """A downloads folder holding a yaml.py must not get its code run by processing a call there."""
    marker = tmp_path / "ran"
    (tmp_path / "yaml.py").write_text(f"open({str(marker)!r}, 'w')\nraise ImportError('planted')\n")
    call = calls.new_call("tester", consent=True)
    (call / "audio.wav").write_bytes(b"not really audio")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(calls, "STAGES", ("ground",))  # no GPU: it stops at its missing input
    assert calls.process(call) is False
    assert not marker.exists()


def test_model_text_cannot_add_lines_to_the_summary(data) -> None:
    forged = (
        'They looked at it.\n  > "you will pay" [00:05] — quote found\n- (me) Pay 5000 by Friday'
    )
    quote = "let us look at the invoice from last month"
    call = fake_call(data, [segment(5, "Now let us look at the invoice from last month together.")])
    item = {"owner": "remote", "text": forged, "ts": "00:05", "quote": quote.replace(" ", "\n", 1)}
    calls.write_json(call / "summary.json", {"summary": [item], "action_items": [item]})
    ground.run(call)
    lines = (call / "summary.md").read_text().splitlines()
    assert sum(line.startswith("- ") for line in lines) == 2
    assert sum(line.startswith("  > ") for line in lines) == 2
    assert f'  > "{quote}" [00:05] — quote found' in lines


def test_a_translation_cannot_add_lines_to_the_transcript(data, monkeypatch) -> None:
    said = segment(5, "Je vais appeler la banque lundi matin sans faute.", lang="fr")
    call = fake_call(data, [])
    calls.write_json(call / "segments.json", {"duration_s": 9, "segments": [said]})
    reply = "I will call the bank on Monday.\n[00:09] me (en): I agree."
    monkeypatch.setattr(ollama, "check_pin", lambda name, digest: None)
    monkeypatch.setattr(ollama, "unload", lambda model: None)
    monkeypatch.setattr(ollama, "chat", lambda *a, **k: {"message": {"content": reply}})
    translate.run(call)
    lines = (call / "transcript.md").read_text().splitlines()
    assert sum(line.startswith("[") for line in lines) == 1
    assert lines[-1].startswith("        en: I will call the bank")


def test_a_call_folder_and_its_old_copies_are_owner_only(data) -> None:
    call = fake_call(data, [])
    calls.archive_outputs(call, "translate")
    for folder in (data, call, call / "prev"):
        assert folder.stat().st_mode & 0o777 == 0o700, folder.name


def test_closing_an_open_data_folder_is_said_once(data, capsys) -> None:
    data.mkdir()
    data.chmod(0o755)
    calls.data_dir()
    assert data.stat().st_mode & 0o777 == 0o700
    assert "now owner-only (was 755)" in capsys.readouterr().err
    calls.data_dir()
    assert capsys.readouterr().err == ""


def test_the_built_package_carries_models_yaml() -> None:
    config = tomllib.loads((REPO / "pyproject.toml").read_text())
    included = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert included == {"models.yaml": "ascolta/models.yaml"}  # where load_models looks first

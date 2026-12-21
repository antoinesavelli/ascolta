"""A new call, recorded or imported, needs `--consent`; calls made before the flag still process."""

from __future__ import annotations

import io
import signal
import subprocess
from pathlib import Path

import pytest
from conftest import cli as run_cli
from conftest import fake_call, load, segment

from ascolta import calls, cli, record


def audio(folder: Path) -> Path:
    """A stand-in audio file: importing only copies it."""
    path = folder / "clip.wav"
    path.write_bytes(b"not really audio")
    return path


def test_record_without_consent_creates_nothing(data) -> None:
    result = run_cli("record", "tester")
    assert result.returncode == 1
    assert "ascolta record --consent <person>" in result.stderr
    assert calls.CONSENT in result.stderr
    assert not data.exists()


def test_import_without_consent_creates_nothing(data, tmp_path) -> None:
    result = run_cli("process", str(audio(tmp_path)), "--person", "tester")
    assert result.returncode == 1
    assert "ascolta process --consent <audio file>" in result.stderr
    assert calls.CONSENT in result.stderr
    assert not data.exists()


def only_call_consent() -> dict[str, str]:
    (call,) = calls.all_calls()
    return load(call / "run.json")["consent"]


def test_import_with_consent_is_recorded_in_run_json(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "process", lambda call: True)  # the stages need a GPU and Ollama
    with pytest.raises(SystemExit) as stopped:
        cli.main(["process", "--consent", str(audio(tmp_path))])
    assert stopped.value.code == 0
    consent = only_call_consent()
    assert consent["statement"] == calls.CONSENT and consent["at"]


class NoCapture:
    """Stands in for the pw-record process."""

    pid, stdout = 1, io.BytesIO()

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def poll(self) -> int:
        return 0

    def wait(self) -> int:
        return 0


def test_record_with_consent_has_it_in_run_json_before_capture(monkeypatch) -> None:
    seen = []

    def encode(stream, path: Path, *args: object) -> None:
        seen.append(load(path.parent / "run.json")["consent"])
        path.write_bytes(b"")

    monkeypatch.setattr(record, "_out", lambda *cmd: "dev")  # PipeWire is faked from here down
    monkeypatch.setattr(record, "start_warnings", lambda sink: [])
    monkeypatch.setattr(record, "_wait_ports", lambda node: None)
    monkeypatch.setattr(record, "_link", lambda src, dst: None)
    monkeypatch.setattr(record, "_encode", encode)
    monkeypatch.setattr(subprocess, "Popen", NoCapture)
    monkeypatch.setattr(signal, "signal", lambda *args: None)  # leave pytest's Ctrl+C handler alone
    monkeypatch.setattr(cli, "process", lambda call: True)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["record", "--consent", "tester"])
    assert stopped.value.code == 0
    assert seen == [only_call_consent()] and seen[0]["statement"] == calls.CONSENT


@pytest.mark.parametrize("pending", [False, True], ids=["call-folder", "pending"])
def test_call_without_consent_key_still_processes(data, pending) -> None:
    """Only `ground` is left to run, so this processes for real with no GPU."""
    said = segment(5, "I will call the bank on Monday morning, I promise.")
    call = fake_call(data, [said])
    (call / "audio.wav").write_bytes(b"not really audio")
    calls.write_json(call / "segments.json", {"duration_s": 120, "segments": [said]})
    calls.write_json(call / "summary.json", {"summary": [], "action_items": []})
    for stage in ("transcribe", "translate", "summarize"):
        calls.update_run(call, stage, status="done", inputs_sha256=calls.inputs_hash(call, stage))
    result = run_cli("process", "--pending" if pending else str(call))
    assert result.returncode == 0, result.stderr
    assert (call / "summary.md").is_file()
    assert "consent" not in load(call / "run.json")

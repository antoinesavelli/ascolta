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
        with record.pid_file().open("a") as handle:  # the recording ends as `ascolta stop` ends it
            handle.write(f"{record.STOP_MARK}\n")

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
    calls.write_json(call / "run.json", {"person": "tester"})  # a call from before the flag
    (call / "audio.wav").write_bytes(b"not really audio")
    calls.write_json(call / "segments.json", {"duration_s": 120, "segments": [said]})
    calls.write_json(call / "summary.json", {"summary": [], "action_items": []})
    for stage in ("transcribe", "translate", "summarize"):
        calls.update_run(call, stage, status="done", inputs_sha256=calls.inputs_hash(call, stage))
    result = run_cli("process", "--pending" if pending else str(call))
    assert result.returncode == 0, result.stderr
    assert (call / "summary.md").is_file()
    assert "consent" not in load(call / "run.json")
    assert "no consent statement in run.json" in result.stderr


def test_no_call_starts_without_consent_from_python_either(data) -> None:
    """The check is where a call is made, not only in the command line."""
    for start in (record.record, calls.new_call):
        with pytest.raises(calls.StageError, match="without --consent"):
            start("tester")
    assert not data.exists() or not any(data.iterdir())


def old_call(data: Path) -> Path:
    call = data / "2026-01-01_100000_tester"
    call.mkdir(parents=True)
    audio(call).rename(call / "audio.wav")
    return call


def test_consent_can_be_added_to_an_existing_call(data, monkeypatch) -> None:
    monkeypatch.setattr(cli, "process", lambda call: True)
    call = old_call(data)
    with pytest.raises(SystemExit):
        cli.main(["process", "--consent", str(call)])
    first = load(call / "run.json")["consent"]
    assert first["statement"] == calls.CONSENT and first["at"]
    monkeypatch.setattr(calls, "now", lambda: "later")
    with pytest.raises(SystemExit):
        cli.main(["process", "--consent", str(call)])
    assert load(call / "run.json")["consent"] == first  # the first statement stands


def test_a_call_in_use_is_not_written_to(data) -> None:
    call = old_call(data)
    with (
        calls.call_lock(call),
        pytest.raises(calls.StageError, match="being recorded or processed"),
    ):
        cli.existing_call(call, consent=True, mixed=True)
    assert not (call / "run.json").exists()


def test_a_folder_that_is_no_call_is_left_untouched(data, tmp_path) -> None:
    folder = tmp_path / "holiday"
    folder.mkdir()
    result = run_cli("process", "--consent", str(folder))
    assert result.returncode == 1 and "expected one audio.* file" in result.stderr
    assert not any(folder.iterdir())


@pytest.mark.parametrize("extra", [["--consent"], ["--mixed"], ["x.wav"]])
def test_pending_refuses_what_is_about_one_call(extra) -> None:
    result = run_cli("process", "--pending", *extra)
    assert result.returncode == 2 and "--pending takes no" in result.stderr


# importing


def test_importing_a_missing_file_creates_nothing(data, tmp_path) -> None:
    result = run_cli("process", "--consent", str(tmp_path / "typo.wav"))
    assert result.returncode == 1 and "no such file or folder: typo.wav" in result.stderr
    assert not data.exists()


def test_an_import_that_fails_half_way_leaves_no_call(data, tmp_path, monkeypatch) -> None:
    def full_disk(src, dst) -> None:
        Path(dst).write_bytes(b"half")
        assert not calls.all_calls()  # --pending would not take half a file for a call
        raise OSError(28, "No space left on device")

    source = audio(tmp_path)
    monkeypatch.setattr(cli.shutil, "copy2", full_disk)
    with pytest.raises(OSError):
        cli.import_audio(source, "tester", consent=True)
    assert not any(data.iterdir()) and source.is_file()


def test_mixed_is_recorded_and_makes_only_that_call_stale(data, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "process", lambda call: True)
    plain = cli.import_audio(audio(tmp_path), "plain", consent=True)
    mixed = cli.import_audio(audio(tmp_path), "mixed", consent=True, mixed=True)
    assert "mixed" not in load(plain / "run.json") and load(mixed / "run.json")["mixed"] is True
    before = calls.inputs_hash(plain, "transcribe")
    with pytest.raises(SystemExit):
        cli.main(["process", "--mixed", str(plain)])
    assert calls.inputs_hash(plain, "transcribe") != before

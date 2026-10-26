"""The recorder's failure paths without PipeWire: a failed sink switch, a hung pactl or pw-link, a crash."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ascolta import calls, cli, record
from ascolta.calls import StageError, new_call

SECRET = "words someone said on the call"


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(record, "notify", sent.append)
    return sent


def fake_tools(
    monkeypatch: pytest.MonkeyPatch, default_sink: str, link_error: BaseException | None
) -> list[tuple[str, ...]]:
    """Fake pactl and pw-link at the subprocess layer; returns every command run, in order."""
    ran: list[tuple[str, ...]] = []

    def run(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = tuple(cmd)
        assert kwargs.get("timeout") == record.TIMEOUT_S, cmd
        ran.append(cmd)
        if cmd[:2] == ("pw-link", "-d"):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "pw-link" and link_error is not None:
            raise link_error
        return subprocess.CompletedProcess(cmd, 0, default_sink, "")

    monkeypatch.setattr(record.subprocess, "run", run)
    return ran


FAILURES = [
    subprocess.CalledProcessError(1, ["pw-link"]),
    subprocess.TimeoutExpired(["pw-link"], 10),
    FileNotFoundError("pw-link"),
]


@pytest.mark.parametrize("error", FAILURES, ids=lambda e: type(e).__name__)
def test_a_failed_sink_switch_keeps_the_old_link_and_records_on(
    monkeypatch: pytest.MonkeyPatch, notes: list[str], error: BaseException
) -> None:
    ran = fake_tools(monkeypatch, "speakers", error)
    capture: dict[str, Any] = {"sink_switches": []}
    assert record._follow_sink("headset", "node", capture, set()) == "headset"
    assert not [c for c in ran if c[:2] == ("pw-link", "-d")], "the old link was removed"
    assert capture["sink_switches"] == []
    assert notes == ["sink switch failed, still recording the previous output"]


def test_a_hung_pactl_during_a_recording_keeps_recording(
    monkeypatch: pytest.MonkeyPatch, notes: list[str]
) -> None:
    def hung(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(record.subprocess, "run", hung)
    assert record._follow_sink("headset", "node", {"sink_switches": []}, set()) == "headset"
    assert notes == ["sink switch failed, still recording the previous output"]


def test_a_repeated_failure_to_the_same_output_notifies_once(
    monkeypatch: pytest.MonkeyPatch, notes: list[str]
) -> None:
    fake_tools(monkeypatch, "speakers", subprocess.CalledProcessError(1, ["pw-link"]))
    failed: set[str] = set()
    for _ in range(3):
        record._follow_sink("headset", "node", {"sink_switches": []}, failed)
    assert len(notes) == 1


def test_a_sink_switch_links_the_new_output_before_unlinking_the_old(
    monkeypatch: pytest.MonkeyPatch, notes: list[str]
) -> None:
    ran = fake_tools(monkeypatch, "speakers", None)
    capture: dict[str, Any] = {"sink_switches": []}
    assert record._follow_sink("headset", "node", capture, set()) == "speakers"
    links = [c for c in ran if c[0] == "pw-link"]
    assert links == [
        ("pw-link", "speakers:monitor_FL", "node:input_FR"),
        ("pw-link", "-d", "headset:monitor_FL", "node:input_FR"),
    ]
    assert [s["sink"] for s in capture["sink_switches"]] == ["speakers"]


def test_a_failed_unlink_notifies_and_the_switch_is_still_recorded(
    monkeypatch: pytest.MonkeyPatch, notes: list[str]
) -> None:
    def unlink_fails(*cmd: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise OSError("pw-link")

    monkeypatch.setattr(record, "_out", lambda *cmd: "speakers")
    monkeypatch.setattr(record, "_link", lambda src, dst: None)
    monkeypatch.setattr(record, "_run", unlink_fails)
    capture: dict[str, Any] = {"sink_switches": []}
    assert record._follow_sink("headset", "node", capture, set()) == "speakers"
    assert [s["sink"] for s in capture["sink_switches"]] == ["speakers"]
    assert notes == [
        "the old output is still linked; both are recorded on the right channel",
        "the output device changed; the recording follows it",
    ]


def test_an_unlink_that_exits_non_zero_notifies(
    monkeypatch: pytest.MonkeyPatch, notes: list[str]
) -> None:
    def pw_link(cmd: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(record, "_out", lambda *cmd: "speakers")
    monkeypatch.setattr(record, "_link", lambda src, dst: None)
    monkeypatch.setattr(record.subprocess, "run", pw_link)
    capture: dict[str, Any] = {"sink_switches": []}
    assert record._follow_sink("headset", "node", capture, set()) == "speakers"
    assert notes[0] == "the old output is still linked; both are recorded on the right channel"


def test_the_recording_carries_on_through_failed_switches(
    monkeypatch: pytest.MonkeyPatch, notes: list[str], tmp_path: Path
) -> None:
    import av

    fake_tools(monkeypatch, "speakers", subprocess.CalledProcessError(1, ["pw-link"]))
    monkeypatch.setattr(record, "SINK_POLL_S", 0)  # poll the default output on every chunk
    seconds = 2
    pcm = np.full((record.RATE * seconds, 2), 1000, dtype=np.int16).tobytes()
    capture: dict[str, Any] = {"sink": "headset", "sink_switches": []}
    path = tmp_path / "audio.opus"
    record._encode(io.BytesIO(pcm), path, capture, "node", follow=True)
    with av.open(str(path)) as container:
        duration = sum(f.samples for f in container.decode(audio=0)) / record.RATE
    assert duration == pytest.approx(seconds, abs=0.1)
    assert notes == ["sink switch failed, still recording the previous output"]


@pytest.mark.parametrize("cmd", [("pactl", "get-default-sink"), ("pw-link", "-i")])
def test_a_hung_pactl_or_pw_link_is_a_stage_error_naming_it(
    monkeypatch: pytest.MonkeyPatch, cmd: tuple[str, ...]
) -> None:
    def hung(c: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs.get("timeout") == record.TIMEOUT_S
        raise subprocess.TimeoutExpired(c, kwargs["timeout"])

    monkeypatch.setattr(record.subprocess, "run", hung)
    with pytest.raises(StageError, match=cmd[0]):
        record._out(*cmd)
    with pytest.raises(StageError, match="pw-link"):
        record._link("a:monitor_FL", "b:input_FR")


class FakePwRecord:
    """Stands in for the pw-record process: a fixed PID and a short stream of silence."""

    pid = 1

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.stdout = io.BytesIO(bytes(record.READ_BYTES))

    def poll(self) -> int | None:
        return None

    def send_signal(self, sig: int) -> None:
        pass

    def wait(self) -> int:
        return 0


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, notes: list[str]) -> None:
    """record() with PipeWire and pactl faked out."""
    monkeypatch.setattr(record, "_out", lambda *cmd: "headset")
    monkeypatch.setattr(record, "start_warnings", lambda sink: [])
    monkeypatch.setattr(record, "_wait_ports", lambda node: None)
    monkeypatch.setattr(record, "_link", lambda src, dst: None)
    monkeypatch.setattr(record, "_start_time", lambda pid: "1")
    monkeypatch.setattr(record.subprocess, "Popen", FakePwRecord)
    monkeypatch.setattr(record.signal, "signal", lambda sig, handler: None)


def test_a_recorder_crash_notifies_the_call_and_the_error_type_only(
    monkeypatch: pytest.MonkeyPatch, recorder: None, notes: list[str], data: Path
) -> None:
    def crash(*args: Any) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(record, "_encode", crash)
    with pytest.raises(RuntimeError):
        record.record("tester")
    [call] = [p for p in data.iterdir() if p.is_dir()]
    assert len(notes) == 1
    assert call.name in notes[0] and "RuntimeError" in notes[0]
    assert SECRET not in notes[0]
    assert "ended" in calls.read_run(call)["capture"]


def test_a_corrupt_old_call_does_not_block_a_recording(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    old = new_call("old")
    (old / "audio.opus").write_bytes(b"")
    real = calls.read_run

    def corrupt(call: Path) -> dict[str, Any]:
        if call == old:
            raise StageError(f"{call.name}: run.json is corrupt")
        return real(call)

    monkeypatch.setattr(calls, "read_run", corrupt)
    monkeypatch.setattr(record, "_encode", lambda *args: None)
    assert record.record("new").name.endswith("_new")


def test_the_capture_record_names_the_pw_record_node(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    monkeypatch.setattr(record, "_encode", lambda *args: None)
    call = record.record("tester")
    assert calls.read_run(call)["capture"]["node"] == f"ascolta-{record.os.getpid()}"


def test_pending_carries_on_past_a_corrupt_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad, good = new_call("bad"), new_call("good")
    for call in (bad, good):
        (call / "audio.opus").write_bytes(b"")
    real = calls.read_run

    def corrupt(call: Path) -> dict[str, Any]:
        if call == bad:
            raise StageError(f"{call.name}: run.json is corrupt")
        return real(call)

    processed: list[Path] = []
    monkeypatch.setattr(calls, "read_run", corrupt)
    monkeypatch.setattr(cli, "process", lambda call: processed.append(call) or True)
    with pytest.raises(SystemExit) as exit_:
        cli.main(["process", "--pending"])
    assert processed == [good]
    assert exit_.value.code == 1
    assert f"{bad.name}: run.json is corrupt" in capsys.readouterr().err

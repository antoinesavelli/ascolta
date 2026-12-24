"""The recorder's failure paths without PipeWire: a failed sink switch, a hung pactl or pw-link, a crash,
a killed recorder, and pw-record ending by itself."""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from conftest import REPO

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


def mark_stop() -> None:
    """What `ascolta stop` leaves in the PID file before it signals pw-record."""
    with record.pid_file().open("a") as handle:
        handle.write(f"{record.STOP_MARK}\n")


def stopped(*args: Any) -> None:
    """Stands in for _encode on a recording that `ascolta stop` ended."""
    mark_stop()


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
        record.record("tester", consent=True)
    [call] = [p for p in data.iterdir() if p.is_dir()]
    assert len(notes) == 1
    assert call.name in notes[0] and "RuntimeError" in notes[0]
    assert SECRET not in notes[0]
    assert "ended" in calls.read_run(call)["capture"]


def test_a_corrupt_old_call_does_not_block_a_recording(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    old = new_call("old", consent=True)
    (old / "audio.opus").write_bytes(b"")
    (old / "run.json").write_text('{"stages": {')
    monkeypatch.setattr(record, "_encode", stopped)
    assert record.record("new", consent=True).name.endswith("_new")


def test_the_capture_record_names_the_pw_record_node(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    monkeypatch.setattr(record, "_encode", stopped)
    call = record.record("tester", consent=True)
    assert calls.read_run(call)["capture"]["node"] == f"ascolta-{record.os.getpid()}"


def test_pending_carries_on_past_a_corrupt_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad, good = new_call("bad", consent=True), new_call("good", consent=True)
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


# audio on disk while recording, and the ways a recording ends


def decoded_seconds(path: Path) -> float:
    import av

    with av.open(str(path)) as container:
        return sum(f.samples for f in container.decode(audio=0)) / record.RATE


class CopiedBeforeTheEnd(io.BytesIO):
    """PCM whose end copies the file as it is on disk: what a recorder killed right then leaves behind."""

    def __init__(self, pcm: bytes, path: Path, copy: Path) -> None:
        super().__init__(pcm)
        self.path, self.copy = path, copy

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        if not chunk:
            shutil.copy(self.path, self.copy)
        return chunk


def test_the_audio_is_on_disk_while_the_recording_runs(tmp_path: Path) -> None:
    seconds = 5
    pcm = np.full((record.RATE * seconds, 2), 1000, dtype=np.int16).tobytes()
    path, copy = tmp_path / "audio.opus", tmp_path / "killed.opus"
    capture: dict[str, Any] = {"sink": "headset", "sink_switches": []}
    record._encode(CopiedBeforeTheEnd(pcm, path, copy), path, capture, "node", follow=False)
    assert decoded_seconds(copy) >= seconds - 2  # a kill costs the last second or two, not the call
    assert decoded_seconds(path) == pytest.approx(seconds, abs=0.001)  # to the last sample


class DiesByItself(FakePwRecord):
    """pw-record ending without a stop signal or `ascolta stop`, as when PipeWire restarts."""

    def poll(self) -> int | None:
        return 1

    def wait(self) -> int:
        return 1


def test_pw_record_ending_by_itself_is_not_a_normal_stop(
    monkeypatch: pytest.MonkeyPatch,
    recorder: None,
    notes: list[str],
    data: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    processed: list[Path] = []
    monkeypatch.setattr(record.subprocess, "Popen", DiesByItself)
    monkeypatch.setattr(cli, "process", lambda call: processed.append(call) or True)
    with pytest.raises(SystemExit) as exit_:
        cli.main(["record", "--consent", "tester"])
    [call] = [p for p in data.iterdir() if p.is_dir()]
    assert exit_.value.code == 1 and processed == []
    assert [n for n in notes if "pw-record ended by itself (exit status 1)" in n and call.name in n]
    capture = calls.read_run(call)["capture"]
    assert capture["pw_record_exit"] == 1 and "ended" in capture
    assert decoded_seconds(call / "audio.opus") == pytest.approx(0.1, abs=0.05)  # the audio is kept
    assert not record.pid_file().exists()
    assert "cut short by pw-record" in capsys.readouterr().err


def test_a_recording_ended_by_ascolta_stop_is_a_normal_stop(
    monkeypatch: pytest.MonkeyPatch, recorder: None, notes: list[str], data: Path
) -> None:
    real = record._encode

    def encode_then_stop(*args: Any) -> None:
        real(*args)
        mark_stop()

    monkeypatch.setattr(
        record.subprocess, "Popen", DiesByItself
    )  # exit status 1, as after a SIGINT
    monkeypatch.setattr(record, "_encode", encode_then_stop)
    call = record.record("tester", consent=True)
    assert "pw_record_exit" not in calls.read_run(call)["capture"] and notes == []


def test_stop_marks_the_pid_file_before_it_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[int, int, str]] = []
    record.pid_file().write_text("4242 77\n")
    monkeypatch.setattr(record, "live_recording", lambda: 4242)
    monkeypatch.setattr(
        record.os, "kill", lambda pid, sig: seen.append((pid, sig, record.pid_file().read_text()))
    )
    record.stop()
    assert seen == [(4242, signal.SIGINT, f"4242 77\n{record.STOP_MARK}\n")]
    assert record._stop_marked()


FAKE_PW_RECORD = """#!{python}
# Stands in for pw-record: a steady non-zero s16 stereo signal at 48 kHz in real time. Like the real
# one it stops on SIGINT with exit status 1, and sets its own handler: started from a background shell
# job it would otherwise inherit an ignored SIGINT and never stop.
import os, signal, sys, time
signal.signal(signal.SIGINT, signal.default_int_handler)
chunk, start, sent = (1000).to_bytes(2, "little") * 2 * 4800, time.monotonic(), 0
try:
    while True:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
        sent += 1
        time.sleep(max(0.0, start + sent * 0.1 - time.monotonic()))
except (KeyboardInterrupt, BrokenPipeError):
    os._exit(1)
"""
FAKE_TOOLS = {
    "pactl": """#!/bin/bash
case "$*" in
  get-default-sink) echo fake_sink ;;
  get-default-source) echo fake_source ;;
  *"list sinks") echo '[{"name":"fake_sink","index":1,"properties":{"device.icon_name":"audio-headphones"}}]' ;;
  *) echo '[]' ;;
esac
""",
    "pw-link": '#!/bin/bash\nif [ "$1" = -i ]; then echo "ascolta-$PPID:input_FL"; fi\n',
    "nvidia-smi": "#!/bin/bash\nexit 1\n",  # processing, when it starts, stops at once on any machine
}


@pytest.mark.parametrize(
    ("sig", "processed", "hangs"),
    [
        (signal.SIGINT, True, False),
        (signal.SIGTERM, False, False),
        (signal.SIGHUP, False, False),
        (signal.SIGTERM, False, True),
    ],
    ids=["ctrl-c", "kill", "closed-terminal", "second-kill-on-a-hung-pw-record"],
)
def test_a_stop_signal_ends_the_recording_cleanly(
    tmp_path: Path, data: Path, sig: signal.Signals, processed: bool, hangs: bool
) -> None:
    """The real recorder process and real signals; only PipeWire's tools are stand-ins."""
    tools = tmp_path / "bin"
    tools.mkdir()
    pw_record = FAKE_PW_RECORD.format(python=sys.executable)
    if hangs:
        pw_record = pw_record.replace("signal.default_int_handler", "signal.SIG_IGN")
    scripts = {**FAKE_TOOLS, "pw-record": pw_record}
    for name, text in scripts.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    log = tmp_path / "stderr.txt"
    with log.open("w") as stderr_file:
        recorder = subprocess.Popen(
            [sys.executable, "-m", "ascolta", "record", "--consent", "tester"],
            cwd=REPO,
            env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"},
            stderr=stderr_file,
        )
    try:
        deadline = time.monotonic() + 30
        while (
            sum(f.stat().st_size for f in data.glob("*/audio.opus")) < 8000
        ):  # over a second of it
            assert recorder.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(0.1)
        recorder.send_signal(sig)
        if hangs:
            time.sleep(0.5)
            assert recorder.poll() is None  # the first one was not enough
            recorder.send_signal(sig)
        # 1 for all three: after Ctrl+C processing starts and stops at the fake nvidia-smi
        assert recorder.wait(timeout=30) == 1
    finally:
        recorder.kill()
        recorder.wait()
    stderr = log.read_text()
    [call] = [p for p in data.iterdir() if p.is_dir()]
    assert decoded_seconds(call / "audio.opus") >= 1  # the file is closed and holds the call
    run = json.loads((call / "run.json").read_text())
    assert "ended" in run["capture"] and "pw_record_exit" not in run["capture"]
    assert not record.pid_file().exists()
    assert ("transcribe failed" in stderr) is processed
    assert (f"ended by {sig.name}" in stderr) is not processed


def test_the_mic_goes_left_and_the_call_goes_right(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    links: list[tuple[str, str]] = []
    monkeypatch.setattr(record, "_link", lambda src, dst: links.append((src, dst)))
    monkeypatch.setattr(record, "_encode", stopped)
    call = record.record("tester", mic="usb:capture_FL", sink="headset", consent=True)
    node = calls.read_run(call)["capture"]["node"]
    assert links == [
        ("usb:capture_FL", f"{node}:input_FL"),
        ("headset:monitor_FL", f"{node}:input_FR"),
    ]


def test_pending_skips_a_call_that_is_being_recorded(
    monkeypatch: pytest.MonkeyPatch, recorder: None, capsys: pytest.CaptureFixture[str]
) -> None:
    processed: list[Path] = []
    monkeypatch.setattr(cli, "process", lambda call: processed.append(call) or True)

    def encode(stream: Any, path: Path, *args: Any) -> None:
        path.write_bytes(b"the call so far")
        assert cli.process_pending() and processed == []  # as from a second terminal
        mark_stop()

    monkeypatch.setattr(record, "_encode", encode)
    call = record.record("tester", consent=True)
    assert f"{call.name}: skipped, it is being recorded" in capsys.readouterr().err
    assert cli.process_pending() and processed == [call]  # once it has ended, it is taken


def test_a_missing_pw_record_leaves_no_call_folder(
    monkeypatch: pytest.MonkeyPatch, recorder: None, data: Path
) -> None:
    def missing(*args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError(2, "No such file or directory", "pw-record")

    monkeypatch.setattr(record.subprocess, "Popen", missing)
    with pytest.raises(StageError, match="pw-record did not start: FileNotFoundError"):
        record.record("tester", consent=True)
    assert not any(data.iterdir())


def test_starting_a_recording_reads_no_past_audio(
    monkeypatch: pytest.MonkeyPatch,
    recorder: None,
    data: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name, status in (("done", "done"), ("half", "failed")):
        old = new_call(name, consent=True)
        (old / "audio.opus").write_bytes(b"")
        for stage in calls.STAGES:
            calls.update_run(old, stage, status=status)
    monkeypatch.setattr(calls, "inputs_hash", lambda *args: pytest.fail("read a past recording"))
    monkeypatch.setattr(record, "_encode", stopped)
    record.record("new", consent=True)
    assert "1 call(s) have unfinished stages" in capsys.readouterr().err

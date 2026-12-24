"""Capture: my mic on the left channel, the default sink's monitor on the right, encoded as 64 kbps Opus.

Depends on: pw-record and pw-link (PipeWire), pactl, PyAV (libopus), notify-send.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

import av
import numpy as np

from ascolta.calls import (
    STAGES,
    StageError,
    all_calls,
    call_lock,
    data_dir,
    new_call,
    notify,
    now,
    read_run,
    require_consent,
    update_run,
)

RATE, FRAME_BYTES = 48000, 4  # s16 stereo
READ_BYTES = RATE * FRAME_BYTES // 10  # 0.1 s
MIC_PORT = "capture_FL"  # the USB mic is mono: both ports carry the voice (checked in phase 0)
PEAK_FLOOR = int(32768 * 10 ** (-60 / 20))  # −60 dBFS
ZERO_S, QUIET_S, SINK_POLL_S = 5, 180, 10
TIMEOUT_S = 10  # pactl and pw-link answer at once; a hung one must not hang the recorder
# Ctrl+C, a plain kill, a closed terminal: each ends the recording with the file closed
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
STOP_MARK = "stop"  # `ascolta stop` appends it to the PID file: the recorder was asked to stop


def _run(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        # its own process group: a Ctrl+C meant for the recording must not kill a pactl in flight
        return subprocess.run(
            cmd, capture_output=True, text=True, check=check, timeout=TIMEOUT_S, process_group=0
        )
    except subprocess.TimeoutExpired:
        raise StageError(f"{cmd[0]} gave no answer within {TIMEOUT_S} s") from None


def _out(*cmd: str) -> str:
    return _run(*cmd).stdout.strip()


def pid_file() -> Path:
    return data_dir() / ".recording.pid"


def _start_time(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def live_recording() -> int | None:
    """pw-record's PID if a recording is running; a stale PID file is removed with a notice."""
    path = pid_file()
    if not path.is_file():
        return None
    try:
        pid_text, start, *_ = path.read_text().split()  # `ascolta stop` may have added STOP_MARK
        pid = int(pid_text)
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):  # an unreadable or malformed file, or the process is gone: stale
        pid, start, cmdline = 0, "", b""
    if cmdline.startswith(b"pw-record") and _start_time(pid) == start:
        return pid
    path.unlink()
    print("ascolta: removed a stale recording PID file", file=sys.stderr)
    return None


def stop() -> None:
    pid = live_recording()
    if pid is None:
        raise StageError("no recording is running")
    with pid_file().open("a") as handle:  # first, so the recorder never takes this stop for a crash
        handle.write(f"{STOP_MARK}\n")
    os.kill(pid, signal.SIGINT)


def _stop_marked() -> bool:
    try:
        return STOP_MARK in pid_file().read_text().split()[2:]
    except OSError:
        return False


def start_warnings(sink: str) -> list[str]:
    sinks = json.loads(_out("pactl", "--format=json", "list", "sinks"))
    info = next((s for s in sinks if s["name"] == sink), None)
    warnings = []
    if info is None or info["properties"].get("device.icon_name") != "audio-headphones":
        warnings.append(
            "the default output is not headphones: the remote voice will bleed into the mic"
        )
    if info is not None:
        inputs = json.loads(_out("pactl", "--format=json", "list", "sink-inputs"))
        apps = sorted(
            {
                i["properties"].get("application.name", "?")
                for i in inputs
                if i["sink"] == info["index"] and not i.get("corked")
            }
        )
        if apps:
            warnings.append(
                f"playing to the default output: {', '.join(apps)}; the right channel records all of it"
            )
    return warnings


def _wait_ports(node: str) -> None:
    for _ in range(50):
        if f"{node}:input_FL" in _out("pw-link", "-i").splitlines():
            return
        time.sleep(0.1)
    raise StageError("pw-record's input ports never appeared")


def _link(src: str, dst: str) -> None:
    _run("pw-link", src, dst)


class LevelWatch:
    """Notifies once per episode when a channel goes digitally silent (5 s) or quiet (3 minutes).

    An output that plays nothing also delivers exact zeros, so the call side gets the 5 s alert only once
    it has carried sound; a call that was never linked gets the 3-minute one.
    """

    def __init__(self) -> None:
        self.zero, self.quiet = [0.0, 0.0], [0.0, 0.0]
        self.heard = [True, False]  # the mic is expected to deliver from the first sample
        self.alerted: list[set[str]] = [set(), set()]

    def feed(self, samples: np.ndarray) -> None:
        seconds = len(samples) / RATE
        for ch, name in enumerate(("mic (left)", "call (right)")):
            peak = int(np.abs(samples[:, ch].astype(np.int32)).max(initial=0))
            self.heard[ch] = self.heard[ch] or peak > 0
            self.zero[ch] = self.zero[ch] + seconds if peak == 0 else 0.0
            self.quiet[ch] = self.quiet[ch] + seconds if peak < PEAK_FLOOR else 0.0
            self._alert(
                ch,
                "zero",
                self.heard[ch] and self.zero[ch] >= ZERO_S,
                f"{name} is muted or unlinked (5 s of digital silence)",
            )
            self._alert(
                ch, "quiet", self.quiet[ch] >= QUIET_S, f"{name} has been silent for 3 minutes"
            )

    def _alert(self, ch: int, kind: str, active: bool, message: str) -> None:
        if active and kind not in self.alerted[ch]:
            notify(message)
            self.alerted[ch].add(kind)
        elif not active:
            self.alerted[ch].discard(kind)


def _follow_sink(sink: str, node: str, capture: dict[str, Any], failed: set[str]) -> str:
    """Relink the right channel to a new default output; on failure keep the old link and record on.

    `failed` holds the outputs a switch to already failed, so a lasting failure notifies once.
    """
    current = ""
    try:
        current = _out("pactl", "get-default-sink")
        if current == sink:
            return sink
        _link(f"{current}:monitor_FL", f"{node}:input_FR")  # the new link first: no gap, no loss
    except (StageError, subprocess.CalledProcessError, OSError):
        if current not in failed:
            failed.add(current)
            notify("sink switch failed, still recording the previous output")
        return sink
    try:
        _run("pw-link", "-d", f"{sink}:monitor_FL", f"{node}:input_FR")
    except (StageError, OSError, subprocess.CalledProcessError):
        notify("the old output is still linked; both are recorded on the right channel")
    capture["sink_switches"].append({"at": now(), "sink": current})
    notify("the output device changed; the recording follows it")
    return current


def _encode(
    stream: IO[bytes], path: Path, capture: dict[str, Any], node: str, follow: bool
) -> None:
    # flush_packets: each Ogg page goes to disk as it is made. Without it the file grows in 256 KiB
    # steps (about 36 s of a call), and a killed recorder loses everything after the last step.
    container = av.open(str(path), "w", format="ogg", container_options={"flush_packets": "1"})
    out = container.add_stream("libopus", rate=RATE, layout="stereo")
    out.bit_rate = 64000
    watch, sink, polled, pts = LevelWatch(), capture["sink"], time.monotonic(), 0
    failed: set[str] = set()
    try:
        while chunk := stream.read(READ_BYTES):
            samples = np.frombuffer(
                chunk[: len(chunk) - len(chunk) % FRAME_BYTES], dtype=np.int16
            ).reshape(-1, 2)
            frame = av.AudioFrame.from_ndarray(
                samples.reshape(1, -1), format="s16", layout="stereo"
            )
            frame.sample_rate, frame.pts = RATE, pts
            pts += len(samples)
            for packet in out.encode(frame):
                container.mux(packet)
            watch.feed(samples)
            if follow and time.monotonic() - polled >= SINK_POLL_S:
                sink, polled = _follow_sink(sink, node, capture, failed), time.monotonic()
        for packet in out.encode(None):
            container.mux(packet)
    finally:
        container.close()


def _unfinished(call: Path) -> bool:
    """By recorded status only. Checking for changed inputs too (is_done) reads every past recording in
    full, and the call that is about to start would wait for it; `process --pending` does that check."""
    try:
        stages = read_run(call)["stages"]
    except StageError:  # a corrupt run.json never blocks a recording; process --pending reports it
        return True
    return any(stages.get(s, {}).get("status") != "done" for s in STAGES)


def record(
    person: str, mic: str | None = None, sink: str | None = None, consent: bool = False
) -> Path:
    """Record until Ctrl+C or `ascolta stop`; returns the new call folder.

    `mic` (a full port name) and `sink` default to the system defaults; only a defaulted sink is followed.
    Without `consent` it refuses before anything is captured or created; with it, run.json says so.
    A plain kill or a closed terminal (SIGTERM, SIGHUP) ends the file as cleanly as Ctrl+C but raises a
    StageError, as does pw-record ending without being asked to: the call stays pending.
    """
    require_consent(consent, "recording", "ascolta record --consent <person>")
    if live_recording():
        raise StageError("a recording is already running (ascolta stop ends it)")
    pending = [c for c in all_calls() if _unfinished(c)]
    if pending:
        print(
            f"ascolta: {len(pending)} call(s) have unfinished stages (ascolta process --pending)",
            file=sys.stderr,
        )
    follow = sink is None
    sink = sink or _out("pactl", "get-default-sink")
    mic = mic or f"{_out('pactl', 'get-default-source')}:{MIC_PORT}"
    warnings = start_warnings(sink)
    for warning in warnings:
        notify(warning)
    call = new_call(person, consent)
    with call_lock(call):  # `process --pending` in another terminal leaves a live call alone
        _capture(call, mic, sink, follow, warnings)
    return call


def _start_pw_record(node: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "pw-record",
            "--target",
            "0",
            "--channels",
            "2",
            "--rate",
            str(RATE),
            "--format",
            "s16",
            "--raw",
            "-P",
            f'{{ node.name = "{node}" }}',
            "-",
        ],
        stdout=subprocess.PIPE,
    )


def _capture(call: Path, mic: str, sink: str, follow: bool, warnings: list[str]) -> None:
    """Capture into the call folder until the recording ends; raise when it was not a normal stop."""
    node = f"ascolta-{os.getpid()}"
    try:
        rec = _start_pw_record(node)
    except OSError as err:
        # made a moment ago and holding no audio: leave no trace of a call that never was
        shutil.rmtree(call)
        raise StageError(f"pw-record did not start: {type(err).__name__}") from None
    asked: list[int] = []  # the stop signals this process received

    def on_stop(signum: int, frame: object) -> None:
        """Pass the stop on to pw-record; this process drains its output and closes the file.
        A second one kills a pw-record that hangs, so the recording can always be ended."""
        asked.append(signum)
        if rec.poll() is None:
            rec.send_signal(signal.SIGINT if len(asked) == 1 else signal.SIGKILL)

    for sig in STOP_SIGNALS:
        signal.signal(sig, on_stop)
    pid_file().write_text(f"{rec.pid} {_start_time(rec.pid)}\n")
    capture: dict[str, Any] = {
        "mic": mic,
        "sink": sink,
        "node": node,
        "started": now(),
        "warnings": warnings,
        "sink_switches": [],
    }
    died = False  # pw-record ended without being asked to
    try:
        _wait_ports(node)
        _link(mic, f"{node}:input_FL")
        _link(f"{sink}:monitor_FL", f"{node}:input_FR")
        update_run(call, capture=capture)
        print(
            f"ascolta: recording {call.name}; stop with Ctrl+C or `ascolta stop`", file=sys.stderr
        )
        if rec.stdout is None:
            raise StageError("pw-record started without an output pipe")
        _encode(rec.stdout, call / "audio.opus", capture, node, follow)
        # pw-record's output ended. Its exit status can't say why (it is 1 after a Ctrl+C too), so
        # what counts is whether anyone asked: a signal here, or `ascolta stop`'s mark.
        died = not asked and not _stop_marked()
    except Exception as err:  # the type only: an exception message can carry call content
        notify(f"recording {call.name} crashed: {type(err).__name__}")
        raise
    finally:
        if rec.poll() is None:
            rec.send_signal(signal.SIGINT)
        status = rec.wait()
        pid_file().unlink(missing_ok=True)
        for sig in STOP_SIGNALS:
            signal.signal(sig, signal.SIG_DFL)
        capture["ended"] = now()
        if died:
            capture["pw_record_exit"] = status
        update_run(call, capture=capture)
    kept = "the audio is kept and the call stays pending (ascolta process --pending)"
    if died:
        notify(f"recording {call.name}: pw-record ended by itself (exit status {status}); {kept}")
        raise StageError(f"recording {call.name} was cut short by pw-record")
    killed = [signal.Signals(s).name for s in asked if s != signal.SIGINT]
    if killed:
        notify(f"recording {call.name} ended by {killed[0]}; {kept}")
        raise StageError(f"recording {call.name} ended by {killed[0]}, not processed")

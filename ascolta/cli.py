"""Command line: `ascolta record --consent <person>`, `ascolta stop`, `ascolta process [...]`, and the internal `stage`.

Depends on: ascolta.calls (orchestration), ascolta.record (capture).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from ascolta.calls import (
    AUDIO_SUFFIXES,
    CONSENT,
    STAGES,
    StageError,
    all_calls,
    audio_file,
    call_lock,
    consent_record,
    is_busy,
    is_done,
    new_call,
    process,
    read_run,
    require_consent,
    run_stage,
    safe_trace,
    update_run,
)


def import_audio(path: Path, person: str, consent: bool, mixed: bool = False) -> Path:
    """Copy any audio file into a new call folder; a copy that fails leaves no folder behind."""
    if not path.is_file():
        raise StageError(f"no such file or folder: {path.name}")
    require_consent(consent, "importing", "ascolta process --consent <audio file>")
    if path.suffix.lower() not in AUDIO_SUFFIXES:
        raise StageError(f"not an audio file: {path.suffix or 'no extension'}")
    call = new_call(person, consent)
    try:
        update_run(call, source=str(path.resolve()))
        if mixed:
            update_run(call, mixed=True)
        partial = call / ".import.tmp"  # not audio.*: --pending never sees half a file
        shutil.copy2(path, partial)
        os.replace(partial, call / f"audio{path.suffix.lower()}")
    except BaseException:
        shutil.rmtree(call)  # the folder made above; the original file is untouched
        raise
    return call


def existing_call(call: Path, consent: bool, mixed: bool) -> Path:
    """Record what the flags say about a call folder that is already there."""
    audio_file(call)  # a folder that is no call is refused before anything is written to it
    if consent or mixed:
        with call_lock(call):  # a recorder or another run may be writing run.json
            if consent and "consent" not in read_run(call):
                update_run(call, consent=consent_record())
            if mixed:
                update_run(call, mixed=True)
    return call


def process_pending() -> bool:
    """Every call with unfinished stages; a failure or crash in one stops no other."""
    ok = True
    for call in all_calls():
        try:
            if is_busy(call):
                print(
                    f"ascolta: {call.name}: skipped, it is being recorded or processed",
                    file=sys.stderr,
                )
            elif not all(is_done(call, s) for s in STAGES):
                ok = process(call) and ok
        except StageError as err:
            print(f"ascolta: {err}", file=sys.stderr)
            ok = False
        except Exception as err:
            print(f"ascolta: {call.name}: crashed: {safe_trace(err)}", file=sys.stderr)
            ok = False
    return ok


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ascolta")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="record a call until Ctrl+C or `ascolta stop`")
    rec.add_argument("person")
    rec.add_argument("--consent", action="store_true", help=f"required: {CONSENT}")
    sub.add_parser("stop", help="stop the running recording")
    proc = sub.add_parser("process", help="run every stale or missing stage")
    proc.add_argument("target", nargs="?", type=Path, help="a call folder or any audio file")
    proc.add_argument("--pending", action="store_true", help="every call with unfinished stages")
    proc.add_argument(
        "--person", default="unknown", help="who the call was with (for an audio file)"
    )
    proc.add_argument(
        "--consent", action="store_true", help=f"required for an audio file: {CONSENT}"
    )
    proc.add_argument(
        "--mixed",
        action="store_true",
        help="an ordinary stereo recording: don't take left as me and right as the other person",
    )
    stage = sub.add_parser("stage", help="run one stage on a call folder (used by process)")
    stage.add_argument("name", choices=STAGES)
    stage.add_argument("call", type=Path)
    args = parser.parse_args(argv)
    if args.command == "process" and args.pending and (args.target or args.consent or args.mixed):
        parser.error("--pending takes no target, --consent or --mixed: those are about one call")
    try:
        if args.command == "record":
            from ascolta.record import record

            ok = process(record(args.person, consent=args.consent))
        elif args.command == "stop":
            from ascolta.record import stop

            stop()
            ok = True
        elif args.command == "stage":
            run_stage(args.name, args.call.resolve())
            ok = True
        elif args.pending:
            ok = process_pending()
        elif args.target is not None:
            target = args.target.resolve()
            ok = process(
                existing_call(target, args.consent, args.mixed)
                if target.is_dir()
                else import_audio(target, args.person, args.consent, args.mixed)
            )
        else:
            parser.error("give a call folder or audio file, or --pending")
    except StageError as err:
        print(f"ascolta: {err}", file=sys.stderr)
        sys.exit(1)
    except Exception as err:
        print(f"ascolta: crashed: {safe_trace(err)}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0 if ok else 1)

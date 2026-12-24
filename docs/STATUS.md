# Ascolta: status

Single owner of dynamic status. Edit in place; nothing else restates it.

**Phase (2026-12-21): the phase 1 pipeline is built and its tests pass, but phase 0 is not signed off.** Open:
- **For the owner to decide:** the opencode read route that remains ("Still open" below), and whether
  sandboxed agents may reach the GPU and Ollama. (The right-channel alert is settled: D-021.)
- **Not measured:** the translator's VRAM at `num_ctx` 4096.

The repo has been brought onto the
corsu standard (`docs/agents/NEW_REPO.md` in system-library): uv lock, ruff, mypy `--strict`, hooks, CI,
and a public-ready layout. It is public on GitHub as `antoinesavelli/ascolta` (created 2026-10-26, D-009).
Since 2026-12-21 a new call, recorded or imported, needs `--consent` (D-016).

**Exit:** phase 2 done (winners pinned in `models.yaml`, older calls re-processed).

## History carried over from PLAN.md

**Status:** design settled 2026-10-23, revised the same day after a design review and machine checks,
and again 2026-10-24, including the fixes from a blind re-grade (C−). Built 2026-10-24: phase 0 skeleton
and the phase 1 pipeline with tests 1–8: all 29 pass outside the sandbox; inside it 22 pass, because tests
2, 3, 5, 6 and 7 need the GPU, Ollama or PipeWire. Applied 2026-10-24 with your approval: `core.hooksPath`, the
user-level Claude and opencode denies, the `AGENTS_CONSUMERS` entry and the three model-routing entries
(`check.sh agents` and `check_model_config_sync.py` pass). Phase 0 checks run 2026-10-24 with you present:
the capture self-test passes, with one design finding (Capture, Test results); the agent-access proof
found open routes (Privacy, "Found in phase 0"); on 2026-10-25 you closed the terminal-panel route and
opencode's default agent. **Phase 0 exit not met.** Open, all yours to decide: the one agent-access route that
remains (below), the right-channel silence alert (settled 2026-12-24, D-021), and whether sandboxed agents should reach
the GPU and Ollama (they can't today). Still unchecked: the translator's VRAM at `num_ctx` 4096.

## Open items (carried over from PLAN.md, 2026-10-25)

**Found in phase 0 (2026-10-24).** Every route inside the sandbox failed on the dummy:
the Read and Write tools, a symlink, `cat`, `grep -r`, `python -I` (also via `/proc/self/root`), a retry
with the sandbox flag off, and `read_terminal`. A Claude session started in `~` was refused both Read and
`cat`. Open:
- Closed 2026-10-25: `mcp__terminal__run_in_terminal` ran in the app's terminal panel, outside the sandbox
  and the deny rules (it wrote a file into `transcripts/` and copied a match count to a path the Read tool
  can open), and `mcp__terminal__stop_terminal_tab` returned a tab's last screen lines. The repo now denies
  `mcp__terminal`; all three tools answer "permission denied" (checked in a session with the new setting).
- Closed 2026-10-25 for opencode's default agent: the top-level `external_directory` deny (layer 2).
- **Still open:** some opencode agents are not held by the per-agent read deny in the config file; the cause is
  unknown. Those agents are only ever run from another project, and `AGENTS.md` forbids running opencode in or
  above the folder that holds the call data.
- Two routes depend on what you do yourself, in the app's browser pane and in commands you run outside the
  sandbox: open no call files in either.

## Hardening (2026-10-26, from the letter-grade pass)

- Re-processing copies a stage's old outputs to `<call>/prev/` before it re-runs (`calls.archive_outputs`).
- `notify` is best effort: without `notify-send` the stderr line still prints and nothing raises.
- An unreadable or malformed recording PID file counts as stale: removed with the notice, so a truncated
  write no longer blocks `record` and `stop`.
- `record` checks `pw-record`'s pipe with a `StageError`, not an `assert`.
- `summarize.validate` checks types and the `owner` enum, naming the field, never its value.
- The translator rejects a reply that echoes a CONTEXT line of 3+ words; the segment gets "⚠ untranslated".
- Pinned by `tests/test_hardening.py`.

## Hardening, round 2 (2026-10-26, from an independent letter-grade: B 84)

- A VAD span under 1 s merges only across a gap of at most 1 s and within 10 s (D-014); `tests/test_chunks.py`
  covers `chunks()` (`6c59c94`).
- Recorder: a failed sink switch keeps the old link and recording and notifies once per output; `pactl` and
  `pw-link` time out after 10 s; a recorder crash notifies the exception type only and keeps the audio;
  `process --pending` goes on past a corrupt `run.json` and exits 1; `record` still starts with one
  (`856de30`).
- Git guards: `.githooks/refuse` also refuses `transcripts/` at any depth; the privacy test fails the run if a
  test created `<repo>/transcripts` (`2a1dfd0`).
- Orchestration: `run_stage` skips the VRAM wait when the stage's `needs_gpu` returns False (translate, with
  nothing to translate) and re-checks under the lock that the stage is not already done; `nvidia-smi` and
  `notify-send` time out after 10 s (`dd17ffb`).
- Ollama transport errors become a `StageError` naming the URL and the cause, never the response body; a
  corrupt `run.json` raises `StageError`; `new_call` and `load_profile` reject unsafe person names
  (`dd17ffb`).
- Summarize notifies when it regenerates a summary, records `keep_alive` in `run.json`, and counts the JSON
  schema in its length estimate (`dd17ffb`).
- Tests added: `test_chunks.py`, `test_record_failures.py`, `test_orchestration.py`, `test_pin_check.py`.
- An independent delta re-grade put the repo at A (94), every domain at 92 or above.
- Polish from that re-grade:
  - A short span falls back to its other neighbour when the closer one would pass 10 s (D-014). Translate's
    `needs_gpu` and `run` share one `todo()` rule (`490f7cc`).
  - A VRAM-check `StageError` is recorded as `failed` in `run.json`. `--pending` carries on past any crash,
    printing only `safe_trace` (`5ea00ef`).
  - A failed removal of the old link after an output switch notifies (a non-zero `pw-link -d` too), and
    `capture` records the `pw-record` node name (`e437891` and the docs commit).

## Hardening, round 3 (2026-12-24, from an audit of the public repo)

- Quote check: "quote found" needs the same words; a close quote gets "⚠ near match" with the transcript's
  words; the clean-up keeps signs, `%`, currency symbols and what is inside a word (D-017).
- Recorder: audio reaches the disk about once a second; a plain `kill` or a closed terminal closes the file
  and leaves the call pending; `pw-record` ending by itself notifies, is noted in `run.json`
  (`capture.pw_record_exit`) and is not processed; `notify` still sends the desktop notice when the terminal
  is gone (D-018).
- Consent: checked in `record()` and `calls.new_call`; a call without a statement is said to have none, and
  `process --consent <call-dir>` adds it (D-019). `process --mixed` for an ordinary stereo recording (D-020).
- Privacy and security: Ollama is reached without proxies; stages start with `python -P`; model text stays on
  one line in `summary.md` and `transcript.md`; a change to the data folder's permissions is said.
- `--pending` skips a call that is being recorded or processed; a failed import or a `pw-record` that can't
  start leaves no folder; `record` no longer reads every past recording before it starts.
- A built wheel carries `models.yaml`. The README lists what ascolta needs and `models.yaml` how to get the
  models. CI pins its actions by commit, reads the repo only, and runs on Python 3.12.
- The pre-commit hook also runs under macOS's bash 3.2; it refuses the same files.
- The "muted or unlinked" alert on the call side waits until the call has made a sound (D-021).
- Tests added in `tests/test_ground.py`, `test_record_failures.py`, `test_hardening.py`, `test_units.py`,
  `test_consent.py`, `test_pin_check.py` and `test_transcribe_run.py` (the transcribe stage, Whisper faked).
- **Run on the workstation (2026-12-24, commit 4c583ed):** all 199 tests pass, with the 7 CI leaves out. With the
  real `pw-record`, virtual sinks and a tone, `ascolta stop` and Ctrl+C end normally; `kill`, a closed
  terminal and a killed `pw-record` keep the audio, exit 1 and leave the call pending; `kill -9` on the
  recorder, 12 s in, lost the last 2 s. Both Ollama digests match the pins, and `gpt-oss:20b-64k` has the
  model, template and parameters that the recipe in `models.yaml` gives.
- **Still unchecked:** a real call with the real mic and output; and how often the summarizer's quotes on real
  calls come out as near matches (both quotes on the public clip were exact).
- **For the owner to decide:** summaries made before 2026-12-24 keep the labels of the old, looser quote
  check; nothing re-checks them.

**Parked for the owner:**
- The Italian FLEURS clip test (design test 5): it needs a clip the owner picks.
- The translator's 80% similarity and 0.5–2× length thresholds reject some correct short or cognate
  translations.
- Moving `mmss` out of `translate.py`.
- Type-checking `tests/`.

**The 7 tests CI leaves out** (they need the GPU, Ollama or PipeWire) all passed on the workstation on 2026-12-21,
outside the sandbox with `ASCOLTA_CLIPS` set:
- `test_language::test_relabelled_french_segment_is_translated`
- `test_stale_pins::test_wrong_digest_stops_the_ollama_stage`
- `test_routing::test_tone_on_the_call_sink_lands_on_the_right_only`
- The 4 clip tests.

## Description and topics (set on GitHub, checked 2026-12-21)

- **GitHub About** (= `pyproject.toml` `description`): see `pyproject.toml`.
- **Topics:** `speech-to-text`, `faster-whisper`, `ollama`, `local-llm`, `pipewire`, `python`.

## Build order

- **Who builds (2026-10-24):** a Claude Opus session acting as delegator. It makes the judgment calls and checks every
  change itself; small mechanical edits go to the local coding model named in `model-routing.yaml`
  (today `devstral-small-2:24b`) through the `local-model-subagent` skill, each unit in a throwaway
  sandbox outside the call-data folder. On 2026-10-24 `opencode run` hung after `init` twice (no session, no model
  load), so the build was written by the Opus session alone.
- **Phase 0 — guards and capture, before any real call:**
  - **Skeleton:**
    - `git init`, `.gitignore`, `.githooks/`, a uv venv.
    - A symlink `~/.local/bin/ascolta` → `.venv/bin/ascolta`, so the command always runs in the repo's own
      venv. Since 2026-10-25 it is a wrapper script that exports `ASCOLTA_DATA` and `ASCOLTA_CLIPS`, then runs
      `corsu/ascolta/.venv/bin/ascolta`.
    - `models.yaml` as above.
    - `.claude/settings.json` (Privacy, layer 1).
    - `AGENTS.md` with the doctrine-core block, identical to `AGENT_DOCTRINE_CORE.md` between the
      `doctrine-core` markers, and a `CLAUDE.md` that is exactly `@AGENTS.md`.
  - **You apply or approve** (they change config outside this repo):
    - `core.hooksPath`.
    - The user-level deny rules (Claude and opencode).
    - Adding the old call folder to `AGENTS_CONSUMERS` in system-library's `tools/check.sh` (now
      `corsu/ascolta`).
    - The three model-routing entries.
  - **Agent-access proof:** Privacy, layer 6.
  - **Capture self-test:** play public audio through the headphone sink while you talk.
    - Your voice shows on the left and the audio on the right.
    - A muted mic triggers the notification.
    - Switching output mid-call relinks.
    - Ctrl+C and `ascolta stop` both leave a playable file.
  - **Unverified items, checked 2026-10-24:**
    - Which mic port carries your voice: both (a mono mic); `capture_FL` is right.
    - Linking `monitor_FL` alone: works (Capture, phase 0 self-test).
    - CUDA/cuDNN in the venv: work (tests 3 and 5 pass, with `device="cuda"`); `pw-loopback` monitor ports
      for test 6: work.
    - The translator's VRAM at `num_ctx` 4096: not checked yet.
    - Whether the repo's sandbox lets a Claude session reach the GPU and Ollama: it doesn't. Both
      `/dev/nvidia*` and `localhost:11434` are unreachable, so agents can't run tests 2, 3, 5, 6 or 7 in this
      repo; the fix is yours to decide.
  - **Exit:** all of the above pass, and `tools/check.sh agents` and `check_model_config_sync.py` pass.
- **Phase 1 — the pipeline with provisional models, plus tests 1–8.**
  - **Exit:** test 3 passes with a grounding report. Then the first real call.
- **Phase 2 — the bake-off:**
  1. The one-meeting trial and GPU-hour estimate.
  2. The full run and `models.proposed.yaml`.
  3. The 3-call check, then you apply it.
  4. Re-process older calls, one first.

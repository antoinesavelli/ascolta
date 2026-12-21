# ascolta

Ascolta records a call on Linux (PipeWire: my microphone on the left channel, the call audio on the right),
transcribes each channel with faster-whisper, translates non-English segments into English and summarizes
the call with local Ollama models, then checks in code that every quote the summary cites exists in the
transcript near its timestamp. The pipeline calls only local models, no hosted API. It is used by one person
on one workstation, with no outside users, and it was built by directing AI coding agents and accepting their
work on tests and checks. Status: the pipeline is built; the bake-off that picks the final models has not
run (`docs/STATUS.md`).

Agent instructions: `AGENTS.md`. Spec: `docs/DESIGN.md`. Decisions: `docs/DECISIONS.md`. Status: `docs/STATUS.md`.

## Use

```
uv sync
git config core.hooksPath .githooks        # once per clone
export ASCOLTA_DATA=<folder for calls and profiles>   # required, no default
uv run ascolta record --consent <person>   # Ctrl+C or `ascolta stop` ends it, then it processes
uv run ascolta process --consent <audio file>   # import an audio file as a new call
uv run ascolta process <call-dir>
uv run ascolta process --pending
```

`--consent` states that everyone on the call was told about the recording and agreed. `record`, and `process`
on an audio file, refuse without it and create nothing; `run.json` keeps the statement and the time. This
records that you confirmed consent. It does not check it, and the law on recording calls differs by place.
Processing an existing call folder, or `--pending`, does not ask.

Tests: `uv run pytest -q` skips the tests that need public audio clips. Point `ASCOLTA_CLIPS` at the folder
holding `jfk.flac`, `multilingual.mp3` and `stereo_diarization.wav` to run them. The tests
marked `gpu`, `ollama` and `pipewire` need a CUDA GPU, a running Ollama with the pinned models, and a PipeWire
session.

## Area map

| Path | What it is |
|---|---|
| `AGENTS.md` · `CLAUDE.md` | Agent instructions · `@AGENTS.md` only |
| `docs/agents/` | Agent topic files: `LOOP.md` (loop, Definition of Done), `CONVENTIONS.md` |
| `docs/DESIGN.md` · `DECISIONS.md` · `STATUS.md` | Spec · decisions and parked work · current status |
| `ascolta/` | The package: `cli.py` (commands), `calls.py` (call folders, `run.json`, staleness, `prev/` copies, locks), `record.py` (capture), `transcribe.py`, `translate.py`, `summarize.py`, `ground.py` (quote check), `ollama.py` (local client) |
| `models.yaml` | Model names, pins and VRAM needs: the only place a model name appears |
| `typings/` | Hand-written type stubs for the `faster_whisper` names ascolta uses (the library ships none), found through `mypy_path` |
| `tests/` | Tests; call data is never used, only public or synthetic audio |
| `pyproject.toml` · `uv.lock` | Package and tool config · locked dependencies |
| `.githooks/` | `pre-commit` refuses credentials and `.githooks/refuse` paths (transcripts, audio); `pre-push` runs gitleaks on the full history of the commits pushed |
| `.claude/settings.json` | Claude Code project settings: sandbox on, terminal server denied. The untracked `.claude/settings.local.json` denies transcript Read/Edit |
| `.github/workflows/ci.yml` | `uv sync --locked`, ruff, ruff format, mypy, pytest (workstation-only tests deselected) |
| `LICENSE` | MIT |

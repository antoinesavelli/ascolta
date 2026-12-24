# ascolta

Ascolta records a call on Linux (PipeWire: my microphone on the left channel, the call audio on the right),
transcribes each channel with faster-whisper, translates non-English segments into English and summarizes
the call with local Ollama models, then checks in code that every quote the summary cites is in the
transcript word for word near its timestamp; a quote that is only close gets a warning that shows what
the transcript says. The pipeline calls only local models, no hosted API. It is used by one person
on one workstation, with no outside users, and it was built by directing AI coding agents and accepting their
work on tests and checks. Status: the pipeline is built; the bake-off that picks the final models has not
run (`docs/STATUS.md`).

Agent instructions: `AGENTS.md`. Spec: `docs/DESIGN.md`. Decisions: `docs/DECISIONS.md`. Status: `docs/STATUS.md`.

## What it needs

- Linux with PipeWire: `pw-record` and `pw-link`, plus `pactl` (PulseAudio tools). `notify-send` is optional.
- An NVIDIA GPU with `nvidia-smi`, and cuBLAS and cuDNN 9 for CUDA 12 (what faster-whisper asks for). There is
  no CPU mode. `models.yaml` lists the free GPU memory each stage waits for; the largest needs 17 GB.
- [Ollama](https://ollama.com) on this machine, at its default address.
- Python 3.12 or later and [uv](https://docs.astral.sh/uv/).
- The three models. The commands that fetch and build them are in the comments of `models.yaml`.

Lint, types and the tests CI runs need none of the hardware or models.

## Use

```
uv sync
git config core.hooksPath .githooks        # once per clone
export ASCOLTA_DATA=<folder for calls and profiles>   # required, no default
uv run ascolta record --consent <person>   # Ctrl+C or `ascolta stop` ends it, then it processes
uv run ascolta process --consent <audio file>   # import an audio file as a new call
uv run ascolta process <call-dir>          # run its unfinished stages; --consent adds a missing statement
uv run ascolta process --pending           # the same for every call that is not being recorded or processed
```

`--consent` states that everyone on the call was told about the recording and agreed. `record`, and `process`
on an audio file, refuse without it and create nothing; `run.json` keeps the statement and the time. This
records that you confirmed consent. It does not check it, and the law on recording calls differs by place.
Processing an existing call folder, or `--pending`, does not ask, but says when a call has no statement.

An imported stereo file is read as a call: left is you, right is the other person. For an ordinary stereo
recording add `--mixed` (on the import, or later on the call folder), or every sentence comes out twice.

A plain `kill` or closing the terminal also ends the recording with the file intact, but the call is not
processed then: it stays pending for `process --pending`. The same holds, with a desktop notice, when
`pw-record` ends by itself in the middle of a call.

**What is kept:** audio, transcripts, summaries and the older copies in `prev/` stay in the `ASCOLTA_DATA`
folder, unencrypted, until you delete them; nothing expires. ascolta makes that folder readable by you only.
To delete a call, delete its folder (your backups may still hold it).

Tests: `uv run pytest -q` skips the tests that need public audio clips. Point `ASCOLTA_CLIPS` at the folder
holding `jfk.flac`, `multilingual.mp3` and `stereo_diarization.wav` to run them. The tests
marked `gpu`, `ollama` and `pipewire` need a CUDA GPU, a running Ollama with the pinned models, and a PipeWire
session.

## Area map

The docs also mention `system-library` and `corsu`: the owner's private repos, not needed to run ascolta.

| Path | What it is |
|---|---|
| `AGENTS.md` · `CLAUDE.md` | Agent instructions · `@AGENTS.md` only |
| `docs/agents/` | Agent topic files: `LOOP.md` (loop, Definition of Done), `CONVENTIONS.md` |
| `docs/DESIGN.md` · `DECISIONS.md` · `STATUS.md` | Spec · decisions and parked work · current status |
| `ascolta/` | The package: `cli.py` (commands), `calls.py` (call folders, `run.json`, staleness, `prev/` copies, locks), `record.py` (capture), `transcribe.py`, `translate.py`, `summarize.py`, `ground.py` (quote check), `ollama.py` (local client) |
| `models.yaml` | Model names, pins, VRAM needs and how to get each model |
| `typings/` | Hand-written type stubs for the `faster_whisper` names ascolta uses (the library ships none), found through `mypy_path` |
| `tests/` | Tests; call data is never used, only public or synthetic audio |
| `pyproject.toml` · `uv.lock` | Package and tool config · locked dependencies |
| `.githooks/` | `pre-commit` refuses credentials and `.githooks/refuse` paths (transcripts, audio); `pre-push` runs gitleaks on the full history of the commits pushed |
| `.claude/settings.json` | Claude Code project settings: sandbox on, terminal server denied. The untracked `.claude/settings.local.json` denies transcript Read/Edit |
| `.github/workflows/ci.yml` | `uv sync --locked`, ruff, ruff format, mypy, pytest (workstation-only tests deselected) |
| `LICENSE` | MIT |

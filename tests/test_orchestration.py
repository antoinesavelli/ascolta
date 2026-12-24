"""Orchestration: the VRAM wait only when a stage needs the GPU, the done re-check under the lock,
subprocess timeouts, a corrupt run.json, person names, and the summarize stage's notice and params.

The Ollama client, nvidia-smi and notify-send are replaced here: they are the external dependencies.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from conftest import fake_call, load, segment

from ascolta import calls, cli, ollama, summarize, translate
from ascolta.calls import StageError, new_call

SECRET = "I will call the bank on Monday morning."
SUMMARY = {
    "summary": [{"text": "A bank call.", "ts": "00:05", "quote": "I will call the bank on"}],
    "action_items": [],
}


@pytest.fixture
def waits(monkeypatch) -> list[str]:
    """The stages that waited for VRAM."""
    seen: list[str] = []
    monkeypatch.setattr(calls, "wait_for_vram", lambda stage, label: seen.append(stage))
    return seen


def call_with_segments(data, *segments: dict):
    call = fake_call(data, [])
    calls.write_json(call / "segments.json", {"duration_s": 9, "segments": list(segments)})
    return call


@pytest.fixture
def fake_ollama(monkeypatch) -> list[dict]:
    """Chat answers with SUMMARY for the summarizer and an English line for the translator."""
    chats: list[dict] = []

    def chat(name, messages, options, keep_alive, fmt=None, think=None):
        chats.append({"keep_alive": keep_alive, "options": options})
        return {
            "message": {"content": json.dumps(SUMMARY) if fmt else SECRET},
            "done_reason": "stop",
        }

    monkeypatch.setattr(ollama, "check_pin", lambda name, digest: None)
    monkeypatch.setattr(ollama, "unload", lambda model: None)
    monkeypatch.setattr(ollama, "chat", chat)
    return chats


# R3: the VRAM wait runs only when the stage has GPU work


def test_an_all_english_call_skips_the_vram_wait(data, waits) -> None:
    call = call_with_segments(data, segment(1, SECRET))
    assert not translate.needs_gpu(call)
    calls.run_stage("translate", call)
    assert waits == []
    assert load(call / "run.json")["stages"]["translate"]["status"] == "done"


def test_a_french_call_waits_for_vram(data, waits, fake_ollama) -> None:
    call = call_with_segments(data, segment(1, "Je vais appeler la banque lundi.", lang="fr"))
    calls.run_stage("translate", call)
    assert waits == ["translate"]


def test_an_english_label_on_french_words_waits_for_vram(data, waits, fake_ollama) -> None:
    call = call_with_segments(data, segment(1, "je ne sais pas ce que tu veux dire"))
    assert translate.needs_gpu(call)
    calls.run_stage("translate", call)
    assert waits == ["translate"]


def test_a_stage_without_the_hook_waits_for_vram(data, waits, fake_ollama) -> None:
    call = fake_call(data, [segment(5, SECRET)])
    calls.run_stage("summarize", call)
    assert waits == ["summarize"]


def test_a_failed_vram_check_is_recorded(data, monkeypatch) -> None:
    call = call_with_segments(data, segment(5, SECRET))

    def broken(stage, label):
        raise StageError("nvidia-smi failed: CalledProcessError")

    monkeypatch.setattr(calls, "wait_for_vram", broken)
    with pytest.raises(StageError, match="nvidia-smi failed"):
        calls.run_stage("summarize", call)
    info = calls.read_run(call)["stages"]["summarize"]
    assert info["status"] == "failed"
    assert info["error"] == "nvidia-smi failed: CalledProcessError"


# `--pending` carries on past any error in one call


def two_calls(monkeypatch, first_raises: BaseException) -> list:
    first, second = new_call("first", consent=True), new_call("second", consent=True)
    for call in (first, second):
        (call / "audio.opus").write_bytes(b"")
    processed: list = []

    def fake_process(call):
        processed.append(call)
        if call == first:
            raise first_raises
        return True

    monkeypatch.setattr(cli, "process", fake_process)
    return [first, second, processed]


def test_pending_carries_on_past_a_crash_without_logging_its_message(
    data, monkeypatch, capsys
) -> None:
    first, second, processed = two_calls(monkeypatch, RuntimeError("SECRET TEXT"))
    with pytest.raises(SystemExit) as exit_:
        cli.main(["process", "--pending"])
    assert processed == [first, second]
    assert exit_.value.code == 1
    err = capsys.readouterr().err
    assert f"{first.name}: crashed: RuntimeError" in err
    assert "SECRET TEXT" not in err


def test_pending_stops_on_keyboard_interrupt(data, monkeypatch) -> None:
    first, _second, processed = two_calls(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        cli.main(["process", "--pending"])
    assert processed == [first]


# R4: a stage already done with the same input is skipped under the lock


def test_an_unchanged_input_skips_the_second_run(data, waits, monkeypatch, capsys) -> None:
    call = call_with_segments(data, segment(1, SECRET))
    calls.run_stage("translate", call)
    first = load(call / "run.json")["stages"]["translate"]
    kept = sorted((call / "prev").iterdir())

    def must_not_run(call):
        raise AssertionError("the stage ran again")

    monkeypatch.setattr(translate, "run", must_not_run)
    calls.run_stage("translate", call)
    assert load(call / "run.json")["stages"]["translate"] == first
    assert capsys.readouterr().err.count(f"{call.name}: translate done (") == 2
    assert sorted((call / "prev").iterdir()) == kept  # nothing archived again


def test_a_changed_input_runs_again(data, waits, monkeypatch) -> None:
    call = call_with_segments(data, segment(1, SECRET))
    calls.run_stage("translate", call)
    calls.write_json(
        call / "segments.json", {"duration_s": 9, "segments": [segment(1, "And then the bank.")]}
    )
    ran: list[str] = []
    monkeypatch.setattr(translate, "run", lambda call: ran.append(call.name) or {})
    calls.run_stage("translate", call)
    assert ran == [call.name]


# R5: subprocess timeouts


def test_nvidia_smi_timing_out_is_a_stage_error(monkeypatch) -> None:
    def hang(cmd, **kwargs):
        assert kwargs["timeout"] == 10
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(StageError, match="nvidia-smi"):
        calls.free_vram_gb(count_ollama=False)


def test_notify_send_timing_out_is_ignored(monkeypatch, capsys) -> None:
    def hang(cmd, **kwargs):
        assert kwargs["timeout"] == 10
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setenv("ASCOLTA_NOTIFY", "1")
    monkeypatch.setattr(subprocess, "run", hang)
    calls.notify("3 action items")
    assert "ascolta: 3 action items" in capsys.readouterr().err


# R7: a corrupt run.json


@pytest.mark.parametrize("content", ['{"stages": {', "[]", "\xff\xfe"])
def test_a_corrupt_run_json_is_a_stage_error(data, content) -> None:
    call = fake_call(data, [])
    (call / "run.json").write_bytes(content.encode("latin-1"))
    with pytest.raises(StageError, match=f"^{call.name}: run.json is corrupt$"):
        calls.read_run(call)
    with pytest.raises(StageError, match="run.json is corrupt"):
        calls.is_done(call, "summarize")


# Person names


BAD_NAMES = ["", ".hidden", "..", "a/b", "../escape", "a\\b", "a\0b"]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_bad_person_name_is_rejected_without_echoing_it(data, name) -> None:
    for make in (calls.new_call, calls.load_profile):
        with pytest.raises(StageError, match="person name") as err:
            make(name)
        assert not name or name not in str(err.value)
    assert not data.exists() or not any(data.iterdir())


@pytest.mark.parametrize("name", ["tester", "Marie Dupont", "o'brien", "Zoë"])
def test_ordinary_person_names_are_accepted(data, name) -> None:
    assert calls.load_profile(name)[0]["name"] == name
    assert calls.person_of(calls.new_call(name, consent=True)) == name


# summarize: the regeneration notice, keep_alive and the schema in the length estimate


def test_a_regenerated_summary_is_announced(data, waits, fake_ollama, capsys) -> None:
    call = fake_call(data, [segment(5, SECRET)])
    calls.write_json(call / "summary.json", {"summary": [], "action_items": []})
    calls.run_stage("summarize", call)
    err = capsys.readouterr().err
    assert f"ascolta: {call.name}: summary regenerated, previous copy in prev/" in err
    assert "bank" not in err


def test_a_first_summary_is_not_announced(data, waits, fake_ollama, capsys) -> None:
    call = fake_call(data, [segment(5, SECRET)])
    calls.run_stage("summarize", call)
    assert "regenerated" not in capsys.readouterr().err


def test_keep_alive_is_recorded_in_the_params(data, waits, fake_ollama) -> None:
    call = fake_call(data, [segment(5, SECRET)])
    calls.run_stage("summarize", call)
    params = load(call / "run.json")["stages"]["summarize"]["params"]
    assert params["keep_alive"] == fake_ollama[0]["keep_alive"] == 0


def test_the_schema_counts_toward_the_length_estimate(data, fake_ollama, monkeypatch) -> None:
    num_ctx = calls.load_models()["summarizer"]["num_ctx"]
    monkeypatch.setattr(
        summarize, "SCHEMA", {"description": "x" * (summarize.CHARS_PER_TOKEN * num_ctx)}
    )
    with pytest.raises(StageError, match="too long"):
        summarize.run(fake_call(data, [segment(5, SECRET)]))
    assert fake_ollama == []

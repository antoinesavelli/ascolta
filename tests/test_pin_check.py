"""The model pin check and Ollama's transport errors, with the Ollama server faked so both run in CI.

`test_stale_pins.py::test_wrong_digest_stops_the_ollama_stage` checks the same pin against a live Ollama.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from email.message import Message

import pytest
from conftest import fake_call, load, segment

from ascolta import calls, ollama

SECRET = "Je vais appeler la banque lundi."


@pytest.fixture
def french_call(data, monkeypatch):
    call = fake_call(data, [])
    calls.write_json(
        call / "segments.json", {"duration_s": 9, "segments": [segment(1, SECRET, lang="fr")]}
    )
    monkeypatch.setattr(calls, "wait_for_vram", lambda stage, label: None)
    return call


def fake_server(monkeypatch, tags: list[dict[str, str]]) -> list[str]:
    """Replace the HTTP layer: /api/tags lists `tags`; every path asked for is recorded."""
    asked: list[str] = []

    def answer(path, payload=None, timeout=1800):
        asked.append(path)
        return {"models": tags} if path == "/api/tags" else {}

    monkeypatch.setattr(ollama, "_call", answer)
    return asked


def test_wrong_digest_stops_the_stage_without_a_live_ollama(french_call, monkeypatch) -> None:
    pinned = calls.load_models()["translator"]
    asked = fake_server(monkeypatch, [{"name": pinned["name"], "digest": "f" * 64}])
    with pytest.raises(calls.StageError, match="does not match the pin"):
        calls.run_stage("translate", french_call)
    assert "/api/chat" not in asked
    assert load(french_call / "run.json")["stages"]["translate"]["status"] == "failed"
    assert not (french_call / "transcript.json").read_text().count("Je vais")


def test_a_missing_model_stops_the_stage(french_call, monkeypatch) -> None:
    asked = fake_server(monkeypatch, [])
    with pytest.raises(calls.StageError, match="digest missing does not match"):
        calls.run_stage("translate", french_call)
    assert "/api/chat" not in asked


def test_the_pinned_digest_passes(monkeypatch) -> None:
    pinned = calls.load_models()["translator"]
    fake_server(monkeypatch, [{"name": pinned["name"], "digest": pinned["digest"]}])
    ollama.check_pin(pinned["name"], pinned["digest"])


def test_ollama_down_is_a_stage_error(monkeypatch) -> None:
    def refuse(request, timeout):
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(calls.StageError, match=f"^ollama at {ollama.URL}: ConnectionRefusedError$"):
        ollama.loaded_vram_gb()


def test_an_http_error_names_the_status_not_the_body(monkeypatch) -> None:
    def fail(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 500, SECRET, Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(calls.StageError, match=f"^ollama at {ollama.URL}: HTTP 500$") as err:
        ollama.chat("m", [{"role": "user", "content": SECRET}], {}, keep_alive=0)
    assert SECRET not in str(err.value)

"""The model pin check and Ollama's transport errors, with the Ollama server faked so both run in CI.

`test_stale_pins.py::test_wrong_digest_stops_the_ollama_stage` checks the same pin against a live Ollama.
"""

from __future__ import annotations

import importlib
import socket
import threading
import urllib.error
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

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

    monkeypatch.setattr(ollama.OPENER, "open", refuse)
    with pytest.raises(calls.StageError, match=f"^ollama at {ollama.URL}: ConnectionRefusedError$"):
        ollama.loaded_vram_gb()


def test_an_http_error_names_the_status_not_the_body(monkeypatch) -> None:
    def fail(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 500, SECRET, Message(), None)

    monkeypatch.setattr(ollama.OPENER, "open", fail)
    with pytest.raises(calls.StageError, match=f"^ollama at {ollama.URL}: HTTP 500$") as err:
        ollama.chat("m", [{"role": "user", "content": SECRET}], {}, keep_alive=0)
    assert SECRET not in str(err.value)


def test_a_wrong_digest_stops_the_summarizer_before_it_sees_the_call(data, monkeypatch) -> None:
    call = fake_call(data, [segment(1, SECRET)])
    monkeypatch.setattr(calls, "wait_for_vram", lambda stage, label: None)
    name = calls.load_models()["summarizer"]["name"]
    asked = fake_server(monkeypatch, [{"name": name, "digest": "0" * 64}])
    with pytest.raises(calls.StageError, match="does not match the pin"):
        calls.run_stage("summarize", call)
    assert asked == ["/api/tags"] and not (call / "summary.json").exists()


def test_the_transcript_goes_to_this_machine_and_never_to_a_proxy(monkeypatch) -> None:
    """A real server stands in for the proxy: it must see nothing."""
    assert urlsplit(ollama.URL).hostname == "localhost"
    seen: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(self.requestline)
            self.send_error(500)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as probe:  # a port nothing listens on, so no real Ollama is reached
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    try:
        for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{server.server_port}")
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        importlib.reload(ollama)  # the opener is built at import
        monkeypatch.setattr(ollama, "URL", f"http://localhost:{closed}")
        with pytest.raises(calls.StageError, match="ConnectionRefusedError"):
            ollama.chat("m", [{"role": "user", "content": SECRET}], {}, keep_alive=0)
    finally:
        server.shutdown()
        server.server_close()
    assert seen == []

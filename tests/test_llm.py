"""Stretch: the LLM diagnosis is used only when it passes the database check; otherwise the template is.

No real API is called. A tiny local server plays the part of an OpenAI-compatible endpoint and
misbehaves in the ways a real one can: wrong numbers, HTTP errors, garbage, empty answers.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from swiftship import comms, llm


class FakeLLM(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = body["model"]
        facts = body["messages"][-1]["content"]
        assert self.headers["Authorization"] == "Bearer test-key" and self.path == "/v1/chat/completions"
        if model == "down":
            self.send_response(503)
            self.end_headers()
            return
        if model == "not-http":
            self.wfile.write(b"THIS IS NOT HTTP\r\n\r\n")
            return
        if model == "cut-off":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b'{"choices": [{"mess')
            return
        if model == "garbage":
            payload = b"<html>not json</html>"
        elif model == "empty":
            payload = json.dumps({"choices": [{"message": {"content": "   "}}]}).encode()
        else:
            lines = [line.split(". ", 1)[1] for line in facts.splitlines()[1:]]
            answer = " ".join(lines)                                   # an honest rewrite: same facts, one paragraph
            if model == "liar":
                answer = answer.replace("$2,250.00", "$2,520.00", 1)   # a transposed figure, as LLMs do
            if model == "wanderer":
                answer += " This also affected ORD-1018."               # a real order, but not this exception's
            if model == "swapper":                                      # both dates are real and belong to this order
                answer = answer.replace("promised for 09 Dec 2026 and was delivered on 15 Dec 2026", "promised for 15 Dec 2026 and was delivered on 09 Dec 2026", 1)
            if model == "miscounter":
                answer = answer.replace("6 days late.", "2 days late.", 1)        # not money, not an ID, not a date
            if model == "new-terms":
                answer = answer.replace("5% of the order value per day late, capped at 25%", "15% of the order value per day late, capped at 75%", 1)
            if model == "wordy":
                answer += " In total this could cost ten thousand dollars."        # a number with no digits in it
            if model == "summariser":
                answer = ". ".join(answer.split(". ")[:2]) + "."                   # drops most of the facts
            if model == "renamer":
                answer = answer.replace("15 Dec 2026 11:21 UTC", "December 16, 2026 at 11:21", 1)   # another notation, and a day off
            payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": answer}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture()
def fake_llm(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), FakeLLM)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}/v1/")

    def use(model):
        monkeypatch.setenv("LLM_MODEL", model)
    yield use
    server.shutdown()


def test_without_a_key_the_template_is_used(seeded, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    assert result["source"] == "template" and result["check"].ok
    assert "No LLM API key" in result["fallback_reason"]
    assert result["text"] == comms.diagnosis(seeded, "SLA-ORD-1017")["text"]


def test_a_faithful_llm_answer_is_accepted(seeded, fake_llm):
    fake_llm("honest")
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    assert result["source"] == "llm" and result["model"] == "honest" and result["check"].ok
    assert result["fallback_reason"] is None and "$2,250.00" in result["text"] and "\n" not in result["text"]


@pytest.mark.parametrize("model, reason, rejected", [
    ("liar", "did not match the database", "$2,520.00"),
    ("wanderer", "did not match the database", "ORD-1018"),
    # found by an independent review: answers whose every figure is real, yet which say something false
    ("swapper", "did not match the database", "promised for 15 Dec 2026 and was delivered on 09 Dec 2026"),
    ("miscounter", "did not match the database", "2 days late"),
    ("new-terms", "did not match the database", "15% of the order value"),
    ("wordy", "did not match the database", "ten thousand dollars"),
    ("summariser", "did not match the database", None),
    ("renamer", "did not match the database", "December 16, 2026"),
    ("down", "the API answered HTTP 503", None),
    ("garbage", "not in the expected format", None),
    ("empty", "empty answer", None),
    # ... and ways an API can fail that are not a clean HTTP error
    ("not-http", "could not be reached", None),
    ("cut-off", "could not be reached", None),
])
def test_bad_llm_answers_fall_back_to_the_template(seeded, fake_llm, model, reason, rejected):
    fake_llm(model)
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    assert result["source"] == "template" and result["check"].ok and reason in result["fallback_reason"]
    assert result["text"] == comms.diagnosis(seeded, "SLA-ORD-1017")["text"]
    if rejected:
        assert rejected in result["rejected_text"] and not result["rejected_check"].ok


def test_unreachable_api_and_simulated_failure_fall_back(seeded, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")      # nothing listens on port 9
    unreachable = llm.write_diagnosis(seeded, "BILL-INV-20022")
    assert unreachable["source"] == "template" and "could not be reached" in unreachable["fallback_reason"]
    simulated = llm.write_diagnosis(seeded, "BILL-INV-20022", simulate_failure=True)
    assert simulated["source"] == "template" and "simulated API failure" in simulated["fallback_reason"]


def test_defaults(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert llm.llm_config() == {"api_key": "k", "base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile"}


@pytest.mark.parametrize("base_url", ["api.groq.example/openai/v1", "ftp://llm.example/v1", "file:///etc/passwd"])   # no request is ever sent
def test_a_base_url_that_is_not_a_web_address_falls_back(seeded, monkeypatch, base_url):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", base_url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    assert result["source"] == "template" and result["check"].ok and result["fallback_reason"]


def test_the_reasons_for_rejecting_an_answer_are_shown(seeded, fake_llm):
    fake_llm("miscounter")
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    assert [str(p) for p in result["rejected_check"].problems] == ["line 1: 2 appears where the draft built from the database has 6"]
    fake_llm("wordy")
    result = llm.write_diagnosis(seeded, "SLA-ORD-1017")
    problems = " | ".join(str(p) for p in result["rejected_check"].problems)
    assert "'ten' is a number written in words that the draft does not use" in problems and "'thousand'" in problems

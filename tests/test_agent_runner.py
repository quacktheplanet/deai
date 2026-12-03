"""
Unit tests for application/agent_runner.py.

All network calls and sleeps are mocked — tests run instantly with no
orchestrator or inference hardware required.
"""

import argparse
import json
import os
import sys
import tempfile
from unittest.mock import MagicMock, patch, call

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "application"))

import agent_runner
from agent_runner import load_prompts, run, send_task, _send_with_retry, _504_BACKOFFS, ESTIMATED_COST_PER_TASK


# ── Helpers ────────────────────────────────────────────────────────────────────

def _args(**kwargs) -> argparse.Namespace:
    defaults = dict(
        endpoint="http://localhost:8000",
        model="any",
        budget=None,
        interval=0.0,
        api_key=None,
        loop=False,
        prompt="Test prompt",
        prompt_file=None,
        output_file=None,
    )
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


def _response(content: str = "Mock response.", tokens: int = 5) -> dict:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"total_tokens": tokens},
    }


# ── load_prompts ───────────────────────────────────────────────────────────────

def test_load_prompts_reads_lines(tmp_path):
    f = tmp_path / "prompts.txt"
    f.write_text("First prompt\nSecond prompt\n\nThird prompt\n")
    result = load_prompts(str(f))
    assert result == ["First prompt", "Second prompt", "Third prompt"]


def test_load_prompts_skips_blank_lines(tmp_path):
    f = tmp_path / "prompts.txt"
    f.write_text("\n\nOnly line\n\n")
    assert load_prompts(str(f)) == ["Only line"]


def test_load_prompts_utf8_bom(tmp_path):
    # UTF-8 BOM (EF BB BF) — written by PowerShell [System.IO.File]::WriteAllText
    path = tmp_path / "prompts.txt"
    path.write_bytes(b"\xef\xbb\xbfWhat is Python?\nName three languages.\n")
    prompts = load_prompts(str(path))
    assert prompts[0] == "What is Python?", f"BOM leaked into first prompt: {prompts[0]!r}"
    assert prompts[1] == "Name three languages."


def test_load_prompts_utf16_le(tmp_path):
    # UTF-16 LE with BOM — written by PowerShell Out-File / > redirect on Windows
    path = tmp_path / "prompts.txt"
    path.write_bytes("What is Python?\nName three languages.\n".encode("utf-16"))
    prompts = load_prompts(str(path))
    assert prompts == ["What is Python?", "Name three languages."]


# ── _send_with_retry ──────────────────────────────────────────────────────────

def _make_http_error(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://localhost:8000/v1/chat/completions")
    resp = httpx.Response(status, request=req)
    return httpx.HTTPStatusError(str(status), request=req, response=resp)


def test_send_with_retry_succeeds_first_try():
    with patch("agent_runner.send_task", return_value=_response()) as mock:
        result = _send_with_retry("http://localhost:8000", "llama3", "hi", None)
    assert result == _response()
    assert mock.call_count == 1


def test_send_with_retry_retries_on_504(monkeypatch):
    calls = iter([_make_http_error(504), _make_http_error(504), _response()])

    def fake_send(*args, **kwargs):
        val = next(calls)
        if isinstance(val, Exception):
            raise val
        return val

    monkeypatch.setattr("agent_runner.send_task", fake_send)
    monkeypatch.setattr("agent_runner.time.sleep", lambda s: None)
    result = _send_with_retry("http://localhost:8000", "llama3", "hi", None)
    assert result["choices"][0]["message"]["content"] == "Mock response."


def test_send_with_retry_exhausts_all_attempts(monkeypatch):
    call_count = {"n": 0}

    def fake_send(*args, **kwargs):
        call_count["n"] += 1
        raise _make_http_error(504)

    monkeypatch.setattr("agent_runner.send_task", fake_send)
    monkeypatch.setattr("agent_runner.time.sleep", lambda s: None)

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        _send_with_retry("http://localhost:8000", "llama3", "hi", None)

    assert exc_info.value.response.status_code == 504
    assert call_count["n"] == len(_504_BACKOFFS) + 1  # retries + final attempt


def test_send_with_retry_non_504_raises_immediately(monkeypatch):
    call_count = {"n": 0}

    def fake_send(*args, **kwargs):
        call_count["n"] += 1
        raise _make_http_error(500)

    monkeypatch.setattr("agent_runner.send_task", fake_send)
    monkeypatch.setattr("agent_runner.time.sleep", lambda s: None)

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        _send_with_retry("http://localhost:8000", "llama3", "hi", None)

    assert exc_info.value.response.status_code == 500
    assert call_count["n"] == 1  # no retries for non-504


def test_send_with_retry_503_raises_immediately(monkeypatch):
    call_count = {"n": 0}

    def fake_send(*args, **kwargs):
        call_count["n"] += 1
        raise _make_http_error(503)

    monkeypatch.setattr("agent_runner.send_task", fake_send)
    monkeypatch.setattr("agent_runner.time.sleep", lambda s: None)

    with pytest.raises(httpx.HTTPStatusError):
        _send_with_retry("http://localhost:8000", "llama3", "hi", None)

    assert call_count["n"] == 1


# ── send_task ──────────────────────────────────────────────────────────────────

def test_send_task_sets_content_type():
    with patch("agent_runner.httpx.Client") as MockClient:
        mock_resp = MagicMock()
        mock_resp.json.return_value = _response()
        MockClient.return_value.__enter__.return_value.post.return_value = mock_resp

        send_task("http://localhost:8000", "llama3", "hi", None)

        _, kwargs = MockClient.return_value.__enter__.return_value.post.call_args
        assert kwargs["headers"]["Content-Type"] == "application/json"


def test_send_task_adds_auth_header_when_key_provided():
    with patch("agent_runner.httpx.Client") as MockClient:
        mock_resp = MagicMock()
        mock_resp.json.return_value = _response()
        MockClient.return_value.__enter__.return_value.post.return_value = mock_resp

        send_task("http://localhost:8000", "llama3", "hi", "mykey")

        _, kwargs = MockClient.return_value.__enter__.return_value.post.call_args
        assert kwargs["headers"]["Authorization"] == "Bearer mykey"


def test_send_task_no_auth_header_when_no_key():
    with patch("agent_runner.httpx.Client") as MockClient:
        mock_resp = MagicMock()
        mock_resp.json.return_value = _response()
        MockClient.return_value.__enter__.return_value.post.return_value = mock_resp

        send_task("http://localhost:8000", "llama3", "hi", None)

        _, kwargs = MockClient.return_value.__enter__.return_value.post.call_args
        assert "Authorization" not in kwargs["headers"]


# ── run() — single prompt, no loop ────────────────────────────────────────────

def test_run_single_prompt_completes_one_task():
    with patch("agent_runner.send_task", return_value=_response()) as mock_send, \
         patch("agent_runner.time.sleep"):
        run(_args(prompt="Hello", interval=0.0))

    mock_send.assert_called_once()
    _, kwargs = mock_send.call_args if mock_send.call_args.kwargs else (mock_send.call_args[0], {})
    args_pos = mock_send.call_args[0]
    assert args_pos[2] == "Hello"


def test_run_multiple_prompts_run_in_order(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("First\nSecond\nThird\n")
    calls = []

    def fake_send(endpoint, model, prompt, api_key):
        calls.append(prompt)
        return _response(prompt)

    with patch("agent_runner.send_task", side_effect=fake_send), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt=None, prompt_file=str(f), interval=0.0))

    assert calls == ["First", "Second", "Third"]


def test_run_warns_on_unencrypted_remote_endpoint(capsys):
    with patch("agent_runner.send_task", return_value=_response()),          patch("agent_runner.time.sleep"):
        run(_args(endpoint="http://10.0.0.5:8000"))
    assert "not encrypted" in capsys.readouterr().err


def test_run_no_warning_for_https_or_localhost(capsys):
    for endpoint in ("https://orchestrator.example.com", "http://localhost:8000"):
        with patch("agent_runner.send_task", return_value=_response()),              patch("agent_runner.time.sleep"):
            run(_args(endpoint=endpoint))
    assert "not encrypted" not in capsys.readouterr().err


# ── run() — loop mode ──────────────────────────────────────────────────────────

def test_run_loop_cycles_prompts_until_budget():
    call_count = {"n": 0}

    def fake_send(*a, **kw):
        call_count["n"] += 1
        return _response()

    # budget = 25, cost = 10 per task → pauses after 3rd task (30 >= 25)
    # mock sleep raises KeyboardInterrupt on first call (budget pause)
    with patch("agent_runner.send_task", side_effect=fake_send), \
         patch("agent_runner.time.sleep", side_effect=KeyboardInterrupt):
        run(_args(prompt="Hi", loop=True, budget=25.0, interval=0.0))

    assert call_count["n"] == 3


# ── run() — budget enforcement ────────────────────────────────────────────────

def test_run_stops_at_budget():
    sent = {"n": 0}

    def fake_send(*a, **kw):
        sent["n"] += 1
        return _response()

    # budget = 10 = exactly one task; second iteration hits budget pause
    with patch("agent_runner.send_task", side_effect=fake_send), \
         patch("agent_runner.time.sleep", side_effect=[None, KeyboardInterrupt]):
        run(_args(prompt="Hi", loop=True, budget=10.0, interval=1.0))

    assert sent["n"] == 1


def test_run_unlimited_budget_runs_all_prompts(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("A\nB\nC\n")
    sent = []

    def fake_send(ep, model, prompt, key):
        sent.append(prompt)
        return _response()

    with patch("agent_runner.send_task", side_effect=fake_send), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt=None, prompt_file=str(f), budget=None, interval=0.0))

    assert sent == ["A", "B", "C"]


# ── run() — output file ───────────────────────────────────────────────────────

def test_run_writes_output_file(tmp_path):
    out = tmp_path / "out.jsonl"

    with patch("agent_runner.send_task", return_value=_response("Answer.", 7)), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt="Question?", output_file=str(out), interval=0.0))

    lines = out.read_text().strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["prompt"] == "Question?"
    assert record["response"] == "Answer."
    assert record["tokens"] == 7
    assert record["task"] == 1


def test_run_appends_multiple_records(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("A\nB\n")
    out = tmp_path / "out.jsonl"

    with patch("agent_runner.send_task", return_value=_response()), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt=None, prompt_file=str(f), output_file=str(out), interval=0.0))

    lines = out.read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["task"] == 1
    assert json.loads(lines[1])["task"] == 2


# ── run() — error handling ────────────────────────────────────────────────────

def test_run_handles_503_without_crashing():
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    err = httpx.HTTPStatusError("503", request=MagicMock(), response=mock_resp)

    call_count = {"n": 0}

    def fake_send(*a, **kw):
        call_count["n"] += 1
        raise err

    with patch("agent_runner.send_task", side_effect=fake_send), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt="Hi", interval=0.0))

    assert call_count["n"] == 1  # tried once, failed, moved on


def test_run_handles_generic_error_without_crashing():
    with patch("agent_runner.send_task", side_effect=Exception("network down")), \
         patch("agent_runner.time.sleep"):
        run(_args(prompt="Hi", interval=0.0))  # should not raise

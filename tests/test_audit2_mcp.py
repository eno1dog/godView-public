"""Regression tests for MCP request validation and error replies."""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import godclient  # noqa: E402
import godsimple  # noqa: E402
import godview_mcp  # noqa: E402


def replies(monkeypatch, fn):
    out = io.StringIO()
    monkeypatch.setattr(godview_mcp.sys, "stdout", out)
    fn()
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_bad_requests_and_params_get_json_rpc_errors(monkeypatch):
    ctx = {"mode": "easy", "client": None, "easy": None}
    msgs = replies(monkeypatch, lambda: [
        godview_mcp.handle(ctx, ["not", "an", "object"]),
        godview_mcp.handle(ctx, {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []}),
        godview_mcp.handle(ctx, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": 3, "arguments": {}}}),
        godview_mcp.handle(ctx, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "overview", "arguments": []}}),
    ])
    assert len(msgs) == 4
    assert msgs[0]["id"] is None and msgs[0]["error"]["code"] == -32600
    assert msgs[1]["id"] == 1 and msgs[1]["error"]["code"] == -32602
    assert msgs[2]["id"] == 2 and msgs[2]["error"]["code"] == -32602
    assert msgs[3]["id"] == 3 and msgs[3]["error"]["code"] == -32602


def test_full_mode_tool_failures_become_tool_errors_not_crashes(monkeypatch):
    ctx = {"mode": "full", "client": object(), "easy": None}

    def fail_god(*a, **k):
        raise godclient.GodError(403, "observer-only")

    monkeypatch.setattr(godclient, "call_tool", fail_god)
    msgs = replies(monkeypatch, lambda: godview_mcp.handle(ctx, {"id": 1, "method": "tools/call", "params": {"name": "godview_digest", "arguments": {}}}))
    assert msgs[0]["result"]["isError"] is True and "error 403: observer-only" in msgs[0]["result"]["content"][0]["text"]

    def broken(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(godclient, "call_tool", broken)
    msgs = replies(monkeypatch, lambda: godview_mcp.handle(ctx, {"id": 2, "method": "tools/call", "params": {"name": "godview_digest", "arguments": {}}}))
    assert msgs[0]["result"]["isError"] is True and "internal error (RuntimeError): kaboom" in msgs[0]["result"]["content"][0]["text"]


def test_easy_run_turns_unexpected_exceptions_into_advice_and_forgives_bad_arguments():
    def boom():
        raise RuntimeError("surprise")

    e = SimpleNamespace(overview=boom, help=lambda: "help ok", _explain=lambda err: str(err))
    assert godsimple.run(e, "overview", {}) == "Internal error (RuntimeError): surprise. Nothing was done; check overview or tell the human."
    assert godsimple.run(e, "help", ["not", "a", "dict"]) == "help ok"


def test_main_answers_bad_json_and_keeps_serving(monkeypatch):
    class Dummy:
        name = "dummy"

        def release(self):
            pass

    monkeypatch.setattr(godview_mcp.godclient, "Client", Dummy)
    monkeypatch.setattr(godview_mcp.sys, "argv", ["godview_mcp.py"])
    monkeypatch.setattr(godview_mcp.sys, "stdin", io.StringIO('{bad\n[]\n{"jsonrpc":"2.0","id":7,"method":"ping"}\n'))
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(godview_mcp.sys, "stdout", out)
    monkeypatch.setattr(godview_mcp.sys, "stderr", err)
    godview_mcp.main()
    msgs = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(msgs) == 3
    assert msgs[0]["id"] is None and msgs[0]["error"]["code"] == -32700 and "invalid JSON" in msgs[0]["error"]["message"]
    assert msgs[1]["id"] is None and msgs[1]["error"]["code"] == -32600
    assert msgs[2] == {"jsonrpc": "2.0", "id": 7, "result": {}} and "bad message" in err.getvalue()

"""Keep every test independent of what happens to be running on the computer that runs them."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.pop("GODVIEW_DATA", None)            # a real hub's data folder is never used by a test


@pytest.fixture(autouse=True)
def no_real_opencode(monkeypatch):
    import beacon
    import doctor
    import godsimple
    import server
    monkeypatch.setattr(godsimple, "PERSON", None)                                     # not the name or prefixes saved on this computer
    monkeypatch.setattr(server.gitview, "PREFIX_FILE", os.devnull)
    server.gitview.know_prefixes()
    monkeypatch.setattr(server.starts, "RELAY_MACHINES", ("horizon-llm",))             # the roles the made-up machines in the tests have
    monkeypatch.setattr(server.starts, "PROTECTED_NAMES", ("home-dashboard", "hermes-agent", "godview", "herdr-web", ".hermes"))
    for k, v in (("PROVIDER", "horizon-gpu"), ("DEFAULT_MODEL", "glm-5.3"), ("LABEL", "Horizon GPU"), ("FALLBACK_MODELS", ["glm-5.3"]),
                 ("CONFIG", "/nonexistent/opencode.json"), ("CHECK_URL", ""), ("NOTE", "")):       # never this computer's own OpenCode config
        monkeypatch.setattr(server.spinup, k, v)
    monkeypatch.setattr(doctor, "_herdr", lambda *a, **k: (False, ""))                       # never this computer's own herdr, agents or settings
    monkeypatch.setattr(doctor, "installed", lambda *a: [])
    monkeypatch.setattr(beacon, "_scan", lambda: SimpleNamespace(session_info=lambda ids: {}, discover=lambda mapped: []))
    monkeypatch.setattr(beacon, "_all_past", lambda exclude: [])
    monkeypatch.setattr(server, "past_local", lambda: [])
    monkeypatch.setattr(server, "usage_local", lambda: None)
    monkeypatch.setattr(server, "usage_other_local", lambda: None)
    monkeypatch.setattr(beacon, "_usage", lambda st, now: None)
    monkeypatch.setattr(beacon, "_tools", lambda st, now: None)
    monkeypatch.setattr(beacon, "_hw", lambda st, now: None)                        # never sample this computer's real hardware
    server.HW_HIST.clear()
    monkeypatch.setattr(server, "tools_local", lambda: None)
    monkeypatch.setattr(beacon, "known_dirs", lambda: [])
    monkeypatch.setattr(server, "HIDDEN_PAST_FILE", __import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-hidden-past-{__import__('os').getpid()}.json")
    monkeypatch.setattr(server, "LOOPS_FILE", __import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-loops-{__import__('os').getpid()}.json")
    server.LOOPS.clear()
    monkeypatch.setattr(server, "RULES_FILE", __import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-rules-{__import__('os').getpid()}.json")
    server.RULES_FIRED.clear()
    server.RULES_TRIED.clear()
    try:
        server.RULES_FILE.unlink()
    except OSError:
        pass
    monkeypatch.setattr(server, "ALERTS", __import__("alerts").Alerts(__import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-alerts-{__import__('os').getpid()}.json", post=lambda *a: None, background=False))
    server.ALERTS.set(clear=True)
    import webpush
    monkeypatch.setattr(server, "PUSH", webpush.WebPush(__import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-push-{__import__('os').getpid()}.json", transport=lambda *a: 201, background=False))
    monkeypatch.setattr(server, "ROOTS_FILE", __import__("pathlib").Path(__import__("tempfile").gettempdir()) / f"godview-test-roots-{__import__('os').getpid()}.json")
    monkeypatch.setattr(beacon, "_all_terminals", lambda mapped: [])               # never report the real Claude Code / Codex running on this computer
    monkeypatch.setattr(server, "discovered_local", lambda: [])


def pytest_addoption(parser):
    parser.addoption("--update-baseline", action="store_true", help="record tests/fixtures/baseline.json again (see test_baseline.py)")

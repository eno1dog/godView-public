"""The list of coding tools godView knows, and that gv shows a tool it only knows the basics of."""
import importlib.machinery
import importlib.util
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import agents

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_every_herdr_kind_is_listed_once_with_a_badge():
    ids = [k[0] for k in agents.KINDS]
    assert len(ids) == len(set(ids)) == 23
    assert {"gemini", "pi", "cursor", "copilot", "amp", "droid", "qwen"} <= set(ids)
    assert len({agents.badge(t) for t in agents.ALL}) == len(agents.ALL)          # no two share a badge
    assert all(len(agents.badge(x)) == 1 for x in agents.ALL)
    assert agents.badge("something-new") == "S" and agents.name("something-new") == "something-new"


def test_three_are_full_and_the_rest_basic():
    assert agents.FULL == ("claude", "codex", "opencode")
    assert agents.is_full("claude") and not agents.is_full("gemini")
    assert len(agents.TOP) == 10 and set(agents.FULL) <= set(agents.TOP)


def test_only_tools_with_a_safe_command_name_are_offered_to_start():
    s = agents.startable()
    assert "gemini" in s and "claude" in s
    for risky in ("maki", "omp"):
        assert risky not in s and agents.exe(risky) is None
    for risky in ("amp", "droid", "kilo"):                  # offered only where `find` can prove the program
        assert risky in agents.PROOF and agents.exe(risky) is None and agents.find(risky, lambda n: "/bin/" + n) is None


def test_pi_counts_only_when_the_program_really_is_pi(tmp_path):
    real = tmp_path / "node_modules" / "pi-coding-agent" / "cli.js"
    real.parent.mkdir(parents=True)
    real.write_text("")
    (tmp_path / "pi").symlink_to(real)
    other = tmp_path / "other-pi"
    other.write_text("")
    assert "pi" in agents.startable()
    assert agents.find("pi", lambda n: str(tmp_path / "pi")) and agents.find("pi", lambda n: str(other)) is None
    assert agents.find("pi", lambda n: None) is None
    assert agents.find("kiro", lambda n: "/bin/" + n) == "/bin/kiro-cli" and agents.find("hermes", lambda n: "/bin/" + n) == "/bin/hermes"
    assert agents.find("amp", lambda n: "/bin/" + n) is None and agents.find("nonsense", lambda n: "/bin/" + n) is None


def test_nothing_new_is_called_checked_until_someone_has_run_it():
    assert agents.checked("droid") is None and agents.checked("amp") is None and agents.checked("grok") is None
    assert agents.checked("copilot")[1] == "2026-12-29" and agents.checked("agy")[1] == "2026-12-29"
    assert agents.checked("claude")[0].startswith("herdr")


def test_gv_lists_a_gemini_session_and_badges_it():
    loader = importlib.machinery.SourceFileLoader("gvmod_agents", os.path.join(ROOT, "gv"))
    spec = importlib.util.spec_from_loader("gvmod_agents", loader)
    gv = importlib.util.module_from_spec(spec)
    loader.exec_module(gv)
    assert "gemini" in gv.AGENT_TOOLS and gv.BADGE["gemini"] == "G"
    cfg = {"skip": [], "short": {}, "local": "laptop"}
    rows = gv.session_rows([{"id": "w1:p1", "tool": "gemini", "status": "working", "cwd": "/home/a/shop"}], "laptop", cfg)
    assert [r["tool"] for r in rows] == ["gemini"]
    assert gv.session_rows([{"id": "w1:p2", "tool": "bash", "status": "idle", "cwd": "/home/a"}], "laptop", cfg) == []


def test_gv_shows_the_name_given_in_the_app_not_the_workspace_label():
    loader = importlib.machinery.SourceFileLoader("gvmod_names", os.path.join(ROOT, "gv"))
    spec = importlib.util.spec_from_loader("gvmod_names", loader)
    gv = importlib.util.module_from_spec(spec)
    loader.exec_module(gv)
    a = {"id": "mac/w1:p1", "workspace": "mac / shop", "cwd": "/work/shop", "given": "  Checkout   rewrite "}
    assert gv.project_of(a) == "Checkout rewrite"
    assert gv.project_of({**a, "given": ""}) == "shop"
    assert gv.project_of({**a, "given": None}) == "shop"


def test_a_tool_outside_a_services_short_path_is_found(monkeypatch, tmp_path):
    real = tmp_path / ".npm-global" / "lib" / "node_modules" / "droid" / "bin" / "droid"
    real.parent.mkdir(parents=True)
    real.write_text("")
    real.chmod(0o755)
    (tmp_path / ".npm-global" / "bin").mkdir()
    for n in ("droid", "amp", "qwen"):
        (tmp_path / ".npm-global" / "bin" / n).symlink_to(real)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert agents.find("qwen") and agents.find("droid")
    assert agents.find("amp") is None                       # the name is there, but it is some other program

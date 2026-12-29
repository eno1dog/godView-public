"""Tests for the safety-critical, pure parts of herdr-web. No herdr, network or browser needed.

Run:  python3 -m pytest tests -q
Anything that would call the real `herdr` CLI is replaced with a fake.
"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402
import spinup  # noqa: E402

ESC = "\x1b"


# ---------- permission prompt parsing ----------
def screen(selected):
    """A synthetic OpenCode permission screen (plain text + ANSI) with option `selected` highlighted."""
    plain = "\n".join([
        "  ┃  △ Permission required",
        "  ┃    → Read rag/.env",
        "  ┃",
        "  ┃  Path: rag/.env",
        "  ┃",
        "  ┃   Allow once   Allow always   Reject          ctrl+f fullscreen",
    ])
    hi, lo = f"{ESC}[48;2;255;202;133m", f"{ESC}[48;2;21;20;27m"
    names = ["Allow once", "Allow always", "Reject"]
    seg = lambda i, n: f"{ESC}[0m{hi if i == selected else lo}{n}"
    ansi_opts = f"{ESC}[0m{lo}  ".join(seg(i, n) for i, n in enumerate(names))
    ansi = plain.replace(plain.splitlines()[-1], f"  ┃   {ansi_opts}{ESC}[0m")
    return plain, ansi


@pytest.mark.parametrize("sel", [0, 1, 2])
def test_parse_prompt_finds_highlighted_option(sel):
    pr = server.parse_prompt(*screen(sel))
    assert pr["options"] == ["Allow once", "Allow always", "Reject"]
    assert pr["selected"] == sel
    assert "→ Read rag/.env" in pr["summary"]


def test_parse_prompt_none_when_no_prompt():
    assert server.parse_prompt("just some output\nmore output", "just some output") is None


def test_prompt_signature_changes_with_request():
    a = server.parse_prompt(*screen(0))["sig"]
    plain, ansi = screen(0)
    b = server.parse_prompt(plain.replace("rag/.env", "notes.txt"), ansi.replace("rag/.env", "notes.txt"))["sig"]
    assert a != b


def test_parse_prompt_unreadable_highlight_is_none_not_a_guess():
    plain, _ = screen(0)
    pr = server.parse_prompt(plain, plain)          # no colour info at all
    assert pr["selected"] is None


# ---------- permission action ----------
class FakeHandler:
    def __init__(self):
        self.sent = None
    def _send(self, code, body, ctype=None):
        self.sent = (code, body)


def run_permission(monkeypatch, prompt, args, keys_log):
    now = dict(prompt) if prompt else None                                        # the highlight follows the arrow keys

    def herdr(*a, **k):
        keys_log.append(a)
        now["selected"] += sum({"down": 1, "right": 1, "up": -1, "left": -1}.get(x, 0) for x in a[3:])
        return True, ""
    monkeypatch.setattr(server, "read_prompt", lambda pane: now)
    monkeypatch.setattr(server, "herdr", herdr)
    h = FakeHandler()
    server._permission(h, args)
    return h.sent


def test_permission_moves_highlight_then_confirms(monkeypatch):
    log = []
    pr = server.parse_prompt(*screen(0))
    code, body = run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": "reject", "sig": pr["sig"]}, log)
    assert code == 200 and body["ok"]
    assert log == [("pane", "send-keys", "w1:p1", "right", "right"), ("pane", "send-keys", "w1:p1", "enter")]


def test_permission_allow_once_from_reject_goes_left(monkeypatch):
    log = []
    pr = server.parse_prompt(*screen(2))
    run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": "once", "sig": pr["sig"]}, log)
    assert log == [("pane", "send-keys", "w1:p1", "left", "left"), ("pane", "send-keys", "w1:p1", "enter")]


def test_permission_refuses_stale_signature(monkeypatch):
    log = []
    pr = server.parse_prompt(*screen(0))
    code, _ = run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": "once", "sig": "stale"}, log)
    assert code == 409 and log == []                # nothing pressed


def test_permission_refuses_when_no_prompt(monkeypatch):
    log = []
    code, _ = run_permission(monkeypatch, None, {"pane": "w1:p1", "choice": "once", "sig": "x"}, log)
    assert code == 409 and log == []


def test_permission_refuses_unknown_highlight(monkeypatch):
    log = []
    plain, _ = screen(0)
    pr = server.parse_prompt(plain, plain)
    code, _ = run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": "once", "sig": pr["sig"]}, log)
    assert code == 409 and log == []


def test_permission_rejects_bad_input(monkeypatch):
    log = []
    pr = server.parse_prompt(*screen(0))
    for bad in ({"pane": "w1:p1; ls", "choice": "once", "sig": pr["sig"]}, {"pane": "w1:p1", "choice": "delete", "sig": pr["sig"]}, {}):
        code, _ = run_permission(monkeypatch, pr, bad, log)
        assert code == 400
    assert log == []


# ---------- output filtering ----------
def test_tail_lines_drops_chrome_and_borders():
    text = "\n".join([
        "     First real line of output",
        "  ┃",
        "     Second real line",
        "     ▣  Plan · GLM 5.3 · 9.9s",
        "  ┃  Plan · GLM 5.3 Horizon GPU LLM Service",
        "  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀",
        "   /Users/me/proj                 13.1K  ctrl+p commands",
    ])
    assert server.tail_lines(text) == ["First real line of output", "Second real line"]


def test_tail_lines_ignores_message_timestamps():
    text = "     real output line\n  ┃  Do the thing\n  ┃  2:30 PM\n  ┃\n     9:05 am\n"
    assert server.tail_lines(text) == ["real output line", "Do the thing"]     # a time on its own is not output


def test_tail_lines_keeps_only_the_last_n():
    text = "\n".join(f"line {i}" for i in range(50))
    out = server.tail_lines(text)
    assert len(out) == server.TAIL_LINES and out[-1] == "line 49"


# ---------- request validation ----------
@pytest.mark.parametrize("bad", ["w1:p1; rm -rf ~", "", "a b", "../x", "x" * 80, None, 5])
def test_need_id_rejects(bad):
    with pytest.raises(ValueError):
        server.need_id(bad)


def test_need_id_accepts_pane_ids():
    assert server.need_id("w4:p3") == "w4:p3"


def test_send_keys_validates_every_key():
    ok = server.OPS["send_keys"]({"pane": "w1:p1", "keys": ["enter", "ctrl+c", "up"]})
    assert ok == ["pane", "send-keys", "w1:p1", "enter", "ctrl+c", "up"]
    with pytest.raises(ValueError):
        server.OPS["send_keys"]({"pane": "w1:p1", "keys": ["enter", "rm -rf"]})


def test_send_prompt_passes_text_as_one_argument():
    argv = server.OPS["send_prompt"]({"pane": "w1:p1", "text": "--do; echo $HOME `x`"})
    assert argv == ["pane", "run", "w1:p1", "--do; echo $HOME `x`"]


def test_agent_start_rejects_unknown_kind():
    with pytest.raises(ValueError):
        server.OPS["agent_start"]({"name": "a", "kind": "bash; x", "pane": "w1:p1"})


def test_unknown_op_is_not_defined():
    assert "shell" not in server.OPS and "exec" not in server.OPS


# ---------- files: home restriction and new_project ----------
@pytest.fixture
def home_tmp():
    d = tempfile.mkdtemp(dir=server.HOME, prefix="hw-pytest-")
    yield Path(d)
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def test_home_dir_refuses_outside_home():
    for p in ["/etc", "/tmp", "~/../..", "/"]:
        with pytest.raises(ValueError):
            server.home_dir(p)


def test_home_dir_refuses_symlink_escape(home_tmp):
    link = home_tmp / "escape"
    link.symlink_to("/etc")
    with pytest.raises(ValueError):
        server.home_dir(link)


@pytest.fixture
def fake_workspace(monkeypatch):
    calls = []
    def fake(*a, **k):
        calls.append(a)
        return True, {"result": {"workspace": {"workspace_id": "wX"}}}
    monkeypatch.setattr(server, "herdr", fake)
    return calls


def test_new_project_creates_files_and_workspace(home_tmp, fake_workspace):
    r = server.new_project({"name": "demo app", "parent": str(home_tmp), "git": False, "readme": True, "agents_md": True, "count": 0})
    p = home_tmp / "demo app"
    assert (p / "README.md").read_text() == "# demo app\n"
    assert "demo app" in (p / "AGENTS.md").read_text()
    assert r["workspace"] == "wX" and fake_workspace and fake_workspace[0][:2] == ("workspace", "create")


def test_new_project_never_overwrites(home_tmp, fake_workspace):
    (home_tmp / "exists").mkdir()
    (home_tmp / "exists" / "keep.txt").write_text("precious")
    with pytest.raises(ValueError):
        server.new_project({"name": "exists", "parent": str(home_tmp), "count": 0})
    assert (home_tmp / "exists" / "keep.txt").read_text() == "precious"


@pytest.mark.parametrize("name", ["../x", "a/b", ".hidden", "", " ", "x;rm", "a" * 70, "trailing."])
def test_new_project_rejects_bad_names(home_tmp, fake_workspace, name):
    with pytest.raises(ValueError):
        server.new_project({"name": name, "parent": str(home_tmp), "count": 0})
    assert list(home_tmp.iterdir()) == []


def test_new_project_rejects_parent_outside_home(fake_workspace):
    with pytest.raises(ValueError):
        server.new_project({"name": "x", "parent": "/tmp", "count": 0})


def test_new_project_rejects_bad_agent_count(home_tmp, fake_workspace):
    with pytest.raises(ValueError):
        server.new_project({"name": "x", "parent": str(home_tmp), "count": 99})


# ---------- broadcast ----------
class Rec:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)
    def __call__(self, *a):
        self.calls.append(a)
        return (a[2] not in self.fail), ("boom" if a[2] in self.fail else "")


ST = {"a": "idle", "b": "working", "c": "blocked", "d": "done"}


def test_broadcast_sends_text_to_each_and_skips_blocked():
    r = Rec()
    out = server.broadcast({"panes": ["a", "b", "c", "d"], "text": "hello"}, ST, r)
    assert out["sent"] == ["a", "b", "d"]
    assert out["skipped"] == [{"pane": "c", "reason": "waiting on a permission prompt: answer it first"}]
    assert r.calls == [("pane", "run", p, "hello") for p in ["a", "b", "d"]]      # nothing typed into the blocked pane


def test_broadcast_keys_reach_blocked_panes_too():
    r = Rec()
    out = server.broadcast({"panes": ["a", "c"], "keys": ["esc"]}, ST, r)
    assert out["sent"] == ["a", "c"] and r.calls[1] == ("pane", "send-keys", "c", "esc")


def test_broadcast_never_sends_approving_keys_to_blocked_panes():
    r = Rec()
    out = server.broadcast({"panes": ["a", "c"], "keys": ["enter"]}, ST, r)
    assert out["sent"] == ["a"] and out["skipped"][0]["pane"] == "c" and len(r.calls) == 1


def test_broadcast_reports_gone_and_failed_panes_and_dedupes():
    r = Rec(fail={"b"})
    out = server.broadcast({"panes": ["a", "a", "b", "zz"], "text": "x"}, ST, r)
    assert out["sent"] == ["a"] and len(r.calls) == 2
    assert {s["pane"]: s["reason"] for s in out["skipped"]} == {"b": "boom", "zz": "no longer exists"}


@pytest.mark.parametrize("bad", [
    {"panes": [], "text": "x"}, {"panes": [f"p{i}" for i in range(31)], "text": "x"}, {"panes": "a", "text": "x"},
    {"panes": ["a; ls"], "text": "x"}, {"panes": ["a"], "text": "   "}, {"panes": ["a"], "keys": ["rm -rf"]}, {"panes": ["a"], "keys": []}, {"panes": ["a"]},
])
def test_broadcast_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        server.broadcast(bad, ST, Rec())


def test_broadcast_needs_herdr(monkeypatch):
    monkeypatch.setattr(server, "pane_statuses", lambda: None)          # herdr cannot be asked
    r = Rec()
    with pytest.raises(ValueError, match="not reachable"):
        server.broadcast({"panes": ["a"], "text": "x"}, runner=r)
    assert r.calls == []


def test_blocked_guard():
    assert server.blocked_guard(["a", "c"], ST) == ["c"]
    assert server.blocked_guard(["a"], ST) == [] and server.blocked_guard(["a"], None) == []


# ---------- worktrees ----------
@pytest.mark.parametrize("bad", ["", "-x", "--upload-pack=x", ".hidden", "a..b", "a/", "x.lock", "a b", "a;ls", "a//b", "a/.b", "x" * 90, None, 5])
def test_branch_names_are_validated(bad):
    with pytest.raises(ValueError):
        server.need_branch(bad)


@pytest.mark.parametrize("good", ["main", "feature/login-2", "fix_1.2", "v1.0"])
def test_good_branch_names(good):
    assert server.need_branch(good) == good


def test_worktree_create_builds_a_safe_command_and_never_trusts_the_repo():
    calls = []
    def runner(*a):
        calls.append(a)
        return True, {"result": {"workspace": {"workspace_id": "wH"}, "worktree": {"path": "/h/.herdr/worktrees/r/f", "branch": "f"}, "root_pane": {"pane_id": "wH:p1"}}}
    out = server.worktree_create({"workspace": "wG", "branch": "feat/x", "base": "main", "label": "My feature", "count": 0}, runner)
    assert calls == [("worktree", "create", "--workspace", "wG", "--branch", "feat/x", "--no-focus", "--base", "main", "--label", "My feature")]
    assert "--trust-repository" not in calls[0] and "--force" not in calls[0]
    assert out == {"workspace": "wH", "path": "/h/.herdr/worktrees/r/f", "branch": "f", "agents": []}


def test_worktree_create_starts_agents_in_the_new_root_pane():
    runner = lambda *a: (True, {"result": {"workspace": {"workspace_id": "wH"}, "worktree": {"path": "/p", "branch": "b"}, "root_pane": {"pane_id": "wH:p1"}}})
    got = {}
    def starter(root, cwd, count, model, base):
        got.update(root=root, cwd=cwd, count=count, model=model, base=base); return [{"name": "b-1", "pane": root}]
    out = server.worktree_create({"workspace": "wG", "branch": "b", "count": 2, "model": "glm-5.3"}, runner, starter)
    assert got == {"root": "wH:p1", "cwd": "/p", "count": 2, "model": "glm-5.3", "base": "b"} and out["agents"][0]["name"] == "b-1"


def test_worktree_create_surfaces_herdr_refusal_and_bad_input():
    with pytest.raises(ValueError, match="herdr refused"):
        server.worktree_create({"workspace": "wG", "branch": "b"}, lambda *a: (False, "repository not trusted"))
    for bad in ({"workspace": "wG; ls", "branch": "b"}, {"workspace": "wG", "branch": "-b"}, {"workspace": "wG", "branch": "b", "count": 9}, {"workspace": "wG", "branch": "b", "base": "--x"}):
        with pytest.raises(ValueError):
            server.worktree_create(bad, lambda *a: (True, {}))


def test_worktree_remove_is_never_forced():
    assert server.OPS["worktree_remove"]({"workspace": "wH"}) == ["worktree", "remove", "--workspace", "wH"]


# ---------- time in state ----------
def test_since_for_uses_recorded_time_when_status_matches():
    panes = [{"pane_id": "a", "agent_status": "idle"}]
    assert server.since_for(panes, {"a": ["idle", 100.0]}, 500.0) == {"a": 100.0}


def test_since_for_says_now_when_status_just_changed():
    panes = [{"pane_id": "a", "agent_status": "working"}]          # sampler still has the old status
    assert server.since_for(panes, {"a": ["done", 100.0]}, 500.0) == {"a": 500.0}


def test_since_for_new_pane_and_missing_status():
    panes = [{"pane_id": "n"}, {"pane_id": "u", "agent_status": None}]
    assert server.since_for(panes, {"u": ["unknown", 7.0]}, 500.0) == {"n": 500.0, "u": 7.0}


# ---------- activity feed ----------
WS = [{"workspace_id": "w1", "label": "proj"}]


def pane(pid, status, **kw):
    return {"pane_id": pid, "agent_status": status, "agent": "opencode", "workspace_id": "w1", "terminal_title_stripped": "Task", **kw}


def test_activity_records_a_state_change():
    ev = server.activity_events({"a": "working"}, [pane("a", "blocked")], WS, 10.0)
    assert len(ev) == 1
    e = ev[0]
    assert (e["pane"], e["from"], e["to"], e["workspace"], e["title"], e["t"]) == ("a", "working", "blocked", "proj", "Task", 10.0)


def test_activity_ignores_unchanged_new_and_unknown():
    prev = {"same": "idle", "was_unknown": "unknown", "now_unknown": "idle"}
    panes = [pane("same", "idle"), pane("new", "working"), pane("was_unknown", "idle"), pane("now_unknown", "unknown")]
    assert server.activity_events(prev, panes, WS, 1.0) == []


def test_activity_handles_missing_fields():
    ev = server.activity_events({"a": "idle"}, [{"pane_id": "a", "agent_status": "working"}], [], 2.0)
    assert ev[0]["agent"] == "pane" and ev[0]["workspace"] == "" and ev[0]["title"] == ""


def test_activity_ring_buffer_numbers_and_trims(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ACTIVITY_FILE", tmp_path / "activity.json")
    monkeypatch.setattr(server, "ACTIVITY", [])
    monkeypatch.setattr(server, "ACT_SEQ", [0])
    monkeypatch.setattr(server, "ACTIVITY_MAX", 3)
    server.record_activity([{"t": i, "pane": "a", "from": "idle", "to": "working"} for i in range(5)])
    assert [e["seq"] for e in server.ACTIVITY] == [3, 4, 5]          # numbered from 1, oldest trimmed
    saved = json.loads((tmp_path / "activity.json").read_text())
    assert [e["seq"] for e in saved] == [3, 4, 5]
    server.ACTIVITY[:] = []; server.ACT_SEQ[0] = 0
    server.load_activity()                                           # resumes numbering after a restart
    assert server.ACT_SEQ[0] == 5 and len(server.ACTIVITY) == 3


# ---------- OpenCode sessions (read-only DB) ----------
@pytest.fixture
def fake_db(tmp_path, monkeypatch):
    db = tmp_path / "opencode.db"
    con = sqlite3.connect(db)
    con.execute("""create table session (id text primary key, parent_id text, title text, model text, cost real,
        tokens_input int, tokens_output int, tokens_reasoning int, tokens_cache_read int,
        time_created int, time_updated int, time_archived int)""")
    rows = [
        ("ses_root", None, "Root task", json.dumps({"id": "glm-5.3"}), 0.0, 100, 20, 5, 0, 1, 10, None),
        ("ses_k1", "ses_root", "Child one (@explore subagent)", json.dumps({"id": "glm-5.3"}), 0.0, 50, 5, 0, 0, 2, 20, None),
        ("ses_k2", "ses_root", "Child two", "not json", 0.0, 1, 1, 1, 0, 3, 30, None),
        ("ses_old", "ses_root", "Archived", None, 0.0, 0, 0, 0, 0, 4, 5, 99),
        ("ses_other", None, "Unrelated", None, 0.0, 9, 9, 9, 0, 1, 1, None),
    ]
    con.executemany("insert into session values (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("create table todo (session_id text, content text, status text, priority text, position int, time_created int, time_updated int)")
    con.executemany("insert into todo values (?,?,?,?,?,?,?)", [
        ("ses_root", "write tests", "completed", "high", 0, 1, 1),
        ("ses_root", "wire the UI", "in_progress", "high", 1, 1, 1),
        ("ses_root", "update docs", "pending", "low", 2, 1, 1),
        ("ses_root", "drop the idea", "cancelled", "low", 3, 1, 1),
        ("ses_k1", "only task", "completed", "high", 0, 1, 1),
        ("ses_other", "not mine", "pending", "high", 0, 1, 1),
    ])
    con.execute("create table message (id text primary key, session_id text, time_created int, time_updated int, data text)")
    con.execute("create table part (id text primary key, message_id text, session_id text, time_created int, time_updated int, data text)")
    msgs = [
        ("m1", "ses_root", 100, json.dumps({"role": "user", "time": {"created": 100}})),
        ("m2", "ses_root", 200, json.dumps({"role": "assistant", "modelID": "glm-5.3", "time": {"created": 200, "completed": 260}})),
        ("m3", "ses_root", 300, json.dumps({"role": "user"})),
        ("m4", "ses_root", 400, json.dumps({"role": "assistant", "model": {"modelID": "qwen"}})),
        ("m5", "ses_root", 500, "not json"),
        ("mx", "ses_other", 150, json.dumps({"role": "user"})),
    ]
    con.executemany("insert into message values (?,?,?,?,?)", [(i, s, t, t, d) for i, s, t, d in msgs])
    secret_out = "HORIZON_GPU_API_KEY=0123456789abcdef0123456789abcdef"
    parts = [
        ("p1", "m1", 101, {"type": "text", "text": "please read the file"}),
        ("p2", "m2", 201, {"type": "step-start"}),
        ("p3", "m2", 202, {"type": "reasoning", "text": "thinking about it"}),
        ("p4", "m2", 203, {"type": "tool", "tool": "bash", "state": {"title": "env | grep KEY", "input": {"command": "env"}, "output": secret_out}}),
        ("p5", "m2", 204, {"type": "tool", "tool": "read", "state": {"input": {"filePath": "/a/b/c.txt"}, "output": "FILE CONTENTS SHOULD NOT APPEAR"}}),
        ("p6", "m2", 205, {"type": "text", "text": "Done. api_key=SUPERSECRETVALUE and Bearer abcdefghijklmnop1234"}),
        ("p7", "m2", 206, {"type": "patch", "hash": "h", "files": ["/x/y/a.py", "/x/y/b.py"]}),
        ("p8", "m3", 301, {"type": "text", "text": "thanks"}),
        ("p9", "m4", 401, {"type": "text", "text": "you're welcome"}),
        ("pa", "mx", 151, {"type": "text", "text": "OTHER SESSION"}),
    ]
    con.executemany("insert into part values (?,?,?,?,?,?)", [(i, m, "ses_root", t, t, json.dumps(d)) for i, m, t, d in parts])
    con.execute("insert into part values ('pbad','m4','ses_root',402,402,'{not json')")
    con.commit(); con.close()
    monkeypatch.setattr(server, "OC_DB", db)
    return db


def test_load_sessions_links_parent_and_children(fake_db):
    s = server.load_sessions({"w1:p1": "ses_root"})
    assert s["ses_root"]["parent"] is None and s["ses_root"]["model"] == "glm-5.3"
    assert s["ses_k1"]["parent"] == "ses_root" and s["ses_k1"]["tokens"]["in"] == 50
    assert s["ses_k2"]["model"] is None                      # bad JSON is tolerated
    assert s["ses_old"]["archived"] is True
    assert "ses_other" not in s                              # only panes' sessions and their descendants


def test_load_sessions_includes_task_progress(fake_db):
    s = server.load_sessions({"w1:p1": "ses_root"})
    assert s["ses_root"]["todos"] == {"done": 1, "active": 1, "pending": 1, "total": 3, "now": "wire the UI"}   # cancelled is not part of the plan
    assert s["ses_k1"]["todos"]["done"] == 1 and s["ses_k1"]["todos"]["now"] == ""
    assert s["ses_k2"]["todos"] is None                                  # a session with no task list
    assert "ses_other" not in s


def test_summarize_todos_edge_cases():
    assert server.summarize_todos([]) is None
    assert server.summarize_todos([("cancelled", "x", 0)]) is None
    long = server.summarize_todos([("in_progress", "y" * 300, 5), ("in_progress", "later", 9)])
    assert len(long["now"]) == 140 and long["active"] == 2               # the first in plan order is "now"
    assert server.summarize_todos([("pending", "b", 2), ("in_progress", "first", 0), ("completed", "c", 1)])["now"] == "first"


def test_missing_todo_table_does_not_lose_sessions(fake_db):
    import sqlite3 as _s
    con = _s.connect(fake_db); con.execute("drop table todo"); con.commit(); con.close()
    s = server.load_sessions({"w1:p1": "ses_root"})
    assert s["ses_root"]["title"] == "Root task" and s["ses_root"]["todos"] is None


def test_history_returns_the_conversation_in_order(fake_db):
    h = server.load_conversation("ses_root")
    assert [m["id"] for m in h["messages"]] == ["m1", "m2", "m3", "m4"]          # m5 (unparseable) and other sessions are not there
    assert h["total"] == 5 and h["more"] is False
    assert h["messages"][0]["role"] == "user" and h["messages"][0]["items"] == [{"t": "text", "text": "please read the file"}]
    a = h["messages"][1]
    assert a["role"] == "assistant" and a["model"] == "glm-5.3" and a["completed"] == 260
    assert [i["t"] for i in a["items"]] == ["reasoning", "tool", "tool", "text", "patch"]      # step-start dropped
    assert h["messages"][3]["model"] == "qwen"
    assert a["items"][4] == {"t": "patch", "files": ["a.py", "b.py"], "n": 2}


def test_history_never_includes_tool_output(fake_db):
    blob = json.dumps(server.load_conversation("ses_root"))
    assert "0123456789abcdef0123456789abcdef" not in blob and "FILE CONTENTS SHOULD NOT APPEAR" not in blob
    tools = [i for m in server.load_conversation("ses_root")["messages"] for i in m["items"] if i["t"] == "tool"]
    assert [t["name"] for t in tools] == ["bash", "read"] and tools[1]["summary"] == "/a/b/c.txt"


def test_history_redacts_secret_looking_text(fake_db):
    text = server.load_conversation("ses_root")["messages"][1]["items"][3]["text"]
    assert "SUPERSECRETVALUE" not in text and "abcdefghijklmnop1234" not in text and "<redacted>" in text


def test_history_pages_backwards(fake_db):
    seen, before, pages = [], None, 0
    while True:
        p = server.load_conversation("ses_root", before=before, limit=2)
        seen = [m["id"] for m in p["messages"]] + seen             # each page is older than the last
        pages += 1
        if not p["more"] or not p["oldest"] or pages > 6:
            break
        before = p["oldest"]
    assert seen == ["m1", "m2", "m3", "m4"]                          # nothing lost or repeated across pages
    first = server.load_conversation("ses_root", limit=2)
    assert first["more"] is True and [m["id"] for m in first["messages"]] == ["m4"]   # m5 is unreadable, so a page can be short


def test_history_opens_db_read_only(fake_db, monkeypatch):
    real, seen = sqlite3.connect, []
    def spy(target, *a, **k):
        seen.append((target, k)); return real(target, *a, **k)
    monkeypatch.setattr(server.sqlite3, "connect", spy)
    assert server.load_conversation("ses_root")["messages"]
    assert seen and all("mode=ro" in t and k.get("uri") is True for t, k in seen)


def test_history_other_session_and_missing_db(fake_db, tmp_path, monkeypatch):
    assert [m["id"] for m in server.load_conversation("ses_other")["messages"]] == ["mx"]
    assert server.load_conversation("nope")["messages"] == []
    monkeypatch.setattr(server, "OC_DB", tmp_path / "missing.db")
    assert server.load_conversation("ses_root") == {}


@pytest.mark.parametrize("text,gone", [
    ("HORIZON_GPU_API_KEY=abc123secret", "abc123secret"), ("token: ghp_abcdefghijklmnop12", "abcdefghijklmnop12"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload", "eyJhbGciOiJIUzI1NiJ9"), ("key sk-abcdefghijklmnopqrstu", "abcdefghijklmnopqrstu"),
    ("hash 0123456789abcdef0123456789abcdef end", "0123456789abcdef0123456789abcdef"),
])
def test_redact(text, gone):
    assert gone not in server.redact(text)


def test_redact_leaves_ordinary_text_alone():
    s = "Fixed the token counter in swarm.py (line 1482) and renamed key_map to keys."
    assert server.redact(s) == s


def test_load_sessions_caps_children(fake_db):
    s = server.load_sessions({"w1:p1": "ses_root"}, max_children=1)
    kids = [k for k, v in s.items() if v["parent"] == "ses_root"]
    assert kids == ["ses_k2"]                                # newest only


def test_load_sessions_missing_db_or_schema(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OC_DB", tmp_path / "nope.db")
    assert server.load_sessions({"p": "ses_root"}) == {}
    bad = tmp_path / "bad.db"
    sqlite3.connect(bad).execute("create table other (x int)").connection.commit()
    monkeypatch.setattr(server, "OC_DB", bad)
    assert server.load_sessions({"p": "ses_root"}) == {}


def test_load_sessions_opens_db_read_only(fake_db, monkeypatch):
    """The OpenCode DB belongs to another program: the connection must be read-only (mode=ro)."""
    real, seen = sqlite3.connect, []
    def spy(target, *a, **k):
        seen.append((target, k))
        return real(target, *a, **k)
    monkeypatch.setattr(server.sqlite3, "connect", spy)
    assert server.load_sessions({"w1:p1": "ses_root"})
    assert seen and all("mode=ro" in t and k.get("uri") is True for t, k in seen)
    # and a write attempted through such a connection is refused by SQLite itself
    con = real(f"file:{fake_db}?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("delete from session")


# ---------- spinup ----------
def test_slug_is_a_valid_agent_name():
    import re
    for label in ["My Project!", "123 start", "---", "Über Café", ""]:
        assert re.match(r"^[a-z][a-z0-9_-]{0,31}$", spinup.slug(label) or "a")


def test_spinup_rejects_unknown_model_and_bad_count(tmp_path):
    with pytest.raises(spinup.SpinupError):
        spinup.spinup(str(tmp_path), 1, "glm-5.3; rm", check_service=False)
    with pytest.raises(spinup.SpinupError):
        spinup.spinup(str(tmp_path), 9, "glm-5.3", check_service=False)
    with pytest.raises(spinup.SpinupError):
        spinup.spinup(str(tmp_path / "missing"), 1, "glm-5.3", check_service=False)


# ---------- start-up wiring ----------
def test_module_defines_each_function_once():
    """Two defs with one name silently shadow each other (main() once called the wrong load_history)."""
    import ast, collections
    tree = ast.parse(Path(server.__file__).read_text())
    names = collections.Counter(n.name for n in tree.body if isinstance(n, ast.FunctionDef))
    assert [n for n, c in names.items() if c > 1] == []


def test_main_startup_calls_resolve(monkeypatch, tmp_path):
    """Run main() up to the point where it would serve, to catch wrong-signature calls at start-up."""
    monkeypatch.setattr(server, "HISTORY_FILE", tmp_path / "h.json")
    monkeypatch.setattr(server, "ACTIVITY_FILE", tmp_path / "a.json")
    monkeypatch.setattr(sys, "argv", ["server.py", "--port", "0"])
    class Stop(Exception): pass
    class FakeSrv:
        def __init__(self, *a, **k): pass
        def serve_forever(self): raise KeyboardInterrupt
    monkeypatch.setattr(server, "HubServer", FakeSrv)
    monkeypatch.setattr(server.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    server.main()                                  # must not raise


# ---------- Claude Code approval prompts (screens captured from a real session) ----------
FIX = Path(__file__).parent / "fixtures"
fx = lambda name: (FIX / name).read_text()


@pytest.mark.parametrize("name,sel", [("claude_create_sel1.txt", 0), ("claude_create_sel2.txt", 1), ("claude_create_sel3.txt", 2)])
def test_claude_file_prompt_finds_highlight(name, sel):
    pr = server.parse_prompt(fx(name), fx(name))
    assert pr["agent"] == "claude" and pr["axis"] == "v"
    assert pr["options"] == ["Allow once", "Allow always", "Reject"] and pr["selected"] == sel
    assert pr["summary"][0] == "Do you want to create hello.txt?" and "hello.txt" in pr["summary"]


def test_claude_bash_prompt_does_not_offer_mode_switch_as_a_button():
    pr = server.parse_prompt(fx("claude_bash_sel1.txt"), "")
    assert pr["options"][0] == "Allow once" and pr["options"][1] == "Allow always" and pr["options"][3] == "Reject"
    assert pr["options"][2].startswith("Yes, and switch to auto mode")          # kept as its own words: no button, but it still counts for navigation
    assert pr["selected"] == 0 and "echo from-bash > b.txt" in pr["summary"]


def test_claude_signature_changes_with_the_request():
    a = server.parse_prompt(fx("claude_create_sel1.txt"), "")["sig"]
    b = server.parse_prompt(fx("claude_bash_sel1.txt"), "")["sig"]
    assert a != b and a == server.parse_prompt(fx("claude_create_sel2.txt"), "")["sig"]   # moving the highlight is not a new request


def test_claude_wrapped_option_labels_keep_the_count_right():
    screen = "\n".join([" Do you want to proceed?", " ❯ 1. Yes", "   2. Yes, and always allow access to /a/very/long/path/that/wraps", "      from this project", "   3. No", " Esc to cancel"])
    pr = server.parse_claude_prompt(screen)
    assert pr["options"] == ["Allow once", "Allow always", "Reject"]            # three options, not four, and Reject is index 2


@pytest.mark.parametrize("screen", [
    "no question here\n ❯ 1. Yes\n   2. No",
    " Do you want to proceed?\n ❯ 1. Yes",                                      # only one option
    " Do you want to proceed?\n ❯ 1. Yes\n   3. No",                           # numbers skip: refuse to guess
    " Do you want to proceed?\n   1. Yes\n   2. No",                           # no highlight marker is still parsed (selected None)... see next test
])
def test_claude_refuses_screens_it_cannot_count(screen):
    pr = server.parse_claude_prompt(screen)
    assert pr is None or pr["selected"] is None


def test_claude_ordinary_questions_and_other_agents_are_not_prompts():
    assert server.parse_claude_prompt("❯ Create a file\n⏺ Done.\n") is None
    assert server.parse_prompt("just a normal opencode screen\nwith text", "") is None
    pr = server.parse_prompt(*screen(0))                                          # OpenCode screens still parse as before
    assert pr["agent"] == "opencode" and pr["axis"] == "h"


@pytest.mark.parametrize("name,choice,keys", [
    ("claude_create_sel1.txt", "reject", ("down", "down", "enter")),
    ("claude_create_sel1.txt", "once", ("enter",)),
    ("claude_create_sel1.txt", "always", ("down", "enter")),
    ("claude_create_sel3.txt", "once", ("up", "up", "enter")),
    ("claude_bash_sel1.txt", "reject", ("down", "down", "down", "enter")),
])
def test_claude_permission_presses_down_or_up_then_enter(monkeypatch, name, choice, keys):
    log = []
    pr = server.parse_prompt(fx(name), "")
    code, body = run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": choice, "sig": pr["sig"]}, log)
    assert code == 200 and [k for call in log for k in call[3:]] == list(keys) and log[-1][3:] == ("enter",)


def test_claude_permission_refuses_without_a_readable_highlight(monkeypatch):
    log = []
    pr = server.parse_prompt(fx("claude_create_sel1.txt").replace("❯", " "), "")
    code, _ = run_permission(monkeypatch, pr, {"pane": "w1:p1", "choice": "once", "sig": pr["sig"]}, log)
    assert code == 409 and log == []


# ---------- audit log ----------
class FakeReq:
    client_address = ("127.0.0.1", 5555)
    headers = {"User-Agent": "TestAgent/1.0", "Referer": "http://127.0.0.1:8787/"}


def test_audit_records_actions_but_never_message_text(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    server.audit("send_prompt", {"pane": "w1:p1", "text": "my secret message"}, FakeReq())
    server.audit("permission", {"pane": "w1:p1", "choice": "once", "sig": "abc"}, FakeReq())
    server.audit("broadcast", {"panes": ["a", "b"], "keys": ["esc"]}, FakeReq())
    raw = (tmp_path / "actions.log").read_text()
    assert "my secret message" not in raw
    recs = [json.loads(l) for l in raw.splitlines()]
    assert [r["op"] for r in recs] == ["send_prompt", "permission", "broadcast"]
    assert recs[0]["text_len"] == 17 and recs[1]["choice"] == "once" and recs[1]["ip"] == "127.0.0.1" and recs[2]["panes"] == ["a", "b"]


def test_audit_survives_odd_input_and_unwritable_path(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "no" / "such" / "dir" / "actions.log")
    server.audit("x", None, FakeReq())                     # must not raise
    server.audit(None, {"pane": object(), "panes": "notalist"}, FakeReq())


def test_audit_log_stays_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "AUDIT_MAX", 2000)
    for i in range(200):
        server.audit("send_keys", {"pane": f"w1:p{i}", "keys": ["enter"]}, FakeReq())
    assert (tmp_path / "actions.log").stat().st_size < 4000


# ---------- icons and web-app manifest ----------
def test_icons_and_manifest_are_public_and_consistent(tmp_path):
    import json as _json, re as _re
    root = Path(__file__).resolve().parent.parent
    man = _json.loads((root / "manifest.webmanifest").read_text())
    assert man["display"] == "standalone" and man["start_url"] == "/godview" and man["name"] == "God View"
    sc = {x["url"]: x for x in man.get("shortcuts", [])}
    assert {"/godview/pocket#waiting", "/godview/pocket#new", "/godview/pocket#rules"} <= set(sc)
    assert all(x.get("name") and x.get("short_name") and x.get("icons") for x in sc.values())
    pman = _json.loads((root / "manifest-pocket.webmanifest").read_text())
    assert pman["display"] == "standalone" and pman["name"] == "God View Pocket"
    assert pman["id"] == pman["start_url"] == pman["scope"] == "/godview/pocket"
    psc = {x["url"]: x for x in pman.get("shortcuts", [])}
    assert {"/godview/pocket#waiting", "/godview/pocket#new", "/godview/pocket#rules"} <= set(psc)
    assert all(x.get("name") and x.get("short_name") and x.get("icons") for x in psc.values())
    assert '<link rel="manifest" href="/manifest-pocket.webmanifest">' in (root / "pocket.html").read_text()
    srcs = [i["src"] for i in man["icons"]] + [i["src"] for i in pman["icons"]]
    assert {"/icons/icon-192.png", "/icons/icon-512.png"} <= set(srcs) and any(i["purpose"] == "maskable" for i in man["icons"] + pman["icons"])
    for src in srcs:
        assert src in server.PUBLIC_STATIC and (root / server.PUBLIC_STATIC[src][0]).is_file(), src
    for n, (rel, ctype) in server.PUBLIC_STATIC.items():
        data = (root / rel).read_bytes()
        if ctype == "image/png":
            assert data[:8] == b"\x89PNG\r\n\x1a\n", n
    ico = (root / "icons/favicon.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00" and ico[22:30] == b"\x89PNG\r\n\x1a\n"
    for page in ("godview.html", "godview-docs.html", "login.html", "index.html", "pocket.html"):
        html = (root / page).read_text()
        for needle in ('rel="icon"', 'rel="apple-touch-icon"', 'rel="manifest"', 'name="theme-color"', 'name="apple-mobile-web-app-capable"'):
            assert needle in html, (page, needle)
        for href in _re.findall(r'<link rel="(?:icon|shortcut icon|apple-touch-icon|manifest)" href="([^"]+)"', html):
            assert href in server.PUBLIC_STATIC, (page, href)


def test_the_page_knows_its_build_and_the_hub_reports_the_current_one(tmp_path):
    import hashlib
    root = Path(__file__).resolve().parent.parent
    bid = server.build_id()
    assert len(bid) == 10 and bid == hashlib.sha1((root / "godview.html").read_bytes()).hexdigest()[:10]
    html = (root / "godview.html").read_text()
    assert 'name="herdr-build" content="__BUILD__"' in html and "checkBuild(mc)" in html            # the placeholder is filled in when the page is served


def test_theme_file_is_served_publicly_and_every_theme_is_complete(tmp_path):
    import re
    src = (Path(__file__).resolve().parent.parent / "godview-themes.js").read_text()
    assert "/godview-themes.js" in (Path(__file__).resolve().parent.parent / "server.py").read_text()
    rows = re.findall(r"^\s*\['([a-z0-9-]+)','[^']+',[01],((?:'#[0-9a-f]{6}',?){7,10})\]", src, re.M)
    ids = [r[0] for r in rows]
    assert len(ids) >= 20 and len(set(ids)) == len(ids) and "black" in ids
    assert "godview-themes.js" in (Path(__file__).resolve().parent.parent / "godctl").read_text()
    for page in ("godview.html", "godview-docs.html", "pocket.html"):
        assert '<script src="/godview-themes.js"></script>' in (Path(__file__).resolve().parent.parent / page).read_text()


def test_local_opencode_chat_uses_the_pane_session_when_herdr_has_none(tmp_path, monkeypatch):
    db = tmp_path / "oc.db"
    con = sqlite3.connect(db)
    con.execute("create table session (id text, parent_id text, directory text, title text, model text, tokens_input int, "
                "tokens_output int, tokens_reasoning int, time_updated int, time_archived int)")
    con.execute("insert into session values ('ses_title', null, '/w/a', 'Fix login', '{}', 0, 0, 0, 5000, null)")
    con.execute("create table session_message (id text, session_id text, type text, seq int, time_created int, data text)")
    con.executemany("insert into session_message values (?,?,?,?,?,?)", [
        ("u1", "ses_title", "user", 1, 1000, json.dumps({"text": "please run the tests"})),
        ("a1", "ses_title", "assistant", 2, 2000, json.dumps({"text": "tests pass"}))])
    con.commit(); con.close()
    monkeypatch.setattr(server, "OC_DB", db)
    pane = {"pane_id": "w1:p1", "agent": "opencode", "cwd": "/w/a", "terminal_title_stripped": "OC | Fix login", "agent_session": None}
    monkeypatch.setattr(server, "local_pane", lambda pane_id: pane)
    st, body = server.chat_view({"pane": ["w1:p1"]})
    assert st == 200 and body["tool"] == "opencode" and body["session"] == "ses_title" and body["replace"] is True
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["items"][0]["text"] == "please run the tests"
    assert body["messages"][1]["items"][0]["text"] == "tests pass"
    monkeypatch.setattr(server, "local_pane", lambda pane_id: dict(pane, cwd="/w/none", terminal_title_stripped="OC | Missing"))
    st, body = server.chat_view({"pane": ["w1:p1"]})
    assert st == 404 and "no OpenCode session" in body["error"]


def test_redact_catches_json_and_quoted_credentials():
    import transcripts
    for text, gone in (('{"api_key": "SUPERSECRETVALUE"}', "SUPERSECRETVALUE"),
                       ('config says "password": "hunter two" here', "hunter two"),
                       ("{'client_secret': 'abc def'}", "abc def")):
        assert gone not in server.redact(text), text
        assert gone not in transcripts.redact(text), text


def test_history_reads_the_newer_opencode_layout(tmp_path, monkeypatch):
    db = tmp_path / "new-opencode.db"
    con = sqlite3.connect(db)
    con.execute("create table session_message (id text primary key, session_id text, type text, seq int, time_created int, time_updated int, data text)")
    con.execute("create table session_part (message_id text, session_id text, ordinal int, type text, call_id text, time_created int, time_updated int, data text)")
    con.execute("create table part (id text primary key, message_id text, session_id text, time_created int, time_updated int, data text)")
    msgs = [
        ("m1", "s", "user", 0, 100, json.dumps({"time": {"created": 100}, "text": "please read the file"})),
        ("m5", "s", "assistant", 1, 150, json.dumps({"time": {"created": 150, "completed": 170}, "model": {"id": "old-model"}})),
        ("m2", "s", "assistant", 2, 200, json.dumps({"time": {"created": 200, "completed": 260}, "model": {"id": "glm-5.3"}, "content": []})),
        ("m3", "s", "idle", 3, 250, json.dumps({"time": {"created": 250}})),
        ("m4", "other", "assistant", 4, 300, json.dumps({"time": {"created": 300}, "text": "OTHER SESSION"})),
        ("m6", "s", "assistant", 5, 400, "not json"),
    ]
    con.executemany("insert into session_message values (?,?,?,?,?,?,?)", [(i, s, t, q, tm, tm, d) for i, s, t, q, tm, d in msgs])
    new_parts = [
        ("m2", 0, 201, {"type": "reasoning", "text": "thinking about it"}),
        ("m2", 1, 202, {"type": "tool", "id": "c1", "name": "read", "state": {"input": {"filePath": "/a/b/c.txt"}, "output": "FILE CONTENTS SHOULD NOT APPEAR"}}),
        ("m2", 2, 203, {"type": "text", "text": "Done. api_key=SUPERSECRETVALUE"}),
        ("m2", 3, 204, {"type": "patch", "files": ["/x/a.py", "/x/b.py"]}),
    ]
    con.executemany("insert into session_part values (?,?,?,?,?,?,?,?)",
                    [(mid, "s", ord_, d["type"], None, tm, tm, json.dumps(d)) for mid, ord_, tm, d in new_parts])
    con.execute("insert into part values (?,?,?,?,?,?)",
                ("p1", "m5", "s", 151, 151, json.dumps({"type": "text", "text": "from the old parts table"})))
    con.commit(); con.close()
    monkeypatch.setattr(server, "OC_DB", db)

    h = server.load_conversation("s")
    assert [m["id"] for m in h["messages"]] == ["m1", "m5", "m2"]
    assert h["total"] == 4 and h["more"] is False and h["oldest"] == 100        # total counts the unreadable row too
    assert h["messages"][0] == {"id": "m1", "role": "user", "time": 100, "completed": None, "model": None,
                               "items": [{"t": "text", "text": "please read the file"}]}
    assert h["messages"][1]["model"] == "old-model" and h["messages"][1]["completed"] == 170
    assert h["messages"][1]["items"] == [{"t": "text", "text": "from the old parts table"}]
    a = h["messages"][2]
    assert a["model"] == "glm-5.3" and a["completed"] == 260 and [i["t"] for i in a["items"]] == ["reasoning", "tool", "text", "patch"]
    assert a["items"][1]["name"] == "read" and a["items"][1]["summary"] == "/a/b/c.txt"
    blob = json.dumps(h)
    assert "FILE CONTENTS SHOULD NOT APPEAR" not in blob and "SUPERSECRETVALUE" not in blob and "OTHER SESSION" not in blob
    p1 = server.load_conversation("s", limit=2)                # m6 is unreadable, so a page can be short
    assert [m["id"] for m in p1["messages"]] == ["m2"] and p1["more"] is True and p1["oldest"] == 200
    p2 = server.load_conversation("s", before=p1["oldest"], limit=2)
    assert [m["id"] for m in p2["messages"]] == ["m1", "m5"] and p2["more"] is False

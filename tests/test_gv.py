"""gv, the terminal front door: projects live on a machine, sessions open on the machine they run on, everything goes through the hub."""
import base64
import importlib.machinery
import importlib.util
import shutil
import subprocess
from pathlib import Path

import projects

ROOT = Path(__file__).resolve().parent.parent
_l = importlib.machinery.SourceFileLoader("gv_mod", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_mod", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)
FLEET = {"hub_ssh": "homeserver", "short": {"office-laptop": "laptop", "mac-studio": "studio", "homeserver": "tserver", "horizon-llm": "hori"},
         "ssh": {"mac-studio": "my-studio", "homeserver": "homeserver", "horizon-llm": "horibox"}, "skip": ["TRUENAS"]}
CFG = {**gv.DEFAULTS, **FLEET, "local": "office-laptop"}


def test_sessions_hide_bare_shells_put_needs_you_first_and_know_their_machine():
    agents = [
        {"id": "mac-studio/wE:p1", "tool": "codex", "status": "working", "workspace": "mac-studio / Ledger", "since_s": 100},
        {"id": "office-laptop/w8:p1", "tool": "shell", "status": "unknown", "workspace": "office-laptop / AiNew"},
        {"id": "w2:p1", "tool": "claude", "status": "idle", "workspace": "homeserver / api", "since_s": 5},
        {"id": "mac-studio/wY:p1", "tool": "opencode", "status": "blocked", "workspace": "mac-studio / horror", "needs_approval": {"sig": "s"}},
        {"id": "office-laptop/oc:cc82", "tool": "claude", "status": "idle", "workspace": "office-laptop / discovered", "readonly": True},
        {"id": "TRUENAS/w1:p1", "tool": "claude", "status": "idle", "workspace": "TRUENAS / x"},
    ]
    rows = gv.session_rows(agents, "homeserver", CFG)
    assert [r["id"] for r in rows][:2] == ["mac-studio/wY:p1", "mac-studio/wE:p1"]
    by = {r["id"]: r for r in rows}
    assert "office-laptop/w8:p1" not in by and "TRUENAS/w1:p1" not in by
    assert by["w2:p1"]["machine"] == "homeserver" and by["w2:p1"]["project"] == "api"
    assert by["office-laptop/oc:cc82"]["view_only"] and not by["mac-studio/wE:p1"]["view_only"]


def test_projects_say_where_they_live_and_where_else_the_same_name_is():
    rows = gv.project_rows([{"name": "BenNew", "machine": "mac-studio", "path": "/Users/w/BenNew", "last_commit": 5},
                            {"name": "BenNew", "machine": "office-laptop", "path": "/Users/l/BenNew", "last_commit": 9},
                            {"name": "solo", "machine": "horizon-llm", "path": "/home/agent/solo"},
                            {"name": "protected", "machine": "mac-studio", "path": "/x", "can_start": False}], CFG)
    assert [(r["name"], r["machine"]) for r in rows][:2] == [("BenNew", "office-laptop"), ("BenNew", "mac-studio")]
    assert rows[0]["also"] == ["studio"] and rows[1]["also"] == ["laptop"]
    assert all(r["name"] != "protected" for r in rows)


def test_opening_runs_on_the_sessions_own_machine():
    local = gv.open_command(CFG, {"machine": "office-laptop", "pane": "wJ:p1", "tool": "claude", "project": "milkyway"})
    assert local[:2] == [gv.gvtools.LOGIN_SHELL, "-lc"] and "herdr terminal attach" in local[2] and "wJ:p1" in local[2]
    remote = gv.open_command(CFG, {"machine": "mac-studio", "pane": "wE:p1", "tool": "codex", "project": "Ledger"})
    assert remote[:3] == ["ssh", "-t", "my-studio"]
    b64 = remote[3].split("echo ")[1].split(" |")[0]
    script = base64.b64decode(b64).decode()
    assert "pane=wE:p1" in script and "--takeover" in script and "studio: codex · Ledger" in script


def test_the_attach_script_is_valid_shell_for_sh_bash_and_zsh():
    s = gv.attach_script("wE:p1", "studio: codex · it's \"quoted\"")
    for sh in filter(shutil.which, ("sh", "bash", "zsh")):
        assert subprocess.run([sh, "-n", "-c", s]).returncode == 0, sh


def test_health_flags_quiet_machines_and_bad_services():
    mach = {"local_name": "homeserver", "local_herdr": True, "local_tools": {},
            "machines": [{"machine": "mac-studio", "age": 2, "herdr_version": "0.9.5", "control": True, "tools": {"codex": {"installed": True}}},
                         {"machine": "horizon-llm", "age": 900, "services": [{"name": "work VPN", "state": "bad", "text": "sign in", "url": "http://x"}]},
                         {"machine": "TRUENAS", "age": 9999}]}
    h = gv.health(mach, {"active": "ollama", "paused": True}, CFG)
    levels = {t.split(":")[0]: l for l, t in h}
    assert levels["studio"] == "ok" and levels["hori"] == "bad"
    assert any("work VPN" in t and "http://x" in t for _, t in h)
    assert not any("TRUENAS" in t for _, t in h)
    assert any("manager" in t and "paused" in t for _, t in h)


def test_fuzzy_and_ago():
    assert gv.fuzzy("ldg", "Ledger review") and not gv.fuzzy("xyz", "Ledger")
    assert gv.ago(30) == "30s" and gv.ago(600) == "10m" and gv.ago(7200) == "2h"


def test_typed_pick_enter_on_an_empty_filter_is_not_the_default():
    items = [None, "gpt-6", "claude-opus"]
    label = lambda b: "default (what it used last)" if b is None else b
    assert gv.pick_result(None, "", items, label) == (None, True)          # Enter picks the default when nothing is typed
    assert gv.pick_result(None, None, items, label) == (None, False)       # Esc cancels
    assert gv.pick_result(None, "zzz", items, label) == (None, False)      # nothing matched: do not silently pick default
    assert gv.pick_result(None, "default", items, label) == (None, True)   # the default item itself matched the filter
    assert gv.pick_result("gpt-6", "gpt", items, label) == ("gpt-6", True)


def test_home_folder_sessions_are_told_apart_from_projects():
    assert gv.is_home_folder("/Users/user") and gv.is_home_folder("/Users/user/") and gv.is_home_folder("/home/w") and gv.is_home_folder("~")
    assert not gv.is_home_folder("/Users/user/Projects/app") and not gv.is_home_folder("/Users/user/x/y")
    assert gv.clip("abcdef", 4) == "abc…" and gv.clip("abc", 4) == "abc"


def test_lettered_workspace_ids_can_get_another_session():
    for ok in ("w1", "wC", "wAB12"):
        assert projects.WS_RE.match(ok)
    for bad in ("x1", "w", "w-1", "w123456789"):
        assert not projects.WS_RE.match(bad)


def test_quiet_sessions_fold_away_and_home_folder_sessions_get_a_name():
    rows = [{"status": "blocked", "since": 99999, "project": "a", "title": "", "tool": "codex"},
            {"status": "idle", "since": 23 * 3600, "project": "~", "title": "fix the tunnel", "tool": "claude"},
            {"status": "done", "since": 99999, "project": "~", "title": "", "tool": "codex"}]
    shown, hidden = gv.fold_quiet(rows)          # under 24h without activity: still awake
    assert [r["project"] for r in shown] == ["a", "~"] and hidden == 1
    assert gv.fold_quiet(rows, show_all=True) == (rows, 0)
    assert gv.display_name(rows[1]) == "fix the tunnel" and gv.display_name(rows[2]) == "untitled codex session"


def test_the_globe_draws_every_machine_and_flies_to_one():
    import gvglobe
    ms = [{"name": "laptop", "agents": ["working"], "labels": ["milkyway"]},
          {"name": "studio", "agents": ["blocked", "idle"], "labels": ["Ledger", "home"]}]
    far = "".join(t for row in gvglobe.frame(60, 24, 3.0, ms) for t, _ in row)
    assert "LAPTOP" in far or "STUDIO" in far
    near = gvglobe.frame(60, 24, 3.0, ms, focus="studio", zoom=1.0)
    text = "".join(t for row in near for t, _ in row)
    assert "STUDIO" in text and "Ledger" in text
    assert len(near) == 24 and all(sum(len(t) for t, _ in row) == 60 for row in near)


def test_orbits_are_true_circles_and_a_picked_machine_is_never_hidden_behind_the_planet():
    import math
    import gvglobe
    for i in range(4):
        r = gvglobe.orbit_params(i)[0]
        for a in range(0, 63, 7):
            p = gvglobe.orbit_point(i, 4, 0, a=a / 10)
            assert abs(math.dist((0, 0, 0), p) - r) < 1e-9
            assert abs(math.dist((0, 0, 0), gvglobe.view(p, 0.9)) - r) < 1e-9
    ms = [{"name": n, "agents": ["idle"], "labels": [n + "-proj"]} for n in ("laptop", "studio", "tserver", "hori")]
    for t in range(0, 120, 7):
        for m in ms:
            text = "".join(x for row in gvglobe.frame(53, 33, float(t), ms, focus=m["name"], zoom=1.0) for x, _ in row)
            assert m["labels"][0] in text, (t, m["name"])


def test_a_waiting_request_is_laid_out_whole_with_its_keys():
    import os
    import sys
    sys.path.insert(0, str(ROOT))
    import prompts
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "screens")
    pr = prompts.parse_prompt(open(os.path.join(here, "codex-approve.txt")).read(), "")
    pr["summary"].append("$ " + "x" * 300)                                   # a very long command is wrapped, never cut
    r = {"status": "blocked", "ask": pr, "view_only": False, "project": "demo", "title": "", "tool": "codex", "machine": "mac-studio"}
    assert gv.ask_kind(r) == "approval"
    lines = gv.request_lines(r, 60)
    assert sum(t.count("x") for t, st in lines if st == "cmd" and "xxxx" in t) == 300 and all(len(t) <= 60 for t, _ in lines)
    assert any("y  Yes, proceed" in t for t, _ in lines) and any("n  No, and tell Codex" in t for t, _ in lines)
    q = prompts.parse_prompt(open(os.path.join(here, "claude-question.txt")).read(), "")
    rq = dict(r, ask=q, tool="claude")
    assert gv.ask_kind(rq) == "question"
    text = [t for t, _ in gv.request_lines(rq, 80)]
    assert any("2  Green — Make the new button green." in t for t in text) and any("t  type your own answer" in t for t in text)
    assert gv.ask_kind(dict(r, status="idle")) is None and gv.ask_kind(dict(r, view_only=True)) is None
    several = dict(r, id="w1:p1", ask=prompts.parse_prompt(open(os.path.join(here, "claude-ask-several.txt")).read(), ""), tool="claude")
    text = [t for t, _ in gv.request_lines(several, 80)]
    assert any(t.startswith("  1  [x] Home") for t in text) and any(t.startswith("  2  [ ] Cart") for t in text)
    ui, sent = gv.App.__new__(gv.App), []
    ui.ask_line, ui._send_answer = lambda p, first="": first + "4", lambda r, args, said: sent.append((args, said))
    ui.do_pick(several, 1)
    assert sent == [({"choice": "options", "indexes": [0, 1, 3]}, "answered “Home, Cart, About”")]
    ui.ask_line = lambda p, first="": "9"
    ui.do_pick(several, 1)
    assert len(sent) == 1 and "numbers" in ui.msg


def test_takeover_is_asked_only_for_a_held_session_and_retried_the_way_herdr_accepts():
    script = gv.attach_script("wJ:p1", "laptop: claude · x")
    assert 'herdr terminal attach "$tid" --takeover' in script           # herdr rejects --takeover before the id
    assert "--takeover \"$tid\"" not in script
    assert "already has an attached client" in script and "taken over" in script
    assert "mktemp -t" not in script                                      # Linux mktemp needs XXX in a -t template
    assert "unset HERDR_ENV" in script                                    # never refused as a nested herdr


def test_gv_drops_herdr_variables_so_nothing_it_starts_is_nested():
    import os as _os
    assert "HERDR_ENV" not in _os.environ or _os.environ.get("HERDR_ENV") != "1"


def test_sessions_that_would_look_the_same_are_told_apart():
    rows = [{"id": "a", "project": "prototype", "title": "fix login", "tool": "opencode"},
            {"id": "b", "project": "prototype", "title": "add tests", "tool": "opencode"},
            {"id": "c", "project": "milkyway stacker", "title": "", "tool": "claude"},
            {"id": "d", "project": "milkyway stacker", "title": "", "tool": "claude"},
            {"id": "e", "project": "~", "title": "needs you: Greeting", "tool": "opencode"},
            {"id": "f", "project": "Ledger", "title": "Ledger", "tool": "codex"}]
    n = gv.list_names(rows)
    assert n["a"] == "prototype · fix login" and n["b"] == "prototype · add tests"
    assert n["c"] == "milkyway stacker" and n["d"] == "milkyway stacker 2"
    assert n["e"] == "Greeting" and n["f"] == "Ledger"


def test_titles_lose_the_tags_and_folder_tails_agents_add():
    r = {"project": "~", "tool": "codex", "cwd": "/Users/agent", "title": "Audit machine health | agent"}
    assert gv.display_name(r) == "Audit machine health"
    assert gv._title({"cwd": "/x/ForumAgent", "title": "OC | Check the proposals"}) == "Check the proposals"
    assert gv._title({"cwd": "/x", "title": "a | b"}) == "a | b"                  # a pipe that is part of the title stays


def test_h_hides_a_session_tab_shows_it_and_waiting_ones_always_show(monkeypatch):
    class A:
        pass
    app = A()
    app.lock, app.filter, app.show_all = gv.threading.Lock(), "", False
    app.state = {"hidden": ["s/w1:p1", "s/w2:p1"]}
    app.cfg = {"short": {}}
    app.rows = [{"id": "s/w1:p1", "status": "idle", "since": 1, "project": "a", "tool": "codex", "machine": "s", "title": ""},
                {"id": "s/w2:p1", "status": "blocked", "since": 1, "project": "b", "tool": "codex", "machine": "s", "title": ""},
                {"id": "s/w3:p1", "status": "working", "since": 1, "project": "c", "tool": "codex", "machine": "s", "title": ""}]
    vis = lambda: [r["id"] for r in gv.App.visible(app)]
    assert vis() == ["s/w2:p1", "s/w3:p1"] and app.n_hidden == 1                  # w2 is hidden but waiting on you: it shows
    app.show_all = True
    assert vis() == ["s/w2:p1", "s/w1:p1", "s/w3:p1"] and app.n_hidden == 0       # waiting first, then w1 (just finished: ready), then working


def test_background_automation_is_recognised():
    home = "/Users/x"
    bg = lambda **k: gv.is_background(dict({"view_only": True, "cwd": home + "/proj", "title": "Fix login"}, **k), home)
    assert bg(cwd=home + "/.forumagent")                       # hidden folder
    assert bg(cwd=home + "/work/.cache/run")                   # hidden anywhere in the path
    assert bg(title="(untitled session)") and bg(title="")     # nobody named it
    assert not bg()                                            # a real session outside herdr (like a Claude in a plain terminal)
    assert not gv.is_background({"view_only": False, "cwd": home + "/.x", "title": ""}, home)   # in herdr: you opened it


def test_background_folds_and_h_keeps_one(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(gv.gvtools, "save_state", lambda st: None)
    rows = [{"id": "a", "status": "idle", "since": 5, "view_only": True, "cwd": "/Users/x/.forumagent", "title": "", "project": ".forumagent", "tool": "opencode", "machine": "m"},
            {"id": "b", "status": "blocked", "since": 5, "view_only": True, "cwd": "/Users/x/.forumagent", "title": "", "project": ".forumagent", "tool": "opencode", "machine": "m"},
            {"id": "c", "status": "idle", "since": 5, "view_only": False, "cwd": "/Users/x/p", "title": "real", "project": "p", "tool": "claude", "machine": "m"}]
    app = type("A", (), {})()
    app.lock, app.rows, app.filter, app.show_all, app.state, app.cfg, app.msg = threading.Lock(), rows, "", False, {}, {"short": {}}, ""
    monkeypatch.setattr(gv, "is_background", lambda r, home="/Users/x": gv.UNTITLED and r["view_only"] and "/." in r["cwd"])
    ids = [r["id"] for r in gv.App.visible(app)]
    assert ids == ["b", "c"] or set(ids) == {"b", "c"}         # the waiting one still shows
    assert app.n_background == 1
    gv.App.toggle_hidden(app, rows[0])
    assert "a" in app.state["unhidden"] and "a" in [r["id"] for r in gv.App.visible(app)]


def test_the_globe_pointing_at_a_machine_is_not_focus_mode():
    """Regression: the camera's target (self.focus = a machine name) once switched focus mode on after every open."""
    class A:
        pass
    app = A()
    app.lock, app.filter, app.show_all = gv.threading.Lock(), "", True
    app.state, app.cfg = {}, {"short": {}}
    app.rows = [{"id": "s/w1:p1", "status": "working", "since": 1, "project": "a", "tool": "codex", "machine": "s", "title": ""},
                {"id": "s/w2:p1", "status": "blocked", "since": 1, "project": "b", "tool": "codex", "machine": "s", "title": ""}]
    app.focus = "mac-studio"                                         # the globe flew there
    assert len(gv.App.visible(app)) == 2
    app.focus_mode = True
    assert [r["id"] for r in gv.App.visible(app)] == ["s/w2:p1"]


def test_a_hidden_id_reused_by_a_new_session_elsewhere_is_not_hidden():
    class A:
        pass
    app = A()
    app.lock, app.filter, app.show_all = gv.threading.Lock(), "", False
    app.cfg = {"short": {}}
    app.state = {"hidden": ["s/w1:p1"], "hidden_cwd": {"s/w1:p1": "/old/project"}}
    row = {"id": "s/w1:p1", "status": "idle", "since": 60, "project": "a", "tool": "codex", "machine": "s", "title": "", "cwd": "/old/project"}
    app.rows = [row]
    assert gv.App.visible(app) == []                                 # the one you hid stays hidden
    app.rows = [dict(row, cwd="/new/thing")]
    assert len(gv.App.visible(app)) == 1                             # same id, different folder: a different session


def test_hub_text_cannot_inject_terminal_controls():
    assert gv.sanitize("ok\x1b]0;evil\x07 title") == "ok]0;evil title"
    assert gv.sanitize("a\tb\nc\x7f") == "abc"
    assert gv.sanitize(None) == ""
    assert gv.gvtools.ssh_dest("my-studio") == ["my-studio"]
    assert gv.gvtools.ssh_dest("-oProxyCommand=boom") == ["--", "-oProxyCommand=boom"]      # never read as an ssh option
    remote = gv.open_command(CFG, {"id": "m/w1:p1", "machine": "m", "pane": "w1:p1", "tool": "claude", "project": "p", "title": "", "view_only": False})
    assert remote[:2] == ["ssh", "-t"]
    assert gv.open_command(CFG, {"id": "-o/w1:p1", "machine": "-o", "pane": "w1:p1", "tool": "claude", "project": "p", "title": "", "view_only": False})[:4] == ["ssh", "-t", "--", "-o"]


def test_a_stale_row_does_not_type_into_a_reused_pane_id():
    import threading
    app = type("A", (), {})()
    app.lock = threading.Lock()
    app.rows = [{"id": "s/w1:p1", "cwd": "/new/project"}]
    assert gv.App.same_session(app, {"id": "s/w1:p1", "cwd": "/new/project"}) is True
    assert gv.App.same_session(app, {"id": "s/w1:p1", "cwd": "/old/project"}) is False
    assert gv.App.same_session(app, {"id": "s/w9:p1", "cwd": "/old/project"}) is False    # gone from the list: do not act


def test_help_does_not_need_the_hub():
    p = subprocess.run([str(ROOT / "gv"), "--help"], capture_output=True, text=True, timeout=15)
    assert p.returncode == 0 and "gv" in p.stdout.lower() and "hub" not in p.stderr.lower()


def _fake_hub(tokens, posts, refuse_with="forbidden"):
    """A hub on a free port whose page token changes each time /godview is read (like a restart); POSTs need the latest."""
    import http.server
    import json
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _out(self, code, d):
            b = json.dumps(d).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == "/godview":
                tokens.append(f"t{len(tokens)}")
                b = f'<meta name="herdr-token" content="{tokens[-1]}">'.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            else:
                self._out(200, {"ok": True})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers.get("X-Herdr-Web") != tokens[-1]:
                return self._out(403, {"error": refuse_with})
            posts.append(self.headers.get("X-Herdr-Web"))
            self._out(200, {"ok": True, "result": "sent"})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_an_action_after_a_hub_restart_gets_a_fresh_token_instead_of_forbidden():
    tokens, posts = [], []
    srv = _fake_hub(tokens, posts)
    try:
        hub = gv.Hub({**CFG, "port": srv.server_address[1]})
        assert hub.act("send_prompt", {"pane": "w1:p1", "text": "wrap up"})["ok"]
        tokens.append("after-restart")                     # the hub restarted: gv's token is stale, reads still work
        hub.get("/api/wall")
        assert hub.act("send_prompt", {"pane": "w1:p1", "text": "wrap up"})["ok"]
        assert posts == ["t0", "t2"]                       # sent once each, the second with the fresh token
    finally:
        srv.shutdown()


def test_other_refusals_are_not_retried():
    tokens, posts = [], []
    srv = _fake_hub(tokens, posts, refuse_with="laptop is observer-only")
    try:
        hub = gv.Hub({**CFG, "port": srv.server_address[1]})
        hub.connect()
        tokens.append("other")
        try:
            hub.act("send_prompt", {"pane": "w1:p1", "text": "x"})
            raise AssertionError("should have been refused")
        except gv.HubError as e:
            assert "observer-only" in str(e)
        assert len(tokens) == 2 and posts == []            # no second page fetch, nothing sent
    finally:
        srv.shutdown()


def test_tidy_expand_windows_are_read_only_viewers(tmp_path, monkeypatch):
    monkeypatch.setattr(gv.sys, "platform", "linux")
    assert gv.pop_out(CFG, {}, viewer=True) == (False, "separate windows need macOS with iTerm2: press Enter to open it here")
    monkeypatch.setattr(gv.sys, "platform", "darwin")
    monkeypatch.setattr(gv, "HOME", str(tmp_path))
    ran = []
    monkeypatch.setattr(gv.subprocess, "run", lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "41\n", ""))
    monkeypatch.setattr(gv.gvtools, "popped_save", lambda d: None)
    monkeypatch.setattr(gv.gvtools, "popped_load", lambda: {})
    local = {"id": "w3:p1", "machine": "office-laptop", "pane": "w3:p1", "tool": "claude", "project": "p", "title": "", "view_only": False}
    remote = {**local, "id": "mac-studio/wA:p1", "machine": "mac-studio", "pane": "wA:p1"}
    assert gv.pop_out(CFG, local, viewer=True)[0]
    script = (tmp_path / ".cache" / "gv" / "view-w3-p1.sh").read_text()
    assert "terminal attach" not in script and "gvproxy" not in script
    inner = base64.b64decode(script.split("echo ")[1].split(" |")[0]).decode()
    assert '"pane", "read"' in inner and "attach" not in inner
    assert gv.viewer_command(CFG, remote)[:2] == ["ssh", "-t"]
    assert gv.gvtools.runs_open_script("/dev/ttys009", "/bin/zsh -l /Users/x/.cache/gv/view-w3-p1.sh")
    gv.pop_out(CFG, local)                                 # o / O still attach for real
    assert "gvproxy" in (tmp_path / ".cache" / "gv" / "open-w3-p1.sh").read_text()


class _KeyScr:
    """A curses screen stand-in that hands out scripted keys (curses.error when they run out, like a timeout)."""

    def __init__(self, keys):
        self.keys = list(keys)

    def get_wch(self):
        import curses
        if not self.keys:
            raise curses.error("no input")
        return self.keys.pop(0)

    def timeout(self, n):
        pass

    def getmaxyx(self):
        return (40, 90)

    def __getattr__(self, name):
        return lambda *a, **k: None


def _list_app(rows):
    import threading
    app = object.__new__(gv.App)
    app.lock, app.rows, app.state, app.filter, app.show_all, app.focus_mode = threading.Lock(), rows, {}, "", False, False
    app.sel_id, app._sel_moved, app.req_seen, app.sel, app.msg, app.hub_name = None, True, {}, 0, "", "homeserver"
    app.cfg = {**CFG, "local": "laptop"}
    app.hub = type("H", (), {"calls": [], "act": lambda s, op, args, request_id=None: s.calls.append((op, args)) or {}})()
    app.pet_award = lambda *a, **k: None
    return app


def _ask_row(i, status="blocked", sig=None):
    ask = {"kind": "approval", "options": ["Allow once", "Reject"], "sig": sig, "summary": ["rm " + i]} if status == "blocked" else None
    return {"id": i, "machine": "homeserver", "pane": i, "tool": "claude", "project": i, "title": "", "status": status, "since": 30,
            "view_only": False, "cwd": "/x/" + i, "ask": ask, "last": [], "model": ""}


def test_y_twice_never_answers_a_request_you_did_not_read(monkeypatch):
    app = _list_app([_ask_row("w1:p1", sig="sigA"), _ask_row("w2:p1", sig="sigB"), _ask_row("w3:p1", "idle")])
    a = app.current()
    app.handle("y")                                          # not on screen yet: refused
    assert app.hub.calls == [] and "isn't fully on screen" in app.msg
    app.saw_request(a, at=0)                                 # drawn in full a while ago
    app.handle("y")
    assert [c[1]["sig"] for c in app.hub.calls] == ["sigA"]
    assert app.current()["id"] == "w2:p1"                    # moved on to the next request (it re-sorted; the highlight follows ids)
    app.handle("y")                                          # B was never on screen: nothing happens
    assert [c[1]["sig"] for c in app.hub.calls] == ["sigA"]
    b = app.current()
    app.saw_request(b)                                       # B's request just appeared on screen
    app.handle("y")
    assert len(app.hub.calls) == 1 and "just appeared" in app.msg


def test_a_paste_is_text_in_a_box_and_never_keys_in_the_list():
    rows = [_ask_row("w1:p1", sig="sigA"), _ask_row("w3:p1", "idle")]
    app = _list_app(rows)
    paste = ["\x1b", "[", "2", "0", "0", "~", *"fix the bug\nalso this\nthanks", "\x1b", "[", "2", "0", "1", "~"]
    app.scr = gv.PasteScreen(_KeyScr(paste + ["\n"]))
    with app.typing_box():
        k = app.scr.get_wch()
    assert isinstance(k, gv.Paste) and k == "fix the bug also this thanks"
    app.saw_request(rows[0], at=0)
    app.scr = gv.PasteScreen(_KeyScr(["\x1b", "[", "2", "0", "0", "~", "y", "\n", "y", "\x1b", "[", "2", "0", "1", "~"]))
    k = app.scr.get_wch()
    assert k == gv.PASTE_IGNORED
    app.handle(k)
    assert app.hub.calls == [] and "paste ignored" in app.msg
    app.scr = gv.PasteScreen(_KeyScr(["\x1b", "x"]))          # a plain Esc and a key still arrive as they are
    assert app.scr.get_wch() == "\x1b" and app.scr.get_wch() == "x"


def test_a_hub_restart_does_not_wipe_remote_queues_or_hidden_sessions():
    state = {"later": {"mac-studio/wA:p1": ["run the migration"], "w1:p1": ["x"]}, "hidden": ["mac-studio/wB:p1"],
             "opened": {"homeserver2/w9:p1": 5}}
    gone = {}
    # just after a restart: only the hub's own sessions are listed, no reporter has checked in yet
    assert gv.ended_sessions(state, {"w1:p1"}, {None}, gone, now=1000) == set()
    assert gv.ended_sessions(state, {"w1:p1"}, {None}, gone, now=5000) == set()     # remote machines silent: never concluded
    # the studio reports again but wA is missing: only after the grace period is it ended
    assert gv.ended_sessions(state, {"w1:p1", "mac-studio/wB:p1"}, {None, "mac-studio"}, gone, now=6000) == set()
    assert gv.ended_sessions(state, {"w1:p1", "mac-studio/wB:p1"}, {None, "mac-studio"}, gone, now=6000 + gv.GONE_GRACE_S) == {"mac-studio/wA:p1"}
    # it came back in between: the clock starts over
    gone.clear()
    gv.ended_sessions(state, set(), {None}, gone, now=0)
    assert "w1:p1" in gone
    gv.ended_sessions(state, {"w1:p1"}, {None}, gone, now=10)
    assert "w1:p1" not in gone


def test_hostile_session_titles_never_reach_the_terminal_as_escape_codes():
    evil = "x\x07\x1b]1337;SetUserVar=a=b\x07\x1b]52;c;aGk=\x07y"
    row = {"id": "w1:p1", "machine": "office-laptop", "pane": "w1:p1", "tool": "claude", "project": "~", "title": evil, "view_only": False}
    for cmd in (gv.open_command(CFG, row), gv.viewer_command(CFG, row)):
        script = cmd[-1]
        assert "\x1b" not in script and "\x07" not in script
    remote = dict(row, id="mac-studio/w1:p1", machine="mac-studio")
    for cmd in (gv.open_command(CFG, remote), gv.viewer_command(CFG, remote)):
        inner = base64.b64decode(cmd[-1].split("echo ")[1].split(" |")[0]).decode()
        assert "\x1b" not in inner and "\x07" not in inner


def _run_viewer(tmp_path, herdr_script, keys=b"", secs=3.0):
    import os
    import pty
    import select
    import struct
    import fcntl
    import termios
    import time
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "herdr").write_text("#!/bin/sh\n" + herdr_script)
    (bin_ / "herdr").chmod(0o755)
    code = gv.VIEWER_PY
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["PATH"] = f"{bin_}:{os.environ['PATH']}"
        os.execvp("python3", ["python3", "-c", code, "w1:p1", "t\x1b]0;evil\x07itle"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 80, 0, 0))
    buf, end, sent, status = b"", time.time() + secs, False, None
    while time.time() < end and status is None:
        if keys and not sent and time.time() > end - secs + 2.0 and b"q closes" in buf:
            os.write(fd, keys)
            sent = True
        if select.select([fd], [], [], 0.05)[0]:
            try:
                buf += os.read(fd, 65536)
            except OSError:
                pass
        done, st = os.waitpid(pid, os.WNOHANG)
        if done:
            status = st
    if status is None:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
    return buf, status


def test_viewer_rides_out_hiccups_and_closes_only_when_the_session_ends(tmp_path):
    n = tmp_path / "n"
    script = f'''c=$(cat {n} 2>/dev/null || echo 0); echo $((c+1)) > {n}
case "$2" in get) echo '{{"result":{{"pane":{{"terminal_id":"T1"}}}}}}'; exit 0;; esac
if [ "$c" -lt 2 ]; then echo '{{"error":{{"code":"busy"}}}}'; exit 1; fi
if [ "$c" -lt 5 ]; then printf 'hello from the session\\n'; exit 0; fi
echo '{{"error":{{"code":"pane_not_found"}}}}'; exit 1
'''
    buf, status = _run_viewer(tmp_path, script, secs=20)
    assert status is not None                                # it ended by itself
    assert b"hello from the session" in buf and b"That session has ended." in buf
    assert b"\x1b]0;evil" not in buf                         # the title's escape code was dropped


def test_viewer_arrow_keys_do_not_close_it_but_q_does(tmp_path):
    script = '''case "$2" in get) echo '{"result":{"pane":{"terminal_id":"T1"}}}'; exit 0;; esac
printf 'screen\\n'
'''
    buf, status = _run_viewer(tmp_path, script, keys=b"\x1b[A", secs=4)
    assert status is None                                    # still open after an arrow key
    buf, status = _run_viewer(tmp_path, script, keys=b"q", secs=8)
    assert status is not None and b"screen" in buf


def test_long_or_wide_text_in_a_box_scrolls_and_the_cursor_counts_columns():
    assert gv.cells("abc") == 3 and gv.cells("日本") == 4
    assert gv.tail_fit("short", 10) == ("short", 5)
    shown, used = gv.tail_fit("x" * 80, 20)
    assert shown.startswith("…") and gv.cells(shown) == used <= 20 and shown.endswith("x")
    shown, used = gv.tail_fit("fix 日本語のテキスト", 9)
    assert used <= 9 and gv.cells(shown) == used


def test_next_open_skips_the_window_s_own_session_by_id_and_marks_the_pick_opened(tmp_path, monkeypatch, capsys):
    import json
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))
    agents = [{"id": "w1:p1", "tool": "claude", "status": "idle", "workspace": "box / a", "since_s": 30, "title": "renamed since"},
              {"id": "w2:p1", "tool": "claude", "status": "idle", "workspace": "box / b", "since_s": 40}]
    hub = type("H", (), {"get": lambda s, p: {"agents": agents} if p == "/api/wall" else {"local_name": "box"}})()
    gv.next_open(hub, CFG, [json.dumps({"id": "w1:p1", "argv": ["old", "argv"]})])
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "w2:p1"
    assert "w2:p1" in gv.gvtools.load_state()["opened"]
    gv.next_open(hub, CFG, [json.dumps({"id": "w2:p1"})])                    # the other one is no longer "ready": no ping-pong
    assert json.loads(capsys.readouterr().out).get("id") != "w2:p1"


def test_answering_moves_to_the_next_waiting_request_without_answering_it():
    app = _list_app([_ask_row("w1:p1", sig="sigA"), _ask_row("w2:p1", sig="sigB"), _ask_row("w3:p1", "idle")])
    app.rows[0]["since"], app.rows[1]["since"] = 90, 30           # A has waited longest
    a = app.current()
    assert a["id"] == "w1:p1"
    app.saw_request(a, at=0)
    app.handle("y")
    assert app.current()["id"] == "w2:p1" and "next: w2:p1" in app.msg
    app.handle("y")                                                # B was never shown: not answered
    assert [c[1]["sig"] for c in app.hub.calls] == ["sigA"]
    app.saw_request(app.current(), at=0)
    app.handle("y")
    assert [c[1]["sig"] for c in app.hub.calls] == ["sigA", "sigB"] and "nothing else is waiting" in app.msg


def test_viewer_turns_red_while_its_session_waits_on_you(tmp_path):
    script = '''case "$2" in get) echo '{"result":{"pane":{"terminal_id":"T1","agent_status":"blocked"}}}'; exit 0;; esac
printf 'Allow rm -rf build?\\n'
'''
    buf, status = _run_viewer(tmp_path, script, keys=b"q", secs=8)
    assert b"NEEDS YOU" in buf and b"\x1b]6;1;bg;red;brightness;200" in buf
    assert status is not None and buf.rfind(b"\x1b]6;1;bg;*;default") > buf.find(b"NEEDS YOU")   # tab colour put back on close


def test_tidy_follow_gives_new_sessions_a_viewer_by_itself(monkeypatch):
    app = _list_app([_ask_row("w1:p1", "working"), _ask_row("w2:p1", "idle")])
    app.rows[1]["since"] = 5000                                    # an old idle one: left alone
    app.last_load, app.state = 1.0, {"tidy_follow": True}
    opened = []
    monkeypatch.setattr(gv.gvtools, "popped_load", lambda: {})
    monkeypatch.setattr(gv.gvtools, "popped_save", lambda d: None)
    monkeypatch.setattr(gv.gvtools, "iterm_windows", lambda: [])
    monkeypatch.setattr(gv.gvtools, "read_screens", lambda: [])
    monkeypatch.setattr(gv.gvtools, "desk_spots", lambda screens, taken: [[0, 0, 10, 10], [10, 0, 20, 10]])
    monkeypatch.setattr(gv, "pop_out", lambda cfg, r, b=None, viewer=False: opened.append((r["id"], viewer)) or (True, "ok"))
    monkeypatch.setattr(gv.os.path, "exists", lambda p: True)      # autosnap already off: no flag file games
    gv.App.follow_tick(app, 100.0)
    assert opened == [("w1:p1", True)] and "follow: opened 1 viewer" in app.msg
    gv.App.follow_tick(app, 105.0)                                 # at most every 10 s
    assert len(opened) == 1
    app.state["tidy_follow"] = False
    gv.App.follow_tick(app, 200.0)
    assert len(opened) == 1


def test_wrap_results_say_whether_it_committed_and_what_is_left_to_push():
    git = {"machines": [{"machine": "studio", "repos": [
        {"name": "api", "path": "~/Projects/api", "last_t": 1000, "ahead": 2, "dirty": 0},
        {"name": "Projects", "path": "~/Projects", "last_t": 50, "ahead": 0, "dirty": 0}]}]}
    repo = gv.repo_for(git, "studio", "/Users/agent/Projects/api/src")
    assert repo["name"] == "api"                                   # the deepest repo holding the folder
    assert gv.repo_for(git, "laptop", "/Users/agent/Projects/api") is None
    w = {"t": 900}
    idle = {"status": "idle"}
    assert gv.wrap_result(w, {"status": "working"}, repo, 2000) == ("wrapping…", "warn")
    assert gv.wrap_result(w, idle, repo, 2000) == ("wrapped · 2 to push", "ok")
    assert gv.wrap_result({"t": 1200}, idle, repo, 2000) == ("stopped · no commit", "bad")
    assert gv.wrap_result(w, idle, dict(repo, ahead=0, dirty=3), 2000) == ("wrapped ✓ · 3 uncommitted", "warn")
    assert gv.wrap_result(w, None, None, 2000)[0] == "wrapped · no repo seen"


def test_wrap_all_sends_to_ticked_sessions_and_queues_for_waiting_ones(monkeypatch, tmp_path):
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(gv.gvtools, "save_state", lambda st: True)
    rows = [_ask_row("w1:p1", "idle"), _ask_row("w2:p1", "working"), _ask_row("w3:p1", sig="s3")]
    for r in rows:
        r["since"] = 10
    app = _list_app(rows)
    app.draw = app.card = lambda *a, **k: None
    app.globe_w = lambda: 0
    app.same_session = lambda r: True
    app.scr = _KeyScr(["j", " ", "\n"])                            # untick the second, send
    app.C = {k: 0 for k in ("white", "dim", "accent", "ok", "warn", "bad")}
    gv.App.do_wrap_all(app)
    sent = [c[1]["pane"] for c in app.hub.calls if c[0] == "send_prompt"]
    assert "w1:p1" in sent and "w2:p1" not in sent and "w3:p1" not in sent      # the waiting one isn't typed into
    assert gv.gvtools.later_read()["later"]["w3:p1"] == [gv.gvtools.WRAP_UP]
    assert set(app.state["wraps"]) == {"w1:p1", "w3:p1"} and "/wrap status" in app.msg


def test_ssh_finds_machines_by_name_or_prefix_and_uses_the_same_route(monkeypatch):
    app = _list_app([])
    app.cfg = dict(app.cfg, local="laptop", ssh={"mac-studio": "studio.lan", "homeserver": "ts"}, hub_ssh="hub", short={})
    app.hub_name = "hubbox"
    app.machines = {"machines": []}
    opened = []
    monkeypatch.setattr(gv.gvtools, "iterm_window", lambda cmd: opened.append(cmd) or (True, ""))
    gv.App.do_ssh(app, "mac")
    gv.App.do_ssh(app, "homeserver")
    gv.App.do_ssh(app, "nowhere")
    assert opened == ["ssh -t studio.lan", "ssh -t ts"] and "no machine called nowhere" in app.msg


def test_settings_flip_by_name_and_old_words_still_work(monkeypatch):
    app = _list_app([])
    app.state = {}
    monkeypatch.setattr(gv.gvtools, "save_state", lambda st: True)
    names = gv.App.setting_names(app)
    assert {"aurora", "nudges", "big banner", "session note", "tidy follow"} <= set(names)
    gv.App.flip_setting(app, "aurora")
    assert app.state["aurora"] is True and "aurora: on" in app.msg
    gv.App.flip_setting(app, "globe")
    assert app.state["globe_style"] == "dots"


# ---------- standing approvals (/rules) ----------
class _RulesHub:
    def __init__(self, rules=None, fail_get=None, fail_post=None):
        self.rules = list(rules or [])
        self.fail_get, self.fail_post, self.got, self.posts = fail_get, fail_post, [], []

    def get(self, path):
        self.got.append(path)
        if self.fail_get:
            raise gv.HubError(self.fail_get)
        return {"rules": self.rules}

    def post(self, path, body):
        self.posts.append((path, body))
        if self.fail_post:
            raise gv.HubError(self.fail_post)
        if body["op"] == "add":
            r = {"id": "abcd1234", "project": body["project"], "request": body["request"], "hits": 0}
            self.rules.append(r)
            return {"ok": True, "rule": r, "rules": self.rules}
        if body["op"] == "remove":
            hit = next((x for x in self.rules if x["id"] == body["id"]), None)
            if not hit:
                raise gv.HubError("no such rule")
            self.rules = [x for x in self.rules if x["id"] != hit["id"]]
            return {"ok": True, "removed": hit, "rules": self.rules}
        raise AssertionError(body)


def _rules_app(rules=None, hub=None, rows=None):
    app = _list_app(rows or [])
    app.hub = hub or _RulesHub(rules)
    app.pick = lambda *a, **k: (None, None)
    app.confirm_card = lambda *a, **k: False
    app.ask_line = lambda *a, **k: None
    return app


class _PullHub:
    def __init__(self, **plan):
        self.posts, self.plan = [], {"ok": True, "repo": "sam/shop", "base": "main", "head": "a" * 40, "title": "Add two", "text": "Why.", "commits": ["Add two"], "more": 0, "public": True,
                                     "can_push": True, "open": "", **plan}

    def post(self, path, body, timeout=0):
        self.posts.append((path, body))
        return self.plan if path.endswith("plan") else {"ok": True, "url": "https://github.com/sam/shop/pull/9"}


def test_a_pull_request_is_shown_before_it_is_opened():
    repo, seen = {"machine": "studio", "path": "/w/shop", "name": "shop"}, []
    app = _rules_app(hub=_PullHub())
    app._git_args = lambda r: {"machine": r["machine"], "path": r["path"]}
    app.ask_card = lambda *a, **k: "Add two things"
    app.confirm_card = lambda title, lines, **k: seen.append("\n".join(lines))                # no
    gv.App.open_pull(app, repo, "gv/claude-1")
    assert len(app.hub.posts) == 1 and "sam/shop" in seen[0] and "anyone can read it" in seen[0] and "Add two things" in seen[0]
    app.confirm_card = lambda *a, **k: True
    gv.App.open_pull(app, repo, "gv/claude-1")
    path, body = app.hub.posts[-1]
    assert path == "/api/git/pull_open" and body == {"machine": "studio", "path": "/w/shop", "branch": "gv/claude-1", "head": "a" * 40, "title": "Add two things", "text": "Why."} and "pull/9" in app.msg
    for plan, word in (({"open": "https://github.com/sam/shop/pull/3"}, "pull/3"), ({"can_push": False}, "can't push")):
        app.hub = _PullHub(**plan)
        gv.App.open_pull(app, repo, "gv/claude-1")
        assert len(app.hub.posts) == 1 and word in app.msg


def test_rules_add_with_arguments_posts_the_exact_request_to_the_hub():
    app = _rules_app()
    gv.App.do_rules(app, None, "add app run: git status")
    assert app.hub.posts == [("/api/rules", {"op": "add", "project": "app", "request": "run: git status"})]
    assert "rule added" in app.msg and "app" in app.msg and "run: git status" in app.msg


def test_rules_add_interactively_asks_for_project_and_exact_request_using_the_row_hint():
    app = _rules_app()
    asked = []

    def ask(prompt, initial=""):
        asked.append((prompt, initial))
        return ["app", "echo hi"][len(asked) - 1]

    app.ask_line = ask
    gv.App.do_rules(app, {"cwd": "/Users/me/Projects/app"}, "add")
    assert "project" in asked[0][0].lower() and asked[0][1] == "app"
    assert "exactly" in asked[1][0] and "app" in asked[1][0]
    assert app.hub.posts == [("/api/rules", {"op": "add", "project": "app", "request": "echo hi"})]


def test_rules_add_refuses_empty_or_cancelled_input_and_reports_hub_refusals():
    app = _rules_app()
    app.ask_line = lambda *a, **k: ""                                  # empty project
    gv.App.do_rules(app, None, "add")
    assert "needs a project folder" in app.msg and app.hub.posts == []
    app.ask_line = lambda prompt, initial="": "app" if "project" in prompt else ""   # empty request
    gv.App.do_rules(app, None, "add")
    assert "needs the exact request text" in app.msg and app.hub.posts == []
    app = _rules_app(hub=_RulesHub(fail_post="already a rule"))
    gv.App.do_rules(app, None, "add app echo hi")
    assert "rule not added" in app.msg and "already a rule" in app.msg
    app = _rules_app(hub=_RulesHub(fail_get="hub unreachable"))
    gv.App.do_rules(app, None, "")
    assert app.msg.startswith("rules:")


def test_rules_lists_standing_approvals_and_removes_the_one_confirmed():
    rules = [{"id": "aaaa1111", "project": "app", "request": "echo hi", "hits": 3},
             {"id": "bbbb2222", "project": "other", "request": "run: ls", "hits": 0}]
    app = _rules_app(rules)
    app.pick = lambda title, items, label, **k: (items[1], "")
    app.confirm_card = lambda *a, **k: True
    gv.App.do_rules(app, None, "")
    assert app.hub.posts == [("/api/rules", {"op": "remove", "id": "bbbb2222"})]
    assert "rule removed" in app.msg and "other" in app.msg
    app = _rules_app(rules)
    app.pick = lambda title, items, label, **k: (items[0], "")
    app.confirm_card = lambda *a, **k: False
    gv.App.do_rules(app, None, "")
    assert app.hub.posts == []                                         # declining the confirmation removes nothing


def test_rules_remove_by_id_prefix_or_project_request_and_unknown_falls_back_to_pick():
    rules = [{"id": "abcd1234", "project": "app", "request": "echo hi", "hits": 1}]
    app = _rules_app(rules)
    gv.App.do_rules(app, None, "remove abcd")
    assert app.hub.posts[-1] == ("/api/rules", {"op": "remove", "id": "abcd1234"})
    app = _rules_app(rules)
    gv.App.do_rules(app, None, "remove APP echo hi")
    assert app.hub.posts[-1] == ("/api/rules", {"op": "remove", "id": "abcd1234"})
    app = _rules_app(rules)
    asked = []
    app.pick = lambda title, items, label, **k: (asked.append(title) or None, None)
    gv.App.do_rules(app, None, "remove nope")
    assert asked and "remove which" in asked[0] and app.hub.posts == []
    app = _rules_app([])
    gv.App.do_rules(app, None, "remove")
    assert "no standing rules to remove" in app.msg


def test_rules_with_none_yet_offers_to_add_one():
    app = _rules_app([])
    app.ask_line = lambda prompt, initial="": {"project": "app", "exactly": "echo hi"}.get(
        "project" if "project" in prompt else "exactly")
    gv.App.do_rules(app, None, "")
    assert app.hub.posts == [("/api/rules", {"op": "add", "project": "app", "request": "echo hi"})]


def test_rows_carry_the_rule_note_and_detail_explains_it():
    agents = [{"id": "w1:p1", "tool": "claude", "status": "working", "workspace": "box / app", "since_s": 4,
               "rule_fired": {"request": "echo hi", "project": "app", "rule": "abcd1234", "t": 1}}]
    rows = gv.session_rows(agents, "box", CFG)
    assert rows[0]["rule"]["request"] == "echo hi" and rows[0]["rule"]["project"] == "app"
    app = _rules_app(rows=rows)
    app.C = {k: 0 for k in ("white", "dim", "accent", "ok", "warn", "bad", "bad_")}
    detail = gv.App._detail(app, rows[0])
    assert detail.startswith("rule ✓ echo hi") and "allowed once in app" in detail


def test_palette_offers_rules_and_the_command_routes_to_do_rules():
    app = _rules_app()
    app.projects = []
    seen = []
    app.pick = lambda title, items, label, **k: (seen.append([it[1][0] for it in items if it[0] == "cmd"]) or None, "rules")
    app.ask_line = lambda *a, **k: None
    gv.App.palette(app, None)
    assert "rules" in seen[0]                                          # the palette has an entry
    app.hub = _RulesHub()
    gv.App.do_rules(app, None, "help")
    assert "/rules add" in app.msg


def test_rule_project_is_the_same_folder_rule_as_the_hub():
    assert gv.App.rule_project("/Users/me/Projects/app") == "app"
    assert gv.App.rule_project("/Users/me") == "" and gv.App.rule_project("~") == "" and gv.App.rule_project("") == ""


def _start_app(monkeypatch, job_result):
    app = _list_app([])
    import threading
    app.limits, app.lock = {}, threading.Lock()
    app.pet_award = lambda *a, **k: None
    gate = threading.Event()

    def fake_job(hub, body, progress):
        progress("making the folder")
        gate.wait(5)
        if isinstance(job_result, Exception):
            raise job_result
        return job_result
    monkeypatch.setattr(gv.gvtools, "start_job", fake_job)
    monkeypatch.setattr(gv, "notify", lambda *a, **k: None)
    return app, gate


def test_a_new_session_starts_in_the_background_and_opens_only_if_you_waited(monkeypatch):
    import time
    app, gate = _start_app(monkeypatch, ([{"pane": "w9:p1"}], []))
    opened = []
    app.do_open = lambda row, window=False: opened.append(row["id"])
    got = []
    body = {"machine": "", "mode": "new", "name": "kite", "tool": "claude"}
    gv.App._start(app, body, "claude", app.hub_name, lambda a, w: got.append(a), label="kite")   # returns at once: gv isn't locked
    assert app.starting and "kite" in app.starting_note() and not got
    time.sleep(0.2)
    assert "making the folder" in app.starting_note()
    gate.set()
    for _ in range(50):
        if app.starting[0]["done"]:
            break
        time.sleep(0.05)
    gv.App.finish_starts(app)
    assert got == [[{"pane": "w9:p1"}]] and not app.starting
    # the follow-up opens it when you sat waiting, and only highlights it when you'd moved on
    app.started_job = {"waited": True}
    gv.App.arrive(app, {"id": "w9:p1", "machine": app.hub_name, "project": "kite", "tool": "claude"})
    app.started_job = {"waited": False}
    gv.App.arrive(app, {"id": "w9:p2", "machine": app.hub_name, "project": "kite", "tool": "claude"})
    assert opened == ["w9:p1"] and app.sel_id == "w9:p2" and "⏎ opens it" in app.msg


def test_a_failed_background_start_says_why(monkeypatch):
    import time
    app, gate = _start_app(monkeypatch, RuntimeError("could not start: folder exists"))
    gate.set()
    gv.App._start(app, {"mode": "new", "name": "kite"}, "claude", app.hub_name, lambda a, w: None)
    for _ in range(50):
        if app.starting[0]["done"]:
            break
        time.sleep(0.05)
    gv.App.finish_starts(app)
    assert "folder exists" in app.msg and not app.starting


def test_review_queue_is_the_ready_sessions_oldest_first():
    now = 1_000_000.0
    rows = [{"id": "a", "status": "idle", "since": 60, "view_only": False},
            {"id": "b", "status": "done", "since": 3600, "view_only": False},
            {"id": "c", "status": "working", "since": 10, "view_only": False},
            {"id": "d", "status": "idle", "since": 600, "view_only": False},
            {"id": "e", "status": "idle", "since": 30, "view_only": True}]
    opened = {"d": now - 10}                                      # looked at after it finished: not in the queue
    assert [r["id"] for r in gv.review_items(rows, opened, now)] == ["b", "a"]


def test_review_line_says_what_changed_and_what_to_push():
    r = {"tool": "claude", "since": 720, "changes": {"files": 3, "add": 84, "del": 12, "commits_today": 1}}
    line = gv.review_line(r, {"ahead": 2}, "laptop")
    assert line.startswith("laptop  claude ") and "3 files +84 −12 not committed" in line and "2 to push" in line
    assert gv.review_line({"tool": "codex", "since": 5, "changes": {}}, None, "studio").endswith("nothing changed")
    assert "1 commit today" in gv.review_line({"tool": "codex", "since": 5, "changes": {"commits_today": 1}}, {"ahead": 0}, "studio")


def test_review_line_shows_an_isolated_sessions_branch_not_a_push():
    r = {"tool": "claude", "since": 0, "changes": {}}
    repo = {"branch": "gv/claude-1222-101500", "ahead": -1,
            "review": [{"name": "gv/claude-1222-101500", "base": "main", "ahead": 2}]}
    assert gv.iso_branch(repo) == repo["review"][0]
    assert "gv/claude-1222-101500: 2 commits not in main" in gv.review_line(r, repo, "laptop")
    fresh = {"branch": "gv/codex-1222-1", "ahead": -1, "review": []}
    assert gv.iso_branch(fresh)["ahead"] == 0 and "on gv/codex-1222-1" in gv.review_line(r, fresh, "laptop")
    assert gv.iso_branch({"branch": "main", "ahead": 3}) is None and gv.iso_branch(None) is None


def test_repo_for_matches_whole_paths_and_home_paths_alike():
    # the hub sends the laptop's repo paths whole (/Users/x/...) and others from ~: both must find the session's repo
    git = {"machines": [{"machine": "laptop", "repos": [{"path": "/Users/user/Projects/app"}, {"path": "/Users/user/gv-worktrees/app-claude-1"}]},
                        {"machine": "studio", "repos": [{"path": "~/Projects/app"}]}]}
    assert gv.repo_for(git, "laptop", "/Users/user/gv-worktrees/app-claude-1")["path"].endswith("app-claude-1")
    assert gv.repo_for(git, "laptop", "/Users/user/Projects/app/src")["path"] == "/Users/user/Projects/app"
    assert gv.repo_for(git, "studio", "/Users/agent/Projects/app")["path"] == "~/Projects/app"
    assert gv.repo_for(git, "laptop", "/Users/user/Projects/apple") is None                  # a prefix of the name is not inside it


def test_allow_once_rule_matches_the_hub_without_requiring_a_readable_highlight_on_the_wall():
    ok = gv.gvtools.allow_once_ok
    base = {"options": ["Allow once", "Allow always", "Reject"], "selected": 0, "summary": ["Bash command", "ls"]}
    assert ok(base) and ok(dict(base, options=["Allow once", "Reject"]))
    assert not ok(dict(base, selected=None))                       # readable highlight required when the caller can see it
    assert ok(dict(base, selected=None), readable=False)           # gv's wall rows never carry `selected`: the hub re-checks
    assert not ok(dict(base, kind="question"))
    assert not ok(dict(base, options=["Allow always", "Reject"]))
    assert not ok(dict(base, options=["Allow once"]))
    assert not ok(dict(base, summary=["Codex asks whether to trust this folder"]))
    assert not ok(dict(base, labels=["Trust this folder", "No"]))
    assert not ok(None)


def test_Y_allows_every_waiting_approval_once_after_listing_them():
    rows = [_ask_row("w1:p1", sig="s1"), _ask_row("w2:p1", sig="s2"), _ask_row("w3:p1", sig="s3")]
    for r in rows[:2]:
        r["ask"].update(selected=0, options=["Allow once", "Allow always", "Reject"])
    rows[2]["ask"].update(selected=0, kind="question", summary=["Which colour?", "Red", "Blue"])
    app = _list_app(rows)
    app.C = {k: 0 for k in ("white", "dim", "accent", "ok", "warn", "bad")}
    seen = {}

    def fake_card(title, lines):
        seen["title"], seen["lines"] = title, [t for t, _ in lines]
        return True

    def fake_act(op, args, request_id=None):
        app.hub.calls.append((op, args))
        return {"ok": True, "result": {"answered": ["w1:p1", "w2:p1"], "failed": [{"pane": "w3:p1", "error": "no"}]}}

    app.enter_card = fake_card
    app.hub.act = fake_act
    gv.App.do_allow_all(app)
    assert seen["title"] == "allow all once"
    assert any("just this once" in t and "never always" in t for t in seen["lines"])
    assert any("w1" in t for t in seen["lines"]) and any("w2" in t for t in seen["lines"])
    assert not any("w3" in t for t in seen["lines"])             # the question is not in the batch
    assert app.hub.calls == [("permission_all", {"items": [{"pane": "w1:p1", "sig": "s1"}, {"pane": "w2:p1", "sig": "s2"}]})]
    assert rows[0]["status"] == "working" and rows[0]["ask"] is None
    assert "allowed 2 once" in app.msg and "left for you" in app.msg


def test_Y_stops_when_cancelled_or_when_fewer_than_two_can_be_allowed():
    rows = [_ask_row("w1:p1", sig="s1"), _ask_row("w2:p1", sig="s2"), _ask_row("w3:p1", sig="s3")]
    rows[0]["ask"]["summary"] = ["Codex asks whether to trust this folder"]
    rows[1]["view_only"] = True
    app = _list_app(rows)
    app.C = {k: 0 for k in ("white", "dim", "accent", "ok", "warn", "bad")}
    app.enter_card = lambda title, lines: True
    gv.App.do_allow_all(app)
    assert app.hub.calls == [] and "only one approval" in app.msg  # only w3:p1 is eligible
    rows.append(_ask_row("w4:p1", sig="s4"))
    app.enter_card = lambda title, lines: False
    app.hub.act = lambda op, args, request_id=None: app.hub.calls.append((op, args)) or {"ok": True}
    gv.App.do_allow_all(app)
    assert app.hub.calls == [] and app.msg == "nothing allowed"
    called = []
    app.do_allow_all = lambda: called.append(True)
    app.handle("Y")
    assert called == [True]


def test_palette_and_help_offer_allow_all_once():
    app = _list_app([])
    app.projects = []
    seen = []
    app.pick = lambda title, items, label, **k: (seen.append([it[1] for it in items if it[0] == "cmd"]) or None, "")
    gv.App.palette(app, None)
    assert any(c[0] == "allow all once" and c[1] == "Y" for c in seen[0])
    src = (ROOT / "gv").read_text()
    assert '("Y", "allow once every waiting approval together' in src


def test_presence_levels_are_the_same_rule_as_the_pages_and_the_app():
    lv = gv.gvtools.presence_level
    assert lv({"age": 0}) == "online" and lv({"age": 30}) == "online"
    assert lv({"age": 31}) == "lagging" and lv({"age": 90}) == "lagging"
    assert lv({"age": 91}) == "stale" and lv(None) == "online"
    assert lv({"age": 999}, local=True) == "online"          # the hub's own computer is always online


def test_health_shows_lagging_stale_and_view_only_and_the_machines_panel_matches():
    mach = {"local_name": "homeserver", "local_tools": {}, "machines": [
        {"machine": "studio", "age": 20, "control": False, "tools": {}},
        {"machine": "slow", "age": 45, "control": True, "tools": {}},
        {"machine": "gone", "age": 200, "control": True, "tools": {}}]}
    h = gv.health(mach, None, CFG)
    lvl = {t.split(":")[0]: l for l, t in h}
    assert lvl["studio"] == "ok" and "view only" in next(t for _, t in h if t.startswith("studio:"))
    assert lvl["slow"] == "warn" and "lagging" in next(t for _, t in h if t.startswith("slow:"))
    assert lvl["gone"] == "bad" and "view only" not in next(t for _, t in h if t.startswith("gone:"))
    app = _list_app([])
    app.machines = mach
    app.C = {k: 0 for k in ("ok", "warn", "bad", "white", "dim", "accent")}
    app.cfg = {**app.cfg, "skip": []}
    lines = gv.App._machine_lines(app, [])
    text = ["".join(t for t, _ in parts) for parts in lines]
    by = {t.split()[1]: t for t in text}
    assert "● tserver" in by["tserver"]                               # the hub's own computer is online (short("homeserver"))
    assert "● studio" in by["studio"] and "view only" in by["studio"]
    assert "◐ slow" in by["slow"] and "lagging · last report 45s ago" in by["slow"]
    assert "✕ gone" in by["gone"] and "stale · not reporting for 3m" in by["gone"]


class _WorkHub:
    """A hub with one issue and one comparison."""
    def __init__(self):
        self.posts = []
        t = {"tool": "claude", "state": "started", "said": "", "pane": "studio/w1:p1", "branch": "gv/claude-1"}
        self.round = {"id": "t1", "t": 0, "machine": "studio", "path": "/w/shop", "task": "Fix it", "kept": None, "tries": [t, {**t, "tool": "codex", "branch": "gv/codex-1"}]}

    def get(self, path, **k):
        return {"rounds": [self.round]} if path == "/api/tries" else {"ok": True, "text": "+new"}

    def post(self, path, body, timeout=0):
        self.posts.append((path, body))
        return {"/api/git/issue_list": {"ok": True, "repo": "sam/shop", "issues": [{"number": 12, "title": "Broken", "author": "kim"}]},
                "/api/git/issue_read": {"ok": True, "number": 12, "title": "Broken", "prompt": "Work on it\n> Broken"}}.get(path, {"ok": True, "left": ["codex: still working"]})


def _work_app(picks, **answers):
    app, seen = _rules_app(hub=_WorkHub()), []
    app._git_args = lambda r: {"machine": r["machine"], "path": r["path"]}
    app.machine_rec = lambda m: {"tools": {"claude": {"installed": True}, "codex": {"installed": True}, "gemini": {"installed": False}}}
    app.hub_name, app.rows, left = "hub", [], list(picks)
    app.pick = lambda title, rows, label, **k: (seen.extend(label(r) for r in rows), (rows[left.pop(0)] if left[0] is not None else None, None))[1]
    app.pager = lambda title, lines, **k: seen.extend(lines)
    app.show_diff_text = lambda title, text: seen.append(text)
    app.confirm_card = lambda *a, **k: answers.get("yes", False)
    app.ask_line = lambda prompt, initial="": answers["said"].pop(0)
    app._start = lambda body, tool, machine, then, label="": app.hub.posts.append(("start", body))
    return app, seen


def test_an_issue_is_read_before_an_agent_starts_on_it():
    repo = {"machine": "studio", "path": "/w/shop", "name": "shop"}
    app, seen = _work_app([0, None])
    gv.App.git_issues(app, repo)
    assert "> Broken" in seen and app.msg == "nothing was started" and all(p[0] != "start" for p in app.hub.posts) and "gemini" not in seen
    app, seen = _work_app([0, 1])
    gv.App.git_issues(app, repo)
    body = app.hub.posts[-1][1]
    assert body["isolated"] is True and body["tool"] == "codex" and body["prompt"] == "Work on it\n> Broken" and body["path"] == "/w/shop"


def test_comparing_agents_starts_shows_and_keeps():
    repo = {"machine": "studio", "path": "/w/shop", "name": "shop"}
    app, _ = _work_app([0], said=["Fix it", "claude, codex"])
    app.compare_start = lambda *a: gv.App.compare_start(app, *a)
    gv.App.git_compare(app, repo)
    assert app.hub.posts == [("/api/tries", {"op": "start", "machine": "studio", "path": "/w/shop", "task": "Fix it", "who": ["claude", "codex"]})]
    for who in ("claude", "claude gemini", ""):
        app, _ = _work_app([0], said=["Fix it", who])
        gv.App.compare_start(app, repo, "")
        assert app.hub.posts == [] and "not started" in app.msg
    for yes in (False, True):
        app, seen = _work_app([1], yes=yes)
        gv.App.compare_round(app, repo, "t1")
        assert "+new" in seen and app.hub.posts == ([("/api/tries", {"op": "keep", "id": "t1", "n": 1})] if yes else [])
    app, seen = _work_app([2], yes=True)
    app.hub.round["kept"] = 0
    gv.App.compare_round(app, repo, "t1")
    assert app.hub.posts == [("/api/tries", {"op": "aside", "id": "t1"})] and "still working" in app.msg


def test_joined_computers_are_updated_or_removed_only_after_a_yes():
    box = {"name": "box", "on": True, "last": 5, "can_update": True, "compared": "older", "control": True}
    nas = {"name": "nas", "on": False, "last": 0, "can_update": True, "compared": "", "control": False}

    class Hub:
        def __init__(self):
            self.posts = []

        def get(self, path):
            return {"hub": "mini", "now": 65, "computers": [box, nas]}

        def post(self, path, body, timeout=0):
            self.posts.append(body)
            return {"message": "updated to abc"}
    for picks, yes, want in (([0, 0], True, [{"op": "update", "name": "box"}]), ([0, 1], True, [{"op": "remove", "name": "box"}]), ([1, 0], True, [{"op": "remove", "name": "nas"}]),
                             ([0, 1], False, []), ([0, None], True, []), ([None], True, [])):
        app, seen = _work_app(picks, yes=yes)
        app.hub = Hub()
        gv.App.do_joined(app)
        assert app.hub.posts == want
    assert any("older than the hub" in s and "reporting" in s for s in seen) and any("nas" in s and "silent" in s for s in seen)

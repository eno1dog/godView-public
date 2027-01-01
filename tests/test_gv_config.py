"""gv's settings: neutral defaults, everything personal in ~/.config/gv/config.json, and a hub on this same computer."""
import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod_config", str(ROOT / "gv"))
gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_mod_config", _l))
_l.exec_module(gv)


@pytest.fixture(autouse=True)
def labels(monkeypatch):
    monkeypatch.setattr(gvtools, "LABELS", dict(gvtools.LABELS))


def app(**cfg):
    a = gv.App.__new__(gv.App)
    a.cfg, a.hub_name, a.machines = {**gv.DEFAULTS, "local": "laptop", **cfg}, "hub", {"machines": []}
    return a


def test_no_config_file_means_a_hub_on_this_computer(tmp_path, monkeypatch):
    monkeypatch.setattr(gv, "CFG_FILE", str(tmp_path / "none.json"))
    c = gv.load_cfg()
    assert c["hub_ssh"] == "" and "127.0.0.1" in c["hub_web"] and c["short"] == c["ssh"] == {} and c["skip"] == []


def test_a_local_hub_is_reached_directly_and_says_so_when_it_is_not_running(monkeypatch):
    hub = gv.Hub({**gv.DEFAULTS, "local": "me"})
    assert hub.base == "http://127.0.0.1:8787"
    monkeypatch.setattr(hub, "_open", lambda: False)
    monkeypatch.setattr(gv.subprocess, "run", lambda *a, **k: pytest.fail("no ssh for a hub on this computer"))
    with pytest.raises(gv.HubError) as e:
        hub.connect()
    assert "no hub on this computer" in str(e.value) and e.value.not_sent
    assert gv.Hub({**gv.DEFAULTS, "hub_ssh": "box"}).base == "http://127.0.0.1:18788"


def test_with_a_local_hub_its_sessions_open_here_whatever_it_calls_itself():
    cfg = {**gv.DEFAULTS, "local": "me.lan"}
    gv.hub_is_here(cfg, "my-mac")
    row = {"machine": "my-mac", "pane": "w1:p1", "tool": "claude", "project": "app", "title": ""}
    assert cfg["local"] == "my-mac" and gv.open_command(cfg, row)[0] != "ssh"
    far = {**gv.DEFAULTS, "local": "laptop", "hub_ssh": "box"}
    gv.hub_is_here(far, "box")
    assert far["local"] == "laptop"


def test_machines_are_listed_in_the_configured_order():
    a = app(order=["studio", "hub", "gpu"])
    a.machines = {"machines": [{"machine": m} for m in ("zeta", "gpu", "laptop", "studio", "alpha")]}
    assert gv.App.machine_names(a) == ["laptop", "studio", "hub", "gpu", "alpha", "zeta"]
    a.cfg["order"] = []
    assert gv.App.machine_names(a) == ["laptop", "hub", "alpha", "gpu", "studio", "zeta"]


def test_codex_limits_come_from_the_machines_named(monkeypatch):
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: {"week": (91.0, "2d"), "from": host})
    a = app(codex_limits=["mac-studio", "no-route"], ssh={"mac-studio": "st"}, short={"mac-studio": "studio"})
    gv.App.load_limits(a)
    assert [n for n, _ in a.limits] == ["claude", "codex", "codex·studio"] and a.limits[2][1]["from"] == "st"
    assert "weekly" in gv.limit_warning(a.limits, "codex")


def test_launch_agent_names_come_from_the_config(tmp_path, monkeypatch):
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"autostart_label": "com.me.gv", "tabnamer_label": "com.me.tabs"}))
    monkeypatch.setattr(gv, "CFG_FILE", str(f))
    gv.load_cfg()
    assert gvtools.autostart_path().endswith("/com.me.gv.plist") and gvtools.autostart_plist("/bin/gv")["Label"] == "com.me.gv"
    ran = []
    gvtools.reset_tabs(run=lambda c, **k: ran.append(c) or type("P", (), {"returncode": 0}))
    assert ran[0][-1].endswith("/com.me.tabs")
    gvtools.LABELS["tabnamer"] = ""
    assert gvtools.reset_tabs(run=lambda *a, **k: pytest.fail("nothing to restart")) is False


def test_codex_accounts_are_named_by_whose_they_are(monkeypatch):
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: {"week": (5.0, "6d")})
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: {"week": (91.0, "2d")})
    a = app(codex_limits=["mac-studio"], ssh={"mac-studio": "st"}, short={"mac-studio": "studio"}, codex_owner={"": "Ann", "mac-studio": "Bo"})
    gv.App.load_limits(a)
    assert [n for n, _ in a.limits] == ["claude", "codex·Ann", "codex·Bo"]
    assert "weekly" in gv.limit_warning(a.limits, "codex")            # the warning still finds them by the tool's name


def test_a_reading_that_cannot_be_had_shows_the_last_one_older(monkeypatch):
    got = {"week": (40.0, "2d"), "age": 10.0}
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: None)
    box = [got]
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: box[0])
    a = app(codex_limits=["mac-studio"], ssh={"mac-studio": "st"}, codex_owner={"mac-studio": "Bo"})
    clock = [1000.0]
    monkeypatch.setattr(gv.time, "time", lambda: clock[0])
    gv.App.load_limits(a)
    box[0], clock[0] = None, 1300.0                                   # the next try fails five minutes later
    gv.App.load_limits(a)
    assert a.limits[2][0] == "codex·Bo" and a.limits[2][1]["week"] == (40.0, "2d") and a.limits[2][1]["age"] == 310.0
    assert a.limits[0][1] is None                                      # never had one: still unread


def _rows():
    return [{"id": "a", "machine": "laptop", "status": "working", "project": "a", "cwd": "/p/a"},
            {"id": "b", "machine": "laptop", "status": "idle", "project": "b", "cwd": "/p/b"},
            {"id": "studio/c", "machine": "studio", "status": "idle", "project": "c", "cwd": "/q/c"}]


def test_chats_of_one_project_sit_together_where_its_most_urgent_one_was():
    a = app()
    a.groups = {"of": {"a": {"id": "g1", "name": "God View", "folders": []}, "studio/c": {"id": "g1", "name": "God View", "folders": []}}, "groups": []}
    assert [r["id"] for r in gv.App.by_project(a, _rows())] == ["a", "studio/c", "b"]
    a.groups = {"of": {}, "groups": []}
    assert [r["id"] for r in gv.App.by_project(a, _rows())] == ["a", "b", "studio/c"]


def test_an_older_hub_without_projects_is_left_alone():
    a = app()

    class Old:
        def get(self, path):
            raise gv.HubError("no", code=404)
    a.hub = Old()
    gv.App.load_groups(a)
    gv.App.load_groups(a)
    assert a.groups_off and gv.App.by_project(a, _rows()) == _rows()


def test_project_puts_a_session_in_one_or_starts_one(monkeypatch):
    a = app()
    posts = []

    class Hub:
        def get(self, path):
            return {"groups": [{"id": "g1", "name": "God View", "chats": []}], "of": {}}

        def post(self, path, body):
            posts.append(body)
            return {"groups": [{"id": "g1", "name": "God View", "chats": []}, {"id": "g2", "name": "Site", "chats": []}], "of": {}}
    a.hub, a.msg = Hub(), ""
    r = dict(_rows()[0], view_only=False, tool="claude", title="t")
    answers = [{"new": True}]
    monkeypatch.setattr(a, "pick", lambda *x, **k: (answers.pop(0), ""), raising=False)
    monkeypatch.setattr(a, "ask_line", lambda *x, **k: "Site", raising=False)
    monkeypatch.setattr(gv, "display_name", lambda r: "a")
    gv.App.do_project(a, r)
    assert posts == [{"op": "save", "name": "Site", "folders": [{"machine": "laptop", "path": "/p/a"}]}, {"op": "put", "pane": "a", "group": "g2"}]
    assert a.msg == "a is in Site"


def test_update_shows_what_is_new_and_installs_only_after_a_yes(monkeypatch):
    import types
    calls = []
    fake = types.SimpleNamespace(
        status=lambda: {"ok": True, "why": "", "current": "abc", "behind": 2, "ahead": 0, "dirty": False, "new": ["One", "Two"]},
        apply=lambda: calls.append("apply") or {"ok": True, "updated": True, "why": "updated to def"})
    monkeypatch.setitem(sys.modules, "updater", fake)
    a = app()
    a.msg, a.scr = "", types.SimpleNamespace(refresh=lambda: None)
    a.draw = lambda: None
    asked = []
    a.confirm_card = lambda title, lines, yes="y": (asked.append(lines) or False)
    gv.App.do_update(a)
    assert asked and any("One" in t for t in asked[0]) and calls == []                # shown, then declined: nothing installed
    a.confirm_card = lambda title, lines, yes="y": True
    monkeypatch.setattr(gv, "REOPEN", [])
    assert gv.App.do_update(a) == "quit" and calls == ["apply"] and gv.REOPEN         # closes, and opens again as the new version
    fake.status = lambda: {"ok": True, "why": "", "current": "abc", "behind": 0, "ahead": 0, "dirty": False, "new": []}
    gv.App.do_update(a)
    assert "up to date" in a.msg


def test_no_function_is_defined_twice():
    """The second one quietly replaces the first: that broke every y/n card in gv (push, commit, /update) without a failing test."""
    import ast
    from pathlib import Path
    root = Path(gv.__file__).resolve().parent
    for f in [*root.glob("*.py"), root / "gv", root / "godctl"]:
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]:
            names = [n.name for n in scope.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and not n.decorator_list]
            assert len(names) == len(set(names)), (f.name, sorted({n for n in names if names.count(n) > 1}))


def test_the_yes_card_draws_plain_lines_and_takes_only_its_key():
    import types
    drawn = []
    for yes, key, said in (("\n", "\n", True), ("\n", "y", False), ("y", "y", True), ("y", "\n", False), ("y", "\x1b", False)):
        a = app()
        a.draw, a.scr = lambda: None, types.SimpleNamespace(refresh=lambda: None, get_wch=lambda key=key: key)
        a.C = {k: 0 for k in ("white", "accent", "dim")}
        a.card = lambda title, body, width=0: drawn.extend(t for t, _ in body)
        assert a.confirm_card("push", ["one line"], yes=yes) is said
    assert "one line" in drawn


def test_ctrl_c_on_any_screen_closes_gv_cleanly(monkeypatch):
    import io
    cfg = {**gv.DEFAULTS, "local": "laptop"}
    monkeypatch.setattr(gv, "load_cfg", lambda: cfg)
    class Hub:
        def __init__(self, cfg): pass
        def _open(self): return True
        def connect(self): pass
    monkeypatch.setattr(gv, "Hub", Hub)
    monkeypatch.setattr(gv.curses, "wrapper", lambda f: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(sys, "argv", ["gv"])
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    assert gv.main() == 0 and "Traceback" not in out.getvalue()


def test_gv_offers_to_start_the_hub_only_where_there_is_none(monkeypatch):
    import types
    import setup_here
    made = []
    monkeypatch.setattr(setup_here, "setup", lambda ask: ask("?") == "" and made.append(1))
    monkeypatch.setattr(gv.time, "sleep", lambda s: None)
    tty = types.SimpleNamespace(isatty=lambda: True, write=lambda s: None, flush=lambda: None)
    monkeypatch.setattr(sys, "stdin", tty); monkeypatch.setattr(sys, "stdout", tty); monkeypatch.setattr(sys, "argv", ["gv"])
    no_hub, a_hub = types.SimpleNamespace(_open=lambda: bool(made)), types.SimpleNamespace(_open=lambda: True)
    never = lambda q: pytest.fail("asked")
    assert gv.offer_hub(a_hub, {"hub_ssh": ""}, never) is None and gv.offer_hub(no_hub, {"hub_ssh": "server"}, never) is None
    assert gv.offer_hub(no_hub, {"hub_ssh": ""}, lambda q: "n") is False and not made
    assert gv.offer_hub(no_hub, {"hub_ssh": ""}, lambda q: "") is True and made
    made.clear()
    monkeypatch.setattr(sys, "argv", ["gv", "--wait"])
    assert gv.offer_hub(no_hub, {"hub_ssh": ""}, never) is None

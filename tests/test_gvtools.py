import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod2", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_mod2", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)


def test_pinned_then_recent_then_newest_commit():
    projs = [{"name": "old", "machine": "m", "path": "/a", "recent": 1}, {"name": "fresh", "machine": "m", "path": "/b", "recent": 9},
             {"name": "pin", "machine": "m", "path": "/c", "recent": 0}, {"name": "used", "machine": "s", "path": "/d", "recent": 2}]
    st = {}
    gvtools.toggle_pin(st, "m", "/c")
    gvtools.touch_recent(st, "s", "/d")
    assert [p["name"] for p in gvtools.order_projects(projs, st)] == ["pin", "used", "fresh", "old"]
    assert gvtools.toggle_pin(st, "m", "/c") is False and st["pinned"] == []


def test_state_round_trip(tmp_path):
    p = tmp_path / "state.json"
    gvtools.save_state({"last_tool": "codex"}, str(p))
    assert gvtools.load_state(str(p)) == {"last_tool": "codex"}
    assert gvtools.load_state(str(tmp_path / "missing.json")) == {}


def test_git_marks_and_summary():
    git = {"machines": [{"machine": "mac-studio", "repos": [{"name": "Ledger", "path": "/p/k", "branch": "main", "dirty": 2, "ahead": 1, "behind": 0},
                                                         {"name": "clean", "path": "/p/c", "branch": "main", "dirty": 0, "ahead": 0, "behind": 0}]}]}
    assert gvtools.git_marks(git, "mac-studio", "/p/k") == "2 changed · 1 to push"
    git["machines"][0]["repos"].append({"name": "new", "path": "/p/n", "branch": "main", "dirty": 0, "ahead": -1})
    assert gvtools.git_marks(git, "mac-studio", "/p/n") == "never pushed"
    assert gvtools.git_marks(git, "mac-studio", "/p/c") == "" and gvtools.git_marks(None, "x", "/y") == ""
    lines = gvtools.git_summary(git, lambda m: "studio")
    assert len(lines) == 2 and "Ledger" in lines[0] and "2 changed · 1 to push" in lines[0]
    assert gvtools.git_summary({"machines": []}) == ["everything is committed and pushed"]


def test_limits_from_claude_status_line_and_codex_logs(tmp_path):
    now = 1_000_000.0
    c = tmp_path / "claude.json"
    c.write_text(json.dumps({"t": now - 5, "rate_limits": {"five_hour": {"used_percentage": 8, "resets_at": now + 3600},
                                                           "seven_day": {"used_percentage": 55, "resets_at": now + 3 * 86400}}}))
    cl = gvtools.claude_limits(str(c), now)
    assert cl["5h"] == (8.0, "1h00") and cl["week"] == (55.0, "3.0d")
    c.write_text(json.dumps({"t": now - 5, "rate_limits": {"five_hour": {"used_percentage": 97, "resets_at": now - 60},
                                                           "seven_day": {"used_percentage": 55, "resets_at": now + 86400}}}))
    assert gvtools.claude_limits(str(c), now)["5h"] == (0.0, "reset")          # an old 5-hour reading is not shown as still full
    ev = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {"primary": {"used_percent": 91.0, "window_minutes": 300, "resets_at": now + 60},
                                                                                  "secondary": {"used_percent": 8.0, "window_minutes": 10080, "resets_at": now - 1}}}}
    cx = gvtools.codex_limits_from(["{}", json.dumps(ev), "not json"], now)
    assert cx["5h"] == (91.0, "0h01") and cx["week"] == (0.0, "reset")        # a window that already reset reads 0
    assert gvtools.limits_line([("claude", cl), ("codex", cx), ("other", None)]) == "claude 5h 8% · wk 55%   codex 5h 91% · wk 0%   other ?"
    assert gvtools.limits_hot(cl, cx) and not gvtools.limits_hot(cl)


def test_resume_commands_are_safe_and_per_tool():
    assert gvtools.resume_command({"tool": "claude", "id": "c5216a2d-dd31"}) == "claude --resume c5216a2d-dd31"
    assert gvtools.resume_command({"tool": "codex", "id": "01a2-ff"}) == "codex resume 01a2-ff"
    assert gvtools.resume_command({"tool": "opencode", "id": "ses_abc"}) == "opencode -s ses_abc"
    assert gvtools.resume_command({"tool": "claude", "id": "x; rm -rf ~"}) is None
    argv = gvtools.resume_argv({"tool": "claude", "id": "abc", "cwd": "/Users/me/my proj", "title": "t"}, "my-studio")
    assert argv[:4] == ["ssh", "-o", "ConnectTimeout=8", "my-studio"] and "'/Users/me/my proj'" in argv[-1].replace("'\"'\"'", "'")
    items = gvtools.past_items({"local_past": [{"id": "a1", "tool": "claude", "updated": 5, "title": "fix login"}],
                                "machines": [{"machine": "mac-studio", "past": [{"id": "b2", "tool": "codex", "updated": 9, "cwd": "/u/Ledger"},
                                                                                {"id": "c3", "tool": "x"}]}]},
                               "homeserver")
    assert [(x["id"], x["machine"]) for x in items] == [("a1", "homeserver"), ("b2", "mac-studio")]   # titled first
    assert items[1]["title"] == "(untitled) · Ledger"


def test_project_names_match_the_hub():
    assert gvtools.valid_name("gv-test") and gvtools.valid_name("my project 2")
    assert not any(gvtools.valid_name(n) for n in ("", ".hidden", "a/b", "-x", "end.", "x" * 65))


def test_desk_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(gvtools, "TERMSETUP", str(tmp_path))
    assert gvtools.autosnap(False) == "auto-snap off" and not gvtools.autosnap_on()
    assert gvtools.autosnap() == "auto-snap on" and gvtools.autosnap_on()
    gvtools.tidy()
    assert (tmp_path / "tidy-request").exists()


def test_autostart_plist_is_written_not_loaded(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(gvtools.subprocess, "run", lambda *a, **k: calls.append(a))
    p = tmp_path / "x.plist"
    gvtools.set_autostart(True, "/bin/gv", str(p))
    assert p.exists() and gvtools.autostart_on(str(p)) and calls == []
    gvtools.set_autostart(False, "/bin/gv", str(p))
    assert not p.exists()


def test_cli_options():
    cfg = dict(gv.DEFAULTS, local="office-laptop", short={"mac-studio": "studio"})
    assert gv.cli_opts(["new", "my", "app", "--on", "studio", "--with", "codex"], cfg, {}) == ("my app", "mac-studio", "codex")
    assert gv.cli_opts(["new", "x"], cfg, {"last_machine": "homeserver", "last_tool": "opencode"}) == ("x", "homeserver", "opencode")
    assert gv.cli_opts(["."], cfg, {}) == (None, "office-laptop", "claude")


def test_palette_ranks_name_matches_first():
    items = ["/peek   show its latest screen without opening it", "/autosnap   turn auto-snap off", "/mux   a tmux session",
             "→ stockTrade   claude"]
    assert gv.rank("auto", items, lambda x: x)[0].startswith("/autosnap")
    assert gv.rank("stock", items, lambda x: x) == ["→ stockTrade   claude"]
    assert gv.rank("", items, lambda x: x) == items


def test_context_use_read_from_the_screen():
    assert gv.ctx_used({"screen": ["work", "  Opus 5.5 | herdr-web | main | ctx:77%", "⏵⏵ auto mode on"]}) == 77
    assert gv.ctx_used({"screen": ["", "  gpt-6 medium · 62% context left · ~/x"]}) == 38
    assert gv.ctx_used({"screen": ["nothing here"], "last": []}) is None


def test_asleep_means_a_day_without_activity():
    day = gv.QUIET_S
    assert gv.asleep({"status": "idle", "since": day}) and gv.asleep({"status": "done", "since": day + 5})
    assert not gv.asleep({"status": "idle", "since": day - 60})
    assert not gv.asleep({"status": "blocked", "since": day * 3}) and not gv.asleep({"status": "working", "since": day * 3})


def test_limit_warning_only_for_the_agent_being_started():
    lim = [("claude", {"5h": (85.0, "1h10"), "week": (56.0, "3.0d")}), ("codex", {"5h": (10.0, "")}), ("codex·studio", {"week": (91.0, "2.0d")})]
    assert gv.limit_warning(lim, "claude") == "Claude has used 85% of its 5-hour limit (resets in 1h10)"
    assert gv.limit_warning(lim, "codex") == "Codex has used 91% of its weekly limit (resets in 2.0d)"
    assert gv.limit_warning(lim, "opencode") == "" and gv.limit_warning([], "claude") == ""



def test_limit_warning_ignores_the_readings_age():
    # the real readings carry "age" (a float) beside the limits; starting a project once died unpacking it
    lim = [("claude", {"age": 2.7, "5h": (27.0, "2h31"), "week": (83.0, "2.5d")}), ("codex", {"5h": (0.0, "reset"), "age": 289884.4})]
    assert gv.limit_warning(lim, "claude") == "Claude has used 83% of its weekly limit (resets in 2.5d)"
    assert gv.limit_warning(lim, "codex") == ""


def test_unread_when_a_session_stops_working():
    prev = {"a": "working", "b": "working", "c": "idle", "d": "working"}
    rows = [{"id": "a", "status": "done"}, {"id": "b", "status": "working"}, {"id": "c", "status": "done"}, {"id": "d", "status": "blocked"},
            {"id": "e", "status": "idle"}]
    assert gv.new_unread(prev, rows) == {"a", "d"}
    assert gv.new_unread({}, rows) == set()                     # first look: nothing is "new"


def test_next_goes_oldest_waiting_first_then_new_then_wraps():
    rows = [{"id": "w1", "status": "blocked", "since": 60}, {"id": "w2", "status": "blocked", "since": 600},
            {"id": "n1", "status": "done", "since": 30}, {"id": "x", "status": "idle", "since": 5}]
    unread = {"n1"}
    assert gv.next_target(rows, None, unread) == "w2"           # waited longest
    assert gv.next_target(rows, "w2", unread) == "w1"
    assert gv.next_target(rows, "w1", unread) == "n1"
    assert gv.next_target(rows, "n1", unread) == "w2"           # wraps
    assert gv.next_target(rows, "x", set()) == "w2" and gv.next_target([{"id": "x", "status": "idle", "since": 1}], None, set()) is None


def test_template_is_written_once_filled_in_and_never_overwrites_edits(tmp_path):
    d = str(tmp_path / "tpl")
    gvtools.ensure_template(d)
    (tmp_path / "tpl" / "BACKLOG.md").write_text("mine {{name}}\n")
    (tmp_path / "tpl" / "docs").mkdir()
    (tmp_path / "tpl" / "docs" / "NOTES.md").write_text("on {{machine}} with {{agent}}, {{date}}\n")
    (tmp_path / "tpl" / ".DS_Store").write_bytes(b"\x00\x01")
    (tmp_path / "tpl" / "README.md.bak-1").write_text("old")
    gvtools.ensure_template(d)                                           # second run keeps my edit
    f = gvtools.template_files("demo", "studio", "codex", d, "2026-12-18")
    assert f["BACKLOG.md"] == "mine demo\n" and f["docs/NOTES.md"] == "on studio with codex, 2026-12-18\n"
    assert {"AGENTS.md", "CLAUDE.md", "PROGRESS.md", "IDEAS.md", ".gitignore", "README.md"} <= set(f)
    assert ".DS_Store" not in f and "README.md.bak-1" not in f
    assert gvtools.template_files("x", "m", "a", str(tmp_path / "none")) == {}


def test_every_new_project_gets_git_the_template_and_a_first_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(gvtools, "TEMPLATE_DIR", str(tmp_path / "tpl"))
    monkeypatch.setattr(gvtools.ensure_template, "__defaults__", (str(tmp_path / "tpl"),))
    monkeypatch.setattr(gvtools.template_files, "__defaults__", (str(tmp_path / "tpl"), None))
    e = gv.new_project_extras("demo", "studio", "claude")
    assert e["git"] == "init" and e["first_commit"] and "AGENTS.md" in e["template_files"]
    import projects
    projects.template_files(e["template_files"])                         # the hub/beacon accepts what gv sends


def test_gv_has_every_god_view_theme_in_the_same_order():
    import re
    src = open(gvtools.THEMES_JS).read()
    web = re.findall(r"^\s*\['([a-z0-9-]+)',", src, re.M)
    themes = gvtools.load_themes()
    assert [t["id"] for t in themes] == web and len(web) >= 20
    for t in themes:
        c = gvtools.theme_colors(t)
        assert all(16 <= gvtools.xterm256(v) <= 255 for v in c.values())
    assert gvtools.xterm256("#000000") == 16 and gvtools.xterm256("#ffffff") == 231
    assert gvtools.load_themes("/nonexistent")[0]["id"] == "black"              # no file: still works, gv's own look


def test_globe_camera_glides_and_marking_does_not_move_it():
    import gvglobe, math
    ms = [{"name": n, "agents": ["idle"]} for n in ("laptop", "studio", "tserver")]

    def worst_step(keep):
        st, prev, worst = {}, None, 0.0
        for i in range(40):
            d = st if keep else {}
            gvglobe.frame(60, 20, 10 + i / 12, ms, focus="laptop" if i < 20 else "studio", zoom=1.0, cam_state=d)
            if prev is not None:
                worst = max(worst, abs((d["cam"] - prev + math.pi) % (2 * math.pi) - math.pi))
            prev = d["cam"]
        return worst
    assert worst_step(True) < 0.5 * worst_step(False)                            # glides instead of snapping
    a = gvglobe.frame(60, 20, 5.0, ms, mark=None)
    b = gvglobe.frame(60, 20, 5.0, ms, mark="studio")
    assert len(a) == len(b) and a != b                                           # same planet, studio lit up


def test_folder_shell_ls_cd_tab_and_enter_like_a_terminal():
    tree = {"~": ["Desktop", "Documents", "Projects"], "~/Desktop": ["AI Projects", "School"], "~/Desktop/AI Projects": [],
            "~/Projects": [], "~/Desktop/School": []}

    def lister(p):
        if p not in tree:
            raise ValueError(f"{p} is not a folder")
        return {"path": p, "dirs": tree[p]}
    sh = gvtools.FolderShell(lister, "~")
    assert sh.run("ls") == (["Desktop    Documents  Projects"], None)
    assert sh.complete("cd Des") == ("cd Desktop/", [])
    assert sh.complete("cd D") == ("cd D", ["Desktop", "Documents"])               # several: shows them, keeps what you typed
    assert sh.complete("cd Desktop/ai") == ("cd Desktop/AI Projects/", [])           # case doesn't matter, deeper paths work
    assert sh.complete("cd") == ("cd ", [])
    assert sh.run("cd Desktop/AI Projects/")[1] is None and sh.cwd == "~/Desktop/AI Projects"
    sh.run("cd ..")
    assert sh.cwd == "~/Desktop"
    sh.run("School")                                                                   # a folder name alone goes there
    assert sh.cwd == "~/Desktop/School"
    assert sh.run("cd nowhere") == (["~/Desktop/School/nowhere is not a folder"], None) and sh.cwd == "~/Desktop/School"
    sh.run("cd ~")
    assert sh.cwd == "~" and sh.run("cd ../..")[1] is None and sh.cwd == "~"         # can't climb above home
    sh.run("cd Projects")
    assert sh.run("") == ([], "~/Projects") and sh.run("pwd") == (["~/Projects"], None)


def test_folder_shell_handles_spaces_and_long_names():
    tree = {"~": ["Desktop"], "~/Desktop": ["AI Projects"], "~/Desktop/AI Projects": ["01_Agents", "02_Tools", "Zed"]}
    sh = gvtools.FolderShell(lambda p: {"path": p, "dirs": tree[p]}, "~")
    assert sh.complete("cd Desktop/AI Projects/Z") == ("cd Desktop/AI Projects/Zed/", [])
    assert sh.complete("cd Desktop/AI Projects/0") == ("cd Desktop/AI Projects/0", ["01_Agents", "02_Tools"])
    assert sh.complete("Desk") == ("Desktop/", [])
    rows = gvtools.columns(["a", "b", "x" * 80, "c"], 90)
    assert len(rows) == 2 and "…" in rows[0] and max(map(len, rows)) <= 90


def test_state_strip_reads_the_hubs_log():
    now = 10000
    log = [[now - 3000, "idle", "working"], [now - 1000, "working", "blocked"]]
    s = gvtools.state_strip(log, now, 3600, 12, "blocked", 1000)           # 5 min a character
    assert s[0] == "idle"                                                  # before the first change: what it changed from
    assert s[3] == "working" and s[7] == "working"
    assert s[-1] == "blocked" and s[-3] == "blocked"
    s = gvtools.state_strip([], now, 3600, 12, "working", 600)              # no log: only the current stretch is known
    assert s[:9] == [None] * 9 and s[-1] == "working"


def test_limit_bars():
    assert gvtools.bar(50, 10) == "█████░░░░░" and gvtools.bar(130, 4) == "████" and gvtools.bar(None, 3) == "░░░"
    rows = gvtools.limit_rows([("claude", {"5h": (46.0, "2h"), "week": (68.0, "2.6d"), "age": 1}), ("codex", None)])
    assert rows == [("claude", "5h", 46.0, "2h"), ("claude", "wk", 68.0, "2.6d")]


def test_gist_says_what_you_asked_last_and_how_it_answered():
    import gvtools
    m = lambda role, text: {"role": role, "items": [{"t": "text", "text": text}, {"t": "tool", "text": "ignored"}]}
    msgs = [m("user", "set up the repo"), m("assistant", "Done."), m("user", "fix the   login tests please"),
            m("assistant", "All 12 login tests pass now. I also cleaned up the fixtures.")]
    g = gvtools.gist(msgs)
    assert g == "asked: fix the login tests please · last: All 12 login tests pass now."
    assert gvtools.gist([]) == ""
    long = gvtools.gist([m("user", "x" * 300), m("assistant", "y" * 300)], width=80)
    assert len(long) <= 80 and long.startswith("asked: x") and "last: y" in long


# ---- dash preview from the chat, and /usage's overview

def _m(role, text):
    return {"role": role, "items": [{"t": "text", "text": text}]}


def test_md_lines_cleans_markdown():
    out = gvtools.md_lines("## Plan\n\nSome **bold** and `code` and [a link](http://x).\n- one\n- two\n```\nx = 1\n```\n| a | b |\n|---|---|\n| 1 | 2 |", 60)
    texts = [t for t, _ in out]
    assert out[0] == ("Plan", "head")
    assert "Some bold and code and a link." in texts
    assert ("• one", "bullet") in out and ("• two", "bullet") in out
    assert ("  x = 1", "quote") in out
    assert not any("---" in t for t in texts) and "| 1 | 2 |" in texts
    assert not any("**" in t or "`" in t for t in texts)


def test_md_lines_wraps_bullets_under_their_text():
    out = gvtools.md_lines("- " + "word " * 30, 30)
    assert out[0][0].startswith("• ") and all(len(t) <= 30 for t, _ in out)
    assert all(t.startswith("  ") for t, _ in out[1:])


def test_preview_shows_ask_answer_and_now():
    msgs = [_m("user", "old"), _m("assistant", "old answer"), _m("user", "fix the dash"), _m("assistant", "Let me look."),
            _m("assistant", "Done: **moved** usage.\n- preview reads chat")]
    screen = ["⏺ Bash(pytest -q)", "  ⎿  running", "> ", "  ? for shortcuts"]
    out = gvtools.preview_lines(msgs, screen, 80, 10, "claude", "working")
    assert out[0] == ("you    fix the dash", "you")
    first = next(x for x in out if x[1].startswith("label:"))
    assert first[0].startswith("claude Done: moved usage.")
    assert ("        • preview reads chat"[1:], "bullet") in out
    assert out[-1][0].startswith("now    ") and out[-1][1] == "now"
    assert len(out) <= 10


def test_preview_cuts_long_answer_and_ask():
    msgs = [_m("user", "x " * 200), _m("assistant", "\n".join(f"line {i}" for i in range(50)))]
    out = gvtools.preview_lines(msgs, [], 40, 8, "codex", "idle")
    assert len(out) == 8
    assert sum(1 for _, st in out if st == "you") == 2 and out[1][0].endswith("…")
    assert "more lines" in out[-1][0]


def test_preview_falls_back_to_screen_without_chrome():
    screen = ["⏺ Wrote file", "plain text", "> ", "  esc to interrupt · shift+tab"]
    out = gvtools.preview_lines([], screen, 80, 10)
    texts = [t for t, _ in out]
    assert "plain text" in texts and not any("esc to interrupt" in t for t in texts) and ">" not in [t.strip() for t in texts]


def test_preview_working_on_new_request_without_answer():
    out = gvtools.preview_lines([_m("assistant", "old"), _m("user", "next task")], [], 80, 6, "claude", "working")
    assert out[0][0] == "you    next task" and not any("old" in t for t, _ in out)


def test_hot_limits_only_past_threshold():
    items = [("claude", {"5h": (82.0, "1h"), "week": (40.0, "3d")}), ("codex", {"5h": (71.0, "2h")}), ("codex·studio", None)]
    assert gvtools.hot_limits(items) == ["claude 5h 82%", "codex 5h 71%"]
    assert gvtools.hot_limits(items, at=90) == []


def test_usage_overview_filters_and_tallies():
    items = [("claude", {"5h": (20.0, "4h"), "week": (79.0, "5d")}), ("codex", {"5h": (5.0, "2h")})]
    now = 1_700_000_000
    heat = {str(int(now // 3600)): 1800}
    full = gvtools.usage_overview(items, heat, {}, now)
    texts = [t for t, _ in full]
    assert any("claude" in t and "79%" in t for t in texts) and any("codex" in t for t in texts)
    assert any(t.startswith("  today · agents worked 30m") for t in texts)
    assert sum(1 for t in texts if t.startswith("    ") and t[4:7].isalpha() and "%" not in t) == 7   # 7 day rows
    only = [t for t, _ in gvtools.usage_overview(items, heat, {}, now, "codex")]
    assert any("codex" in t for t in only) and not any("claude" in t for t in only) and not any("today" in t for t in only)


def test_preview_uses_final_words_skips_tips_and_continuation():
    ans = {"role": "assistant", "items": [{"t": "text", "text": "Reading the code."}, {"t": "tool"}, {"t": "text", "text": "All done."}]}
    msgs = [_m("user", "do it"), ans, _m("user", gvtools._CONTINUED + ". Summary: …")]
    screen = ["⏺ Edit(gv)", "  ⎿ Tip: shift+tab to cycle"]
    out = gvtools.preview_lines(msgs, screen, 80, 10, "claude", "working")
    texts = [t for t, _ in out]
    assert texts[0] == "you    do it" and "claude All done." in texts and not any("Reading" in t for t in texts)
    assert texts[-1] == "now    ⏺ Edit(gv)"

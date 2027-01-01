"""The dashboard art: links on the globe, big letters, the week heatmap, the cat, the opening sweep, and the hub's working-hours tally."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gvglobe  # noqa: E402
import gvtools  # noqa: E402
import server  # noqa: E402


def text(rows):
    return "\n".join("".join(t for t, _ in r) for r in rows)


def colours(rows):
    return {c for r in rows for _, c in r}


MS = [{"name": "laptop", "agents": ["working"], "labels": ["a"], "link_age": 2, "pulse": 0.3},
      {"name": "tserver", "agents": [], "labels": [], "hub": True},
      {"name": "studio", "agents": [], "labels": [], "link_age": 500}]


def test_links_draw_and_a_dead_link_is_red():
    rows = gvglobe.frame(70, 26, 5.0, MS)
    assert "bad" in colours(rows)                     # studio hasn't reported for 500 s: red dashes
    plain = gvglobe.frame(70, 26, 5.0, [dict(m, link_age=None, pulse=None) for m in MS])
    assert text(rows) != text(plain)


def test_link_arc_stays_off_the_planet():
    a, b = gvglobe.orbit_point(0, 3, 1.0), gvglobe.orbit_point(2, 3, 1.0)
    for i in range(11):
        p = gvglobe.link_point(a, b, i / 10)
        assert sum(c * c for c in p) ** 0.5 >= 1.08 - 1e-9
    assert gvglobe.link_point(a, b, 0) == tuple(a) or all(abs(x - y) < 1e-9 for x, y in zip(gvglobe.link_point(a, b, 0), a))


def test_sweep_recolours_without_changing_text():
    rows = gvglobe.frame(40, 16, 0.5, MS, intro=0.4)
    plain = gvglobe.frame(40, 16, 0.5, MS, intro=1.0)
    assert len(rows) == 16 and all(sum(len(t) for t, _ in r) == 40 for r in rows)
    assert gvglobe.sweep(plain, 1.0, 40) == plain


def test_bigtext():
    rows = gvtools.bigtext("1 NEEDS YOU")
    assert len(rows) == 5 and "█" in rows[0]
    assert gvtools.bigwidth("12:30") == max(len(r) for r in gvtools.bigtext("12:30"))


def test_heat_grid_levels_and_future_hours():
    now = time.mktime((2026, 12, 18, 14, 30, 0, 0, 0, -1))
    h = int(now // 3600)
    grid = gvtools.heat_grid({str(h): 3600, str(h - 1): 1800, str(h - 30): 360}, now)
    assert len(grid) == 7 and grid[-1][0] == "Fri"
    today = grid[-1][1]
    assert today[14] == 5 and today[13] in (2, 3) and today[15] is None and today[0] == 0


def test_pets_and_moods():
    assert gvtools.mascot(0, 0, 0)[1] == "idle"
    assert gvtools.mascot(0, 3, 0)[1] == "working"
    assert gvtools.mascot(1, 3, 0, cheer=True)[1] == "blocked"
    assert gvtools.mascot(0, 3, 0, cheer=True)[1] == "cheer"
    assert gvtools.mascot(0, 0, 0, night=True)[1] == "yawn"
    for p in gvtools.PET_NAMES:
        for mood in ("idle", "working", "blocked", "cheer", "yawn"):
            lines, _ = gvtools.mascot(1 if mood == "blocked" else 0, 1 if mood == "working" else 0, 0.3, pet=p,
                                      cheer=mood == "cheer", night=mood == "yawn")
            assert len(lines) == 3 and all(len(l) <= 12 for l in lines)
    assert gvtools.mascot(0, 0, 0, pet="nope")[0][1].startswith("( -.- )")


def test_halfblock_is_three_rows():
    rows = gvtools.halfblock("12:45")
    assert len(rows) == 3 and any("▀" in r or "▄" in r for r in rows)


def test_today_totals():
    now = time.mktime((2026, 12, 18, 14, 30, 0, 0, 0, -1))
    h = int(now // 3600)
    secs, done, asked = gvtools.today({str(h): 1200, str(h - 2): 600, str(h - 20): 9999}, {str(h): [2, 1], str(h - 20): [9, 9]}, now)
    assert secs == 1800 and done == 2 and asked == 1
    assert gvtools.hm(3900) == "1h 05m" and gvtools.hm(300) == "5m"


def test_screen_styling():
    out = gvtools.style_screen(["╭────╮", "│ > fix it │", "⏺ Edit(a.py)", "  3 +  new", "  4 -  old", "Error: no", "", "", "", "  ? for shortcuts", ""])
    assert out[0] == ("> fix it", "prompt")
    kinds = [k for _, k in out]
    assert kinds == ["prompt", "tool", "add", "del", "error", "plain", "hint"]


def test_sun_and_night_side():
    import calendar
    lat, lon = gvglobe.sun_position(calendar.timegm((2026, 12, 21, 12, 0, 0)))
    assert abs(lon) < 0.01 and -0.42 < lat < -0.40              # noon UTC at the solstice: over Greenwich, Tropic of Capricorn
    rows = gvglobe.frame(40, 16, 0.0, [], sun=(lat, lon))
    assert "night" in colours(rows) and "land" in colours(rows)


def test_hub_tallies_working_hours(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "STATE_FILE", tmp_path / "s.json")
    server.HEAT.clear(); server.HEAT_OPEN.clear(); server.STATE_LOG.clear()
    t0 = 3600 * 500000 + 1800                          # half past an hour
    server.note_states([{"pane": "w1", "from": "idle", "to": "working"}], "", now=t0)
    server.note_states([{"pane": "w1", "from": "working", "to": "idle"}], "", now=t0 + 3600)
    assert server.HEAT[str(500000)] == 1800 and server.HEAT[str(500001)] == 1800
    server.note_states([{"pane": "w2", "from": "idle", "to": "working"}], "", now=t0 + 3600)
    v = server.heat_view(now=t0 + 3600 + 600)
    assert v[str(500001)] == 2400 and str(500001) in server.HEAT and server.HEAT[str(500001)] == 1800
    assert server.HEAT_EV[str(500001)][0] == 1
    server.note_states([{"pane": "w2", "from": "working", "to": "blocked"}], "", now=t0 + 3700)
    assert server.HEAT_EV[str(500001)][1] == 1


def test_solid_globe_has_land_sea_night_and_city_lights():
    import calendar
    sun = gvglobe.sun_position(calendar.timegm((2026, 12, 19, 1, 0, 0)))     # evening in the Americas
    found = set()
    for t in (0.0, 20.0, 40.0, 60.0, 80.0, 100.0):
        rows = gvglobe.frame(64, 26, t, [], sun=sun, now=0, sky=False)
        found |= colours(rows)
    assert {"land", "ocean", "night", "city"} <= found
    assert not any(ch in text(gvglobe.frame(64, 26, 0.0, [], sun=sun, sky=False)) for ch in "⣿")   # no braille planet in solid mode


def test_sky_sun_and_moon():
    import calendar
    now = calendar.timegm((2026, 12, 19, 1, 0, 0))
    rows = gvglobe.frame(64, 26, 10.0, [], sun=gvglobe.sun_position(now), now=now)
    assert "sun" in colours(rows) and "O" in text(rows)
    assert 0 <= gvglobe.moon_phase(now) < 1
    assert abs(gvglobe.moon_phase(947182440)) < 1e-9                       # the reference new moon


def test_aurora_draws_curtains():
    rows = gvglobe.frame(64, 26, 3.0, [], sun=None, aurora=True, sky=False)
    assert {"aurora"} & colours(rows) and "│" in text(rows) or "┃" in text(rows)


def test_a_machine_that_needs_you_pulses():
    ms = [{"name": "a", "agents": ["blocked"], "labels": ["x"]}]
    assert "bad" in colours(gvglobe.frame(64, 26, 5.0, ms, sky=False))


def test_away_and_since_summary():
    now = time.mktime((2026, 12, 19, 9, 0, 0, 0, 0, -1))
    assert not gvtools.away_long_enough(None, now)
    assert gvtools.away_long_enough(now - 5 * 3600, now)
    assert not gvtools.away_long_enough(now - 600, now)
    left = now - 10 * 3600
    h = int(left // 3600)
    heat = {str(h + 2): 3600, str(h + 3): 1800}
    ev = {str(h + 2): [2, 1], str(h - 5): [9, 9]}
    events = [{"t": left + 100, "id": "a", "from": "working", "to": "idle"}, {"t": left - 100, "id": "b", "from": "working", "to": "idle"},
              {"t": left + 200, "id": "a", "from": "working", "to": "done"}]
    s = gvtools.since_summary(left, now, heat, ev, events, {"a": "Ledger"})
    assert s["worked"] == 5400 and s["finished"] == 2 and s["needed"] == 1 and s["finished_names"] == ["Ledger"]


def test_nudges_at_ten_then_every_twenty():
    nudged = {}
    assert gvtools.nudges_due({"a": 300}, nudged, 1000) == []
    assert gvtools.nudges_due({"a": 650}, nudged, 1350) == ["a"]
    assert gvtools.nudges_due({"a": 900}, nudged, 1600) == []
    assert gvtools.nudges_due({"a": 1900}, nudged, 2600) == ["a"]
    assert gvtools.nudges_due({}, nudged, 2700) == [] and nudged == {}


def test_wrap_up_prompt_never_pushes():
    assert "do not push" in gvtools.WRAP_UP and "PROGRESS.md" in gvtools.WRAP_UP and "BACKLOG.md" in gvtools.WRAP_UP


def test_change_badge_and_text():
    import gvtools
    assert gvtools.delta_badge({"files": 3}) == "Δ3"
    assert gvtools.delta_badge({"files": 0, "commits_today": 2}) == "✓2"
    assert gvtools.delta_badge({"files": 250}) == "Δ99+"
    assert gvtools.delta_badge({}) == ""
    assert gvtools.changes_text({"files": 1, "add": 5, "del": 2, "commits_today": 1}) == "1 file not committed +5 −2 · 1 commit today"
    assert gvtools.changes_text({}) == "nothing changed"


def test_diff_lines_are_coloured_by_kind():
    import gvtools
    kinds = [k for _, k in gvtools.style_diff(["── not committed yet", "diff --git a/x b/x", "--- a/x", "+++ b/x", "@@ -1 +1 @@",
                                               "-old", "+new", " same", "── committed today", "abc1234 14:02 Fix it", " x | 2 +-"])]
    assert kinds == ["head", "file", "meta", "meta", "hunk", "del", "add", "plain", "head", "commit", "meta"]


def test_change_stat_on_a_scratch_repo(tmp_path):
    import subprocess, gitview
    r = tmp_path / "proj"
    r.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(r), *a], capture_output=True, check=True)
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "start")
    (r / "a.txt").write_text("one\ntwo\n")
    s1 = gitview.change_stat(str(r))
    assert s1["files"] == 1 and s1["commits_today"] == 1
    run("add", "a.txt")
    s2 = gitview.change_stat(str(r))
    assert s2["add"] == 2 and s2["sig"] != s1["sig"]
    assert gitview.change_stat(str(tmp_path)) is None


def test_the_hub_keeps_a_reporters_change_count_and_drops_junk():
    import beacon
    ok = beacon._clean_changes({"files": 3, "add": 10, "del": "2", "commits_today": 1, "head": "abc123", "sig": "0f0f", "top": "/x"})
    assert ok["files"] == 3 and ok["del"] == 2 and ok["head"] == "abc123"
    assert beacon._clean_changes({"sig": "<script>"}) is None
    assert beacon._clean_changes("nope") is None


def _usage_payload():
    day = lambda d, n: {"d": d, "in": n, "out": 0, "reason": 0, "cache": 5, "msgs": 1}
    return {"local_name": "homeserver", "machines": [
        {"machine": "mac-studio", "usage_other": {"codex": {"totals": {"sessions": 3}, "days": [day("2026-12-18", 1000), day("2026-12-10", 500)],
                                                             "models": [{"model": "gpt-6.3-astra", "tokens": 1500}], "projects": [{"cwd": "/u/stockTrade", "tokens": 1500}]}},
         "usage": {"totals": {"sessions": 1}, "days": [day("2026-12-18", 7)], "models": [{"model": "qwen-fast", "tokens": 7}], "projects": []}},
        {"machine": "office-laptop", "usage_other": {"claude": {"totals": {"sessions": 2}, "days": [day("2026-12-17", 300)],
                                                               "models": [{"model": "claude-opus-5-5", "tokens": 300}], "projects": [{"cwd": "/u/herdr-web", "tokens": 300}]}}}]}


def test_usage_filters_by_agent_machine_model_and_project():
    import time, gvtools
    now = time.mktime((2026, 12, 18, 12, 0, 0, 0, 0, -1))
    text = lambda f: "\n".join(t for t, _ in gvtools.usage_report(_usage_payload(), f, now))
    assert "codex" in text("codex") and "claude " not in text("codex").split("models")[0]
    assert "office-laptop" in text("office") and "mac-studio" not in text("office").split("models")[0]
    assert "is a model or project" in text("opus") and "claude-opus-5-5" in text("opus")
    assert "stockTrade" in text("stocktrade")
    assert "nothing matches" in text("zzz")
    full = text("")
    assert "1k" in full and "all" in full          # codex today = 1000 tokens


DESK = [{"n": "Dell AW3418HW", "x": 0, "y": 0, "w": 2560, "h": 1080, "vx": 0, "vy": 0, "vw": 2560, "vh": 1050},
        {"n": "LG ULTRAWIDE", "x": 2560, "y": -709, "w": 1080, "h": 2560, "vx": 2560, "vy": -646, "vw": 1080, "vh": 2497}]


def test_desk_spots_fill_lg_then_a_dell_grid_and_skip_taken_ones():
    import gvtools
    allspots = gvtools.desk_spots(DESK)
    assert len(allspots) == 4 + 6
    assert all(s[0] >= 2560 for s in allspots[:4]) and all(s[2] <= 2560 for s in allspots[4:])
    taken = [allspots[0], [0, 30, 800, 500]]              # a window in the LG's top-right spot and one top-left on the Dell
    free = gvtools.desk_spots(DESK, taken)
    assert allspots[0] not in free and allspots[4] not in free and len(free) == 8


def test_desk_spots_without_the_lg_use_the_main_display():
    import gvtools
    lap = [{"n": "Built-in Retina Display", "x": 0, "y": 0, "w": 1512, "h": 982, "vx": 0, "vy": 0, "vw": 1512, "vh": 950}]
    spots = gvtools.desk_spots(lap)
    assert len(spots) == 6 and spots[0][0] == 0
    assert gvtools.desk_spots([]) == []


def test_only_windows_running_a_gv_open_script_count_as_popped_out():
    import gvtools
    assert gvtools.runs_open_script("/dev/ttys009", "/bin/zsh -l /Users/x/.cache/gv/open-mac-studio-wA-p1.sh\npython gvproxy.py")
    assert not gvtools.runs_open_script("/dev/ttys009", "-zsh\nclaude")
    assert not gvtools.runs_open_script("", "anything")


def test_pet_levels_follow_a_slow_curve():
    import gvtools as g
    assert [g.xp_for(n) for n in (1, 2, 3, 10, 20)] == [0, 25, 75, 1125, 4750]
    assert g.pet_level(0) == (1, 0, 25) and g.pet_level(80)[0] == 3 and g.pet_level(4750)[0] == 20
    assert g.pet_title(1) == "hatchling" and g.pet_title(25) == "legend"
    assert g.pet_hat(2) is None and g.pet_hat(3)[0] == "party hat" and g.pet_hat(12)[0] == "crown"


def test_xp_awards_level_ups_and_unlocks():
    import gvtools as g
    st = {}
    assert g.award(st, "nonsense") == (0, [])
    gain, ms = g.award(st, "new_project", 17)                 # 255 xp: level 5
    assert gain == 255 and "level 5" in ms and any("fox" in m for m in ms) and "new hat: party hat" in ms
    assert g.petlife(st)["stats"]["new_project"] == 17
    assert g.pet_unlocked("fox", 5) and not g.pet_unlocked("dragon", 19) and g.pet_unlocked("cat", 1)


def test_the_daily_streak_counts_days_in_a_row_and_resets_after_a_gap():
    import time, gvtools as g
    st, d0 = {}, time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    assert g.award_day(st, d0)[0] == 10
    assert g.award_day(st, d0 + 3600) == (0, [])              # same day: nothing more
    assert g.award_day(st, d0 + 86400)[0] == 12 and g.petlife(st)["streak"] == 2
    g.award_day(st, d0 + 4 * 86400)
    assert g.petlife(st)["streak"] == 1 and g.petlife(st)["best_streak"] == 2


def test_new_pets_have_every_mood_and_the_card_shows_whats_next():
    import gvtools as g
    for p in ("fox", "axolotl", "dragon"):
        assert set(g.PETS[p]) >= {"idle", "working", "blocked", "cheer", "yawn"}
        for mood in ("idle", "working", "blocked", "cheer", "yawn"):
            lines, _ = g.mascot(mood == "blocked", mood == "working", 1.0, pet=p, cheer=mood == "cheer", night=mood == "yawn")
            assert len(lines) == 3
    text = "\n".join(t for t, _ in g.pet_card({"pet": "owl", "pet_name": "Hoot"}))
    assert "Hoot the owl · level 1 hatchling" in text and "next: title apprentice at level 3" in text or "next:" in text
    assert "fox🔒5" in text


def test_later_sends_only_to_free_sessions_and_waits_between():
    import gvtools as g
    rows = [{"id": "a", "status": "idle"}, {"id": "b", "status": "blocked"}, {"id": "c", "status": "working"},
            {"id": "d", "status": "done"}, {"id": "e", "status": "idle", "view_only": True}]
    q = {k: ["next task"] for k in "abcde"}
    due = [r["id"] for r, _ in g.later_due(rows, q, {}, 1000)]
    assert due == ["a", "d"]
    assert [r["id"] for r, _ in g.later_due(rows, q, {"a": 990}, 1000)] == ["d"]      # just sent: wait


def test_timeline_merges_status_prompts_answers_and_commits_in_order():
    import time, gvtools as g
    t0 = time.mktime((2026, 12, 19, 9, 0, 0, 0, 0, -1))
    log = [[t0 + 60, "idle", "working"], [t0 + 600, "working", "blocked"], [t0 + 700, "blocked", "working"], [t0 + 900, "working", "idle"]]
    msgs = [{"role": "user", "time": (t0 + 30) * 1000, "items": [{"t": "text", "text": "fix the login bug"}]},
            {"role": "assistant", "time": t0 + 890, "items": [{"t": "text", "text": "Fixed it and added a test."}]}]
    out = g.timeline_lines(log, msgs, [(t0 + 880, "abc1234def", "Fix login")], t0 + 1000)
    text = [t for t, _ in out]
    assert text[0].startswith("Sat 19 Dec")
    order = ["you: fix the login bug", "started working", "needs you", "got its answer", "committed abc1234", "it said: Fixed", "finished"]
    pos = [next(i for i, t in enumerate(text) if o in t) for o in order]
    assert pos == sorted(pos)


def test_handoff_brief_carries_the_task_and_stays_short():
    import gvtools as g
    msgs = [{"role": "user", "items": [{"t": "text", "text": "Build the export page"}]},
            {"role": "assistant", "items": [{"t": "text", "text": "Done with the table, CSV next."}]},
            {"role": "user", "items": [{"t": "text", "text": "also add PDF " * 50}]}]
    b = g.handoff_brief({"tool": "claude", "cwd": "/p/app"}, msgs, {"files": 2, "add": 10, "del": 1, "top": "/p/app"})
    assert "Build the export page" in b and "CSV next" in b and "/p/app" in b and "Do not push" in b and "2 files not committed" in b
    assert len(g.handoff_brief({"tool": "x"}, [{"role": "user", "items": [{"t": "text", "text": "y" * 9000}]}])) <= 3900


def test_the_pet_reacts_to_failures_commits_and_quiet():
    import gvtools as g
    assert g.failure_lines(["ok", "FAILED tests/test_x.py::t", "3 failed, 10 passed"]) == ["FAILED tests/test_x.py::t", "3 failed, 10 passed"]
    assert g.failure_lines(["all 10 passed"]) == []
    raw = g.PETS["cat"]["idle"]
    assert ">" in g.react(raw, "hide", 0)[1] and "<" in g.react(raw, "hide", 0)[1]
    assert "♪" in g.react(g.PETS["cat"]["cheer"], "dance", 0.6)[0] or "♫" in g.react(g.PETS["cat"]["cheer"], "dance", 0.1)[0]
    assert "z" in g.react(raw, "sleep", 0)[0]


def test_a_long_transcript_is_trimmed_to_valid_json():
    import json, beacon
    r = {"tool": "codex", "messages": [{"role": "user", "time": i, "items": [{"t": "text", "text": "x" * 3000}]} for i in range(100)], "next": 5}
    out = beacon.fit_json(r)
    d = json.loads(out)
    assert len(out) <= 56000 and d["more"] and d["messages"][-1]["time"] == 99
    assert json.loads(beacon.fit_json({"messages": []}))["messages"] == []


def test_a_finished_session_is_ready_until_you_open_it():
    import importlib.machinery, importlib.util
    l = importlib.machinery.SourceFileLoader("gvm_ready", "gv")
    spec = importlib.util.spec_from_loader("gvm_ready", l)
    g = importlib.util.module_from_spec(spec)
    l.exec_module(g)
    now = 100000
    r = {"id": "a", "status": "idle", "since": 60}
    assert g.is_ready(r, {}, now)                                   # finished a minute ago, never opened
    assert not g.is_ready(r, {"a": now - 30}, now)                  # opened after it finished
    assert g.is_ready(r, {"a": now - 600}, now)                     # opened before it finished this time
    assert not g.is_ready(dict(r, status="working"), {}, now)
    assert not g.is_ready(dict(r, since=13 * 3600), {}, now)        # too long ago
    assert not g.is_ready(dict(r, view_only=True), {}, now)


def test_jump_keys_inside_a_session():
    import gvproxy
    for seq, act in (([b"\x02", b"w"], "next"), ([b"\x02", b"-"], "prev"), ([b"\x1d"], "back"), ([b"\x02", b"q"], "back")):
        k = gvproxy.Keys()
        done = False
        for chunk in seq:
            _, done = k.feed(chunk)
        assert done and k.action == act
    k = gvproxy.Keys()
    out, done = k.feed(b"\x02a")
    assert not done and out == b"\x02a"                             # anything else still goes to herdr


def test_reporter_log_is_trimmed_to_its_last_lines(tmp_path):
    import importlib.machinery, importlib.util
    l = importlib.machinery.SourceFileLoader("godctl_t", "godctl")
    spec = importlib.util.spec_from_loader("godctl_t", l)
    g = importlib.util.module_from_spec(spec)
    l.exec_module(g)
    p = tmp_path / "b.log"
    p.write_bytes(b"".join(b"line %06d\n" % i for i in range(5000)))
    assert not g.trim_log(str(p), most=10**6)                       # small: left alone
    assert g.trim_log(str(p), most=1000, keep=500)
    data = p.read_bytes()
    assert len(data) <= 500 and data.endswith(b"line 004999\n") and data.startswith(b"line ")


def test_two_gv_processes_do_not_undo_each_others_state(tmp_path):
    import gvtools, json
    p = str(tmp_path / "state.json")
    json.dump({"last_machine": "laptop", "pet": "frog"}, open(p, "w"))
    a = gvtools.load_state(p)                                        # the open gv list
    b = gvtools.load_state(p)                                        # `gv new` in another window
    b["last_machine"] = "studio"
    assert gvtools.save_state(b, p)
    a["pet"] = "fox"                                                 # the list changes something else, then saves
    assert gvtools.save_state(a, p)
    on_disk = json.load(open(p))
    assert on_disk == {"last_machine": "studio", "pet": "fox"} and a["last_machine"] == "studio"


def test_save_state_never_raises(tmp_path):
    import gvtools
    (tmp_path / "ro").mkdir()
    (tmp_path / "ro").chmod(0o500)
    try:
        assert gvtools.save_state({"a": 1}, str(tmp_path / "ro" / "state.json")) is False
    finally:
        (tmp_path / "ro").chmod(0o700)


def test_reporters_read_a_past_session_only_safely(monkeypatch):
    import os
    import beacon
    seen = {}
    monkeypatch.setattr(beacon.transcripts, "read", lambda tool, sid, cwd, since=None, before=None: (seen.update(t=tool, s=sid, c=cwd), {"messages": [{"role": "user", "text": "hi"}]})[1])
    ok, out = beacon.execute({"op": "read_past", "args": {"tool": "claude", "session": "0b6f8c9e-1111-2222-3333-444455556666", "cwd": os.path.expanduser("~/x")}})
    assert ok and "hi" in out and seen["t"] == "claude"
    assert beacon.execute({"op": "read_past", "args": {"tool": "claude", "session": "../etc", "cwd": ""}})[0] is False
    monkeypatch.setattr(beacon.opencode_scan, "conversation", lambda sid, before=None, limit=60: {"session": sid, "messages": [{"role": "user", "items": [{"t": "text", "text": "opencode hi"}]}]})
    ok, out = beacon.execute({"op": "read_past", "args": {"tool": "opencode", "session": "ses_abc", "cwd": ""}})
    assert ok and "opencode hi" in out
    assert beacon.execute({"op": "read_past", "args": {"tool": "opencode", "session": "../etc", "cwd": ""}})[0] is False
    monkeypatch.setattr(beacon.opencode_scan, "conversation", lambda sid, before=None, limit=60: {})
    assert beacon.execute({"op": "read_past", "args": {"tool": "opencode", "session": "ses_missing", "cwd": ""}})[0] is False
    assert beacon.execute({"op": "read_past", "args": {"tool": "codex", "session": "abc-1", "cwd": "/etc"}})[0] is False
    assert beacon.execute({"op": "read_past", "args": {"tool": "codex", "session": "abc-1", "cwd": ""}}, allow_control=False)[0] is False


def test_globe_handles_an_empty_screen_without_dividing_by_zero():
    assert gvglobe.frame(0, 0, 1.0, MS) == []
    assert len(gvglobe.frame(0, 5, 1.0, MS)) == 5
    assert len(gvglobe.frame(5, 0, 1.0, MS)) == 0


def test_the_opening_fits_every_screen_and_ends():
    sun = gvglobe.sun_position(1_798_800_000)
    for w, h in ((40, 14), (80, 24), (203, 61), (40, 90)):
        for n in range(43):
            for y, x, text, col in gvglobe.opening(w, h, n / 20, 1.0, sun) or ():
                assert 0 <= y < h and 0 <= x and x + len(text) <= w
        at = gvglobe.OPENS_S * gvglobe.SETTLED + 0.01
        assert gvglobe.opening(w, h, at, 1.0, sun) and gvglobe.opening(w, h, gvglobe.OPENS_S * gvglobe.GONE, 1.0, sun) is None
        said = "".join(t for _, _, t, col in gvglobe.opening(w, h, at, 1.0, sun) if col == "name")
        assert said.replace(" ", "") == "GODVIEW"
    assert gvglobe.opening(39, 24, 0.5) is None and gvglobe.opening(80, 13, 0.5) is None and gvglobe.opening(80, 24, -1) is None


def test_the_opening_lands_on_the_real_planet_and_uncovers_the_screen():
    sun = gvglobe.sun_position(1_798_800_000)
    held = lambda age: sum(len(t) for _, _, t, _ in gvglobe.opening(90, 30, age, 1.0, sun))      # noqa: E731
    assert held(0.5) == held(gvglobe.OPENS_S) == 90 * 30 > held(1.85) > held(2.0)
    assert all(0 <= wait + flight < gvglobe.SETTLED for *_, wait, flight in gvglobe._flies(90, 30, 1.0, sun, "solid")[0])
    assert gvglobe.opening_name(0.1) != "GOD VIEW" == gvglobe.opening_name(0.52)


def test_a_key_ends_the_opening_and_still_counts(monkeypatch, tmp_path):
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("gv_open", str(Path(gvglobe.__file__).with_name("gv")))
    gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_open", loader))
    loader.exec_module(gv)
    sys.modules["gv_open"] = gv
    monkeypatch.setattr(gv.gvtools, "save_state", lambda s: None)
    monkeypatch.delenv("GV_NO_OPENING", raising=False)

    class Scr:
        def timeout(self, n):
            waits.append(n)

        def get_wch(self):
            return "x"

    def start(state):
        app = object.__new__(gv.App)
        app.scr, app.state, app.opening, app._under, app.welcome, app.seen_saved = Scr(), state, None, None, None, time.time()
        app.draw = lambda: seen.append(app.opening is not None)
        app.handle = lambda k: keys.append(k) or "quit"
        app.restore_autosnap = lambda: None
        app.loop()
        return app
    waits, seen, keys = [], [], []
    assert start({}).opening is None and seen == [True] and keys == ["x"] and waits[0] == waits[-1] == 1000 // gv.FPS and 1 <= waits[1] <= 1000 / 60
    start({"opening": False})
    monkeypatch.setenv("GV_NO_OPENING", "1")
    start({})
    assert seen == [True, False, False]


def test_the_list_is_drawn_once_under_the_opening_and_a_hitch_does_not_jump(monkeypatch):
    gv = sys.modules["gv_open"]
    now, full, shown = [100.0], [], []

    class Win:
        def __init__(self, *a):
            self._scr = self

        def getmaxyx(self):
            return 30, 90

        def refresh(self):
            shown.append(app.opening)

        def __getattr__(self, name):
            return lambda *a, **k: None
    monkeypatch.setattr(gv.curses, "newwin", Win)
    monkeypatch.setattr(gv.time, "time", lambda: now[0])
    app = object.__new__(gv.App)
    app.scr, app.state, app.C, app.G, app.aspect, app.opening = Win(), {}, {"warn": 0}, {}, 1.0, 0.0
    app._under = app._opens_at = app._shown_t = None
    app.alert, app.focus_mode, app._size, app._healed = False, True, (90, 30), 1e9
    app.draw_focus = lambda t: (full.append(app.opening), app.show())
    for n in range(400):
        now[0] += 3.0 if n == 20 else 1 / 60
        app.draw()
        if app.opening is None:
            break
    steps = [b - a for a, b in zip(shown, shown[1:]) if b is not None]
    assert max(steps) <= 0.04 + 1e-9 and len(full) == 1 and full[0] >= gvglobe.OPENS_S * gv.UNDER and app._under is None

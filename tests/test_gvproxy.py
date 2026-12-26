import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gvproxy  # noqa: E402

CTRL_B_PRESS, CTRL_B_RELEASE = b"\x1b[98;5u", b"\x1b[98;5:3u"
LCTRL_RELEASE = b"\x1b[57442;1:3u"
Q_PRESS, Q_RELEASE = b"\x1b[113u", b"\x1b[113;1:3u"


def feed_all(chunks):
    k, out = gvproxy.Keys(), b""
    for c in chunks:
        o, d = k.feed(c)
        out += o
        if d:
            return out, True
    return out, False


def test_plain_ctrl_b_q_detaches_and_nothing_reaches_the_session():
    assert feed_all([b"\x02", b"q"]) == (b"", True)
    assert feed_all([b"\x02q"]) == (b"", True)


def test_codex_keyboard_mode_with_release_reports_still_detaches():
    # exactly what broke herdr: the Ctrl key's own release lands between ctrl+b and q
    assert feed_all([CTRL_B_PRESS, CTRL_B_RELEASE, LCTRL_RELEASE, Q_PRESS, Q_RELEASE]) == (b"", True)
    assert feed_all([CTRL_B_PRESS + CTRL_B_RELEASE + LCTRL_RELEASE + b"q"]) == (b"", True)


def test_sequences_split_across_reads_still_work():
    data = CTRL_B_PRESS + CTRL_B_RELEASE + LCTRL_RELEASE + Q_PRESS
    assert feed_all([data[i:i + 1] for i in range(len(data))]) == (b"", True)


def test_other_keys_after_ctrl_b_go_through_to_herdr_and_typing_is_untouched():
    out, d = feed_all([b"\x02", b"y"])
    assert (out, d) == (b"\x02y", False)
    out, d = feed_all([b"hello \x1b[A", b"\r"])
    assert (out, d) == (b"hello \x1b[A\r", False)
    out, d = feed_all([CTRL_B_PRESS, LCTRL_RELEASE, b"\x1b[101u"])
    assert (out, d) == (CTRL_B_PRESS + b"\x1b[101u", False)


def test_ctrl_q_or_shift_q_is_not_a_detach_and_a_lone_esc_is_esc():
    assert feed_all([b"\x02", b"\x11"])[1] is False
    k = gvproxy.Keys()
    assert k.feed(b"\x1b") == (b"", False) and k.flush() == b"\x1b"


def test_ctrl_bracket_alone_comes_back_in_every_encoding_and_ctrl_b_d_or_x_too():
    assert feed_all([b"hi", b"\x1d"]) == (b"hi", True)
    assert feed_all([b"\x1b[93;5u"]) == (b"", True)
    assert feed_all([b"\x02", b"d"]) == (b"", True)
    assert feed_all([CTRL_B_PRESS, LCTRL_RELEASE, b"x"]) == (b"", True)
    assert feed_all([b"]"]) == (b"]", False)                      # a plain ] is just typing


def test_badge_says_how_many_wait_only_when_fresh(tmp_path):
    import json
    p = tmp_path / "status.json"
    assert gvproxy.badge_text(str(p)) == gvproxy.BADGE                                     # no gv running: just the way back
    p.write_text(json.dumps({"t": 1000, "need": 2}))
    assert gvproxy.badge_text(str(p), now=1010).endswith("· 2 waiting")
    assert gvproxy.badge_text(str(p), now=1100) == gvproxy.BADGE                           # stale: gv isn't keeping it up to date
    p.write_text(json.dumps({"t": 1000, "need": 0}))
    assert gvproxy.badge_text(str(p), now=1010) == gvproxy.BADGE


def test_run_carries_a_real_command_through_and_returns_its_exit_code():
    import os, pty, subprocess, sys
    code = ("import sys; sys.path.insert(0, %r); import gvproxy; "
            "sys.exit(gvproxy.run(['/bin/sh', '-c', 'echo proxied; exit 3']))") % os.path.dirname(gvproxy.__file__)
    pid, fd = pty.fork()                                   # run() needs a real terminal on stdin
    if pid == 0:
        os.execvp(sys.executable, [sys.executable, "-c", code])
    out = b""
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    _, st = os.waitpid(pid, 0)
    assert b"proxied" in out and os.WEXITSTATUS(st) == 3


def test_bar_says_the_way_back_and_what_waits(tmp_path):
    import json
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"t": 1000, "need": 2, "waiting": ["Ledger (studio)", "Greeting (studio)"], "working": 1}))
    text = "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=1005))
    assert "⌃] back to gv" in text and "2 waiting: Ledger (studio), Greeting (studio)" in text and "⌃\\ jumps to it" in text and "again brings you back" in text
    assert all(len("".join(t for t, _ in gvproxy.bar_text(c, str(p), now=1005))) < c for c in (20, 40, 80))   # always fits
    p.write_text(json.dumps({"t": 1000, "need": 0, "waiting": [], "working": 3}))
    assert "nothing waiting on you · 3 working" in "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=1005))
    assert "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=2000)) == " ⌃] back to gv"   # stale: just the way back
    b = gvproxy.bar_bytes(40, 120, str(p), now=1005)
    assert b.startswith(b"\x1b7\x1b[40;1H") and b.endswith(b"\x1b8")                          # last row, cursor put back


def test_session_gets_one_row_less_with_the_bar():
    import os, pty, struct, fcntl, termios
    m, s = pty.openpty()
    fcntl.ioctl(m, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
    m2, s2 = pty.openpty()
    gvproxy._copy_size(s, m2, reserve=1)
    assert struct.unpack("HHHH", fcntl.ioctl(s2, termios.TIOCGWINSZ, b"\0" * 8))[:2] == (39, 100)
    gvproxy._copy_size(s, m2, reserve=0)
    assert struct.unpack("HHHH", fcntl.ioctl(s2, termios.TIOCGWINSZ, b"\0" * 8))[:2] == (40, 100)
    for f in (m, s, m2, s2):
        os.close(f)


def test_a_popped_out_window_hops_to_the_next_session_and_back(monkeypatch):
    import gvproxy
    opened, script = [], iter(["next", "prev", "back"])

    def fake_run(argv):
        opened.append(argv[0])
        gvproxy.LAST_ACTION["v"] = next(script)
        return 0
    monkeypatch.setattr(gvproxy, "run", fake_run)
    monkeypatch.setattr(gvproxy.os, "write", lambda fd, b: len(b))
    assert gvproxy.standalone(["ledger"], ask=lambda cur: {"argv": ["forumagent"], "name": "ForumAgent"}) == 0
    assert opened == ["ledger", "forumagent", "ledger"]          # ⌃b w went to ForumAgent, ⌃b - came back, ⌃] closed


def test_nothing_waiting_keeps_the_window_on_its_session(monkeypatch):
    import gvproxy
    opened, script = [], iter(["next", "back"])
    monkeypatch.setattr(gvproxy, "run", lambda argv: (opened.append(argv[0]), gvproxy.LAST_ACTION.update(v=next(script)), 0)[2])
    monkeypatch.setattr(gvproxy.os, "write", lambda fd, b: len(b))
    monkeypatch.setattr(gvproxy.time, "sleep", lambda s: None)
    gvproxy.standalone(["ledger"], ask=lambda cur: {})
    assert opened == ["ledger", "ledger"]


def test_one_key_jumps_and_held_control_counts():
    import gvproxy
    for seq, act in (([b"\x1c"], "next"), ([b"\x1b[92;5u"], "next"), ([b"\x02", b"\x17"], "next"),
                     ([b"\x1b[98;5u", b"\x1b[119;5u"], "next"), ([b"\x02", b"\x1f"], "prev")):
        k = gvproxy.Keys()
        done = False
        for chunk in seq:
            _, done = k.feed(chunk)
        assert done and k.action == act, seq
    k = gvproxy.Keys()
    out, done = k.feed(b"\x02\x02")
    assert not done and out == b"\x02\x02"                       # ⌃b ⌃b still reaches the agent


def test_when_all_is_handled_the_window_goes_home(monkeypatch):
    import gvproxy
    opened, script, answers = [], iter(["next", "next", "back"]), iter([{"argv": ["ledger"]}, {}])
    monkeypatch.setattr(gvproxy, "run", lambda argv: (opened.append(argv[0]), gvproxy.LAST_ACTION.update(v=next(script)), 0)[2])
    monkeypatch.setattr(gvproxy.os, "write", lambda fd, b: len(b))
    gvproxy.standalone(["mychat"], ask=lambda cur: next(answers))
    assert opened == ["mychat", "ledger", "mychat"]


def test_bar_and_badge_strip_terminal_escapes_from_hub_titles(tmp_path):
    import json
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"t": 1000, "need": 1, "waiting": ["evil\x1b]0;pwn\x07 (studio)"], "working": 0}))
    text = "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=1005))
    assert "\x1b" not in text and "\x07" not in text and "evil]0;pwn (studio)" in text
    p.write_text(json.dumps({"t": 1000, "need": "lots", "waiting": "not-a-list", "working": None}))
    assert "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=1005)) == " ⌃] back to gv  ·  nothing waiting on you"
    assert b"\x1b[?1049l" in gvproxy.RESET and b"\x1b[?1l" in gvproxy.RESET


def test_bar_shows_sessions_ready_for_your_next_prompt(tmp_path):
    import json
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"t": 1000, "need": 0, "waiting": [], "working": 2, "ready": ["ForumAgent (laptop)", "api (studio)"]}))
    parts = gvproxy.bar_text(160, str(p), now=1005)
    text = "".join(t for t, _ in parts)
    assert "✓ 2 ready: ForumAgent (laptop), api (studio)" in text and "⌃\\ jumps to it" in text and "nothing waiting" not in text
    assert ("✓ 2 ready: ForumAgent (laptop), api (studio)", "ready") in parts            # drawn in the 'done' green
    assert b"\x1b[38;5;114m" in gvproxy.bar_bytes(40, 160, str(p), now=1005)
    p.write_text(json.dumps({"t": 1000, "need": 1, "waiting": ["Ledger (studio)"], "working": 0, "ready": ["evil\x1b]0;x\x07 (laptop)"]}))
    text = "".join(t for t, _ in gvproxy.bar_text(200, str(p), now=1005))
    assert "1 waiting: Ledger (studio)" in text and "✓ 1 ready: evil]0;x (laptop)" in text and "\x1b" not in text
    assert text.count("⌃\\") == 1
    assert "1\u00a0ready" in gvproxy.badge_text(str(p), now=1005)
    p.write_text(json.dumps({"t": 1000, "need": 0, "working": 1}))                      # an older gv without the field
    assert "nothing waiting on you · 1 working" in "".join(t for t, _ in gvproxy.bar_text(120, str(p), now=1005))


def test_ctrl_b_then_esc_cancels_the_prefix_and_sends_nothing():
    k = gvproxy.Keys()
    assert k.feed(b"\x02") == (b"", False)
    out, det = k.feed(b"\x1b")
    assert (out, det) == (b"", False) and k.pending == b"\x1b"
    assert k.flush() == b"" and not k.armed                  # Esc after ⌃b: prefix cancelled, the agent gets nothing
    assert k.feed(b"q") == (b"q", False)                     # so q is typed, not "leave the session"
    k2 = gvproxy.Keys()
    k2.feed(b"\x1b")
    assert k2.flush() == b"\x1b"                             # a plain Esc still reaches the agent


def test_mouse_and_focus_reports_do_not_break_ctrl_b():
    k = gvproxy.Keys()
    k.feed(b"\x02")
    out, det = k.feed(b"\x1b[<35;10;5M\x1b[I")
    assert out == b"\x1b[<35;10;5M\x1b[I" and not det and k.armed
    out, det = k.feed(b"q")
    assert det and k.action == "back"


def test_a_paste_goes_to_the_session_whole_even_with_control_keys_in_it():
    k = gvproxy.Keys()
    data = b"\x1b[200~line one\x1d\x02q more\x1b[201~"
    out, det = k.feed(data)
    assert out == data and not det and not k.pasting
    out, det = k.feed(b"\x1d")                               # after the paste, ⌃] leaves again
    assert det


def test_reset_restores_scroll_region_wrap_colours_and_cursor():
    for seq in (b"\x1b[r", b"\x1b[?7h", b"\x1b[0m", b"\x1b[0 q"):
        assert seq in gvproxy.RESET

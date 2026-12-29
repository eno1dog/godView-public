"""The hub, not the brain's instructions, decides which sessions a manager brain (ctl-...) may touch.
Found 2026-12-16: a local-model manager pressed Esc on long-running and prompt-waiting sessions it was never handed."""
import server

CTL = "ctl-ollama-studio-nemotro-my-studio-8bb6"
HAND = {"mac-studio/wY:p1": {"note": "keep the build going", "t": 1}}


def st(m):
    return lambda p: m.get(p)


def test_a_manager_may_not_touch_a_session_it_was_not_handed():
    for op, args in (("send_keys", {"pane": "mac-studio/wE:p1", "keys": ["esc"]}),
                     ("send_prompt", {"pane": "mac-studio/wE:p1", "text": "status?"}),
                     ("permission", {"pane": "mac-studio/wE:p1", "choice": "reject", "sig": "x"}),
                     ("broadcast", {"panes": ["mac-studio/wY:p1", "w1:p1"], "text": "hi"})):
        ok, why = server.manager_guard(CTL, op, args, HAND, st({}))
        assert not ok and "not handed" in why and "report" in why, op


def test_a_manager_may_act_on_a_handed_session_but_never_on_its_open_question():
    assert server.manager_guard(CTL, "send_keys", {"pane": "mac-studio/wY:p1", "keys": ["esc"]}, HAND, st({"mac-studio/wY:p1": "working"}))[0]
    assert server.manager_guard(CTL, "send_prompt", {"pane": "mac-studio/wY:p1", "text": "next step"}, HAND, st({"mac-studio/wY:p1": "idle"}))[0]
    for op, args in (("send_keys", {"pane": "mac-studio/wY:p1", "keys": ["esc"]}), ("send_text", {"pane": "mac-studio/wY:p1", "text": "y"})):
        ok, why = server.manager_guard(CTL, op, args, HAND, st({"mac-studio/wY:p1": "blocked"}))
        assert not ok and "waiting on a question" in why
    # answering the prompt itself still goes through the approve capability in the lease, unchanged
    assert server.manager_guard(CTL, "permission", {"pane": "mac-studio/wY:p1", "choice": "once"}, HAND, st({"mac-studio/wY:p1": "blocked"}))[0]


def test_a_manager_never_moves_windows_and_people_are_not_limited():
    assert not server.manager_guard(CTL, "focus_terminal", {"pane": "mac-studio/wY:p1"}, HAND, st({}))[0]
    assert not server.manager_guard(CTL, "focus_pane", {"pane": "mac-studio/wY:p1"}, HAND, st({}))[0]
    assert server.manager_guard(CTL, "loop_control", {"id": "l1", "action": "pause"}, HAND, st({}))[0]
    for who in ("hermes-text", None, "page"):
        assert server.manager_guard(who, "send_keys", {"pane": "mac-studio/wE:p1", "keys": ["esc"]}, {}, st({"mac-studio/wE:p1": "blocked"}))[0]


def test_the_brain_is_told_the_same_rules():
    import controller
    assert "ONLY on sessions that have \"handed_off\"" in controller.SYSTEM
    assert "working_long" in controller.SYSTEM and "never a reason to interrupt" in controller.SYSTEM


def test_a_waiting_agent_is_texted_once_and_only_if_it_is_still_waiting(monkeypatch):
    sent = []
    monkeypatch.setattr(server, "BLOCKED_SINCE", {})
    monkeypatch.setattr(server.ALERTS, "notify", lambda ev, key, **k: sent.append((ev, key, k.get("name"))))
    ev = lambda f, t: [{"pane": "wE:p1", "from": f, "to": t, "title": "Ledger review", "workspace": "mac-studio"}]
    server.alert_events(ev("working", "blocked"), "mac-studio", now=1000)
    server.blocked_tick(now=1100, status=st({"mac-studio/wE:p1": "blocked"}))
    assert sent == []                                                  # under 3 minutes: no text yet (God View already showed it)
    server.blocked_tick(now=1190, status=st({"mac-studio/wE:p1": "blocked"}))
    server.blocked_tick(now=1300, status=st({"mac-studio/wE:p1": "blocked"}))
    assert sent == [("blocked", "mac-studio/wE:p1", "Ledger review")]  # exactly one
    # answered within 3 minutes: never texted
    server.alert_events([{"pane": "w2:p1", "from": "working", "to": "blocked", "title": "x"}], "", now=2000)
    server.alert_events([{"pane": "w2:p1", "from": "blocked", "to": "working", "title": "x"}], "", now=2060)
    server.blocked_tick(now=2400, status=st({}))
    # gone or quiet without an event: dropped, not texted
    server.alert_events([{"pane": "w3:p1", "from": "idle", "to": "blocked", "title": "y"}], "", now=3000)
    server.blocked_tick(now=3200, status=st({"w3:p1": "idle"}))
    assert len(sent) == 1 and "w3:p1" not in server.BLOCKED_SINCE


def test_a_wait_god_view_cannot_read_is_said_once(monkeypatch):
    sent = []
    monkeypatch.setattr(server, "BLOCKED_SINCE", {})
    monkeypatch.setattr(server.PUSH, "notify_blocked", lambda key, **k: sent.append((key, bool(k.get("unread")))))
    go = lambda f, t, now: server.alert_events([{"pane": "wE:p1", "from": f, "to": t, "title": "Ledger"}], "studio", now=now)
    s, key = st({"studio/wE:p1": "blocked"}), "studio/wE:p1"
    go("working", "blocked", 1000)
    server.unread_tick(1030, s, lambda k: True)
    server.unread_tick(1060, s, lambda k: False)                       # readable after all: count again
    server.unread_tick(1090, s, lambda k: True)
    assert sent == [(key, False)]
    server.unread_tick(1120, s, lambda k: True)
    server.unread_tick(1150, s, lambda k: True)
    assert sent == [(key, False), (key, True)]                         # once per wait


def test_what_counts_as_unreadable(monkeypatch):
    import time
    pane = {"pane_id": "w1:p1", "agent": "claude", "agent_status": "blocked"}
    rec = {"t": time.time(), "data": {"control": True, "panes": [pane]}}
    monkeypatch.setitem(server.MACHINES, "studio", rec)
    assert server.unreadable("studio/w1:p1") and not server.unreadable("studio/w9:p9") and not server.unreadable("gone/w1:p1")
    pane["prompt"] = {"sig": "x"}
    assert not server.unreadable("studio/w1:p1")
    pane.pop("prompt")
    pane["agent"] = "pi"                                               # its questions are never read
    assert not server.unreadable("studio/w1:p1")
    pane["agent"], rec["t"] = "claude", time.time() - 9999             # an old report says nothing
    assert not server.unreadable("studio/w1:p1")


def test_the_unreadable_alert_replaces_the_first_one():
    import webpush
    a, b = webpush.blocked_payload("w1:p1", name="Ledger"), webpush.blocked_payload("w1:p1", name="Ledger", unread=True)
    assert a["tag"] == b["tag"] and a["pane"] == b["pane"] and "can't read why" in b["body"] and "can't" not in a["body"]

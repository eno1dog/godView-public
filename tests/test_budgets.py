"""A time limit for one agent: counts only its work, only for its chat, and stops it once."""
import inspect
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import budgets  # noqa: E402
import server  # noqa: E402
import webpush  # noqa: E402

W = ("working", "/w/app", "s1")


def go(b, row, start, minutes, step=30):
    due = []
    for i in range(1, int(minutes * 60 / step) + 1):
        due += b.tick({"p": row}, start + i * step)
    return due


def test_only_work_in_its_own_chat_counts():
    b = budgets.Budgets()
    b.set("p", 10, "s1", now=1000)
    assert go(b, ("blocked", "", "s1"), 1000, 30) == [] and go(b, ("idle", "", "s1"), 3000, 30) == [] and go(b, ("unknown", "", ""), 5000, 30) == []
    assert b.view("p", "s1") == {"minutes": 10, "used": 0, "over": False} and b.view("p", "s2") is None
    assert go(b, W, 7000, 9) == [] and b.tick({"p": W}, 99999) == []                 # the hub was off for hours: that isn't work
    assert go(b, W, 99999, 2)[:1] == ["p"]
    b.stopped("p", 100200)
    assert go(b, ("idle", "", "s1"), 100200, 20) == [] and b.view("p", "s1")["over"]
    assert b.tick({"p": W}, 102000) == [] and not b.d                                  # told to go on: the limit is over
    b.set("p", 10, "s1", now=1000)
    assert b.tick({"p": ("working", "", "s2")}, 1030) == [] and not b.d                # another chat there now
    for bad in (3, 5000, True, "60", 7.5):
        with pytest.raises(ValueError):
            b.set("p", bad, "s1")
    with pytest.raises(ValueError):
        b.set("p", 60, "")


def test_it_is_stopped_told_once_and_never_on_a_question(monkeypatch, tmp_path):
    b, sent, told = budgets.Budgets(), [], []
    monkeypatch.setattr(server, "BUDGETS", b)
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")                 # the real log, so a wrong call can't hide
    takes = inspect.signature(server.PUSH.notify_event)
    monkeypatch.setattr(server, "local_pane", lambda p: {"agent": "claude"})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    monkeypatch.setattr(server.PUSH, "notify_event", lambda *a, **k: takes.bind(*a, **k) and told.append((a, k["detail"])))
    status = ["blocked"]
    monkeypatch.setattr(server, "_pane_status", lambda k: status[0])
    b.set("w1:p1", 5, "s1", now=0.1)
    for t in range(30, 330, 30):
        server.budget_tick(t, {"w1:p1": W})
    assert not sent and not told                                                        # it asked something in that very moment
    status[0] = "working"
    server.budget_tick(360, {"w1:p1": W})
    server.budget_tick(390, {"w1:p1": W})
    assert sent == [("pane", "send-keys", "w1:p1", "esc")] and told == [(("stuck", "w1:p1"), "Stopped at your limit of 5 minutes")]
    assert '"limit_reached"' in (tmp_path / "actions.log").read_text()
    p = webpush.event_payload("stuck", "w1:p1", name="shop", detail="Stopped at your limit of 5 minutes")
    assert (p["title"], p["body"]) == ("Stopped at its limit", "shop") and webpush.event_payload("stuck", "w1:p1", name="shop")["title"] == "May be stuck"


def test_setting_it_over_the_web(monkeypatch):
    monkeypatch.setattr(server, "BUDGETS", budgets.Budgets())
    rows = {"w1:p1": W, "w1:p2": ("unknown", "", "")}
    assert server.set_budget({"pane": "w1:p1", "minutes": 60}, rows) == {"minutes": 60, "used": 0, "over": False}
    assert server.set_budget({"pane": "w1:p1", "minutes": 0}, rows) is None
    for bad in ({"pane": "w1:p2", "minutes": 60}, {"pane": "w9:p9", "minutes": 60}, {"pane": 3}, {"pane": "w1:p1"}):
        with pytest.raises(ValueError):
            server.set_budget(bad, rows)


def test_it_survives_a_restart(tmp_path):
    f = tmp_path / "b.json"
    budgets.Budgets(f, lambda d: f.write_text(__import__("json").dumps(d))).set("p", 60, "s1")
    assert budgets.Budgets(f).view("p", "s1")["minutes"] == 60
    f.write_text("[1]")
    assert budgets.Budgets(f).d == {}

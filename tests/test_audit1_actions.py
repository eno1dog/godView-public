"""Audit 1: undo failures are never reported as success, and a budget stop re-checks the pane before each Esc."""
import pytest

import server
import undo
from test_undo import Claude, OpenCode, go


class StuckClaude(Claude):
    """Escape does not clear the restored input line: undo must report that it is still there."""
    def keys(self, *ks):
        if self.page or ks != ("esc", "esc"):
            super().keys(*ks)
        else:
            self.log.extend(ks)


class StuckOpenCode(OpenCode):
    """Undo restores the old message, but ctrl+u and backspace never clear it."""
    def keys(self, *ks):
        if ks == ("ctrl+u",) or ks == ("backspace",):
            return
        super().keys(*ks)


def test_undo_reports_a_message_still_in_the_input_line():
    t = Claude([("Add eggs", "list.txt")])
    sign = go(t)[1]["sign"]
    stuck = StuckClaude([("Add eggs", "list.txt")])
    ok, why = go(stuck, sign)
    assert not ok and "still in its input line" in why and stuck.typed == "Add eggs"
    oc = StuckOpenCode()
    sign = go(oc, tool="opencode")[1]["sign"]
    oc = StuckOpenCode()
    ok, why = go(oc, sign, tool="opencode")
    assert not ok and "still in its input line" in why and oc.undone == 1 and oc.typed


def test_undo_refuses_an_unseen_input_line_and_a_missing_pane():
    u = undo.Undo("opencode", lambda: "no input line here", lambda *k: None, lambda *a: None, sleep=lambda s: None)
    with pytest.raises(undo.Trouble, match="can't be seen"):
        u.empty()
    t = Claude([("Add eggs", "list.txt")])
    ok, why = go(t, status=None)
    assert not ok and "isn't there" in why and "busy" not in why


def test_budget_stop_rechecks_working_before_every_escape(monkeypatch):
    sent, statuses = [], iter(["working", "blocked"])
    monkeypatch.setattr(server, "_pane_status", lambda key: next(statuses))
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    assert server.budget_stop("w1:p1", "opencode") is False
    assert sent == [("pane", "send-keys", "w1:p1", "esc")]
    sent.clear()
    monkeypatch.setattr(server, "_pane_status", lambda key: "blocked")
    assert server.budget_stop("w1:p1", "opencode") is False and sent == []


def test_undo_never_says_nothing_was_done_after_it_went_back():
    class Redrawn(OpenCode):
        """Its input line can't be read for a few looks after going back."""
        blind = 0

        def screen(self):
            if self.undone and self.blind:
                self.blind -= 1
                return "redrawing"
            return super().screen()

    short = Redrawn()
    short.blind = 3
    assert go(short, "opencode", tool="opencode")[0] and short.undone == 1
    gone = Redrawn()
    gone.blind = 10_000
    ok, why = go(gone, "opencode", tool="opencode")
    assert not ok and "nothing was done" not in why and gone.undone == 1

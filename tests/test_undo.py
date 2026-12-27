"""Taking back an agent's last turn with its own menu."""
import json
import sqlite3
import time

import pytest

import appsync
import beacon
import opencode_scan
import server
import undo
from test_app_auth import hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

LINE = "─" * 40


class Claude:
    """A terminal with Claude in it, as far as /rewind needs."""

    def __init__(self, turns, typed="", hint=""):
        self.turns, self.typed, self.hint, self.page, self.at, self.log, self.stuck = list(turns), typed, hint, "", 0, [], False

    def options(self):
        return (["Restore code and conversation"] if self.turns[-1][1] else []) + ["Restore conversation"] + (["Restore code"] if self.turns[-1][1] else []) + ["Never mind"]

    def screen(self):
        if self.page == "list":
            rows = [f"  {'❯' if self.at == i else ' '} {t[0]}" for i, t in enumerate(self.turns)]
            return "\n".join(["  Rewind", "  Restore the code and/or conversation to the point before…", *rows, f"  {'❯' if self.at == len(rows) else ' '} (current)", "  ↑/↓ to navigate · enter to continue · esc to cancel"])
        if self.page == "detail":
            what, files = self.turns[-1]
            return "\n".join(["  Rewind", "  Restore to the point before you sent this message:", f"  │ {what}", "  │ (9s ago)", "  The conversation goes back.", f"  The code will be {'restored in ' + files if files else 'unchanged'}.",
                              *[f"  {'❯' if i == self.at else ' '} {i + 1}. {o}" for i, o in enumerate(self.options())], *(["  ⚠ Restored files go back whole,", "  losing later changes."] if files else []), "  enter to confirm · esc to go back"])
        return "\n".join(["⏺ done.", LINE, "❯ " + (self.typed or self.hint), LINE, "  Opus | shop"])

    def text(self, s):
        self.typed += s

    def keys(self, *ks):
        for k in ks:
            self.log.append(k)
            if self.page:
                if k == "esc":
                    self.page, self.at = ("list", len(self.turns)) if self.page == "detail" else ("", 0)
                elif k in ("up", "down") and not self.stuck:
                    self.at += 1 if k == "down" else -1
                elif k == "enter" and self.page == "list":
                    self.page, self.at = "detail", 0
                elif k == "enter":
                    o, (what, _) = self.options()[self.at], self.turns.pop()
                    self.page, self.did, self.typed = "", o, what
            elif k == "enter" and self.typed == "/rewind":
                self.page, self.at, self.typed = "list", len(self.turns), ""
            elif k == "enter":
                self.sent = self.typed
            elif k == "backspace":
                self.typed = self.typed[:-1]
            elif k == "esc" and self.log[-2:] == ["esc", "esc"]:
                self.typed = ""


def go(t, sign="", tool="claude", status="idle", **kw):
    return undo.run(tool, status, {"sign": sign, **kw}, t.screen, t.keys, t.text, sleep=lambda s: None)


def test_looking_changes_nothing_and_says_what_would():
    t = Claude([("Add milk", ""), ("Add eggs", "list.txt")], hint="add bread too")
    ok, r = go(t)
    assert ok and (r["message"], r["effect"], r["warning"], r["code"]) == ("Add eggs", "The conversation goes back. The code will be restored in list.txt.", "Restored files go back whole, losing later changes.", True)
    assert not t.page and t.typed == "" and len(t.turns) == 2


@pytest.mark.parametrize("files,code,did", [("list.txt", True, "Restore code and conversation"), ("list.txt", False, "Restore conversation"), ("", True, "Restore conversation")])
def test_it_picks_what_was_agreed_and_empties_the_line(files, code, did):
    t = Claude([("Add milk", ""), ("Add eggs", files)])
    assert go(t, go(t)[1]["sign"], code=code) == (True, {"ok": True}) and t.did == did and t.typed == "" and not t.page


def test_it_refuses_when_something_is_off():
    t = Claude([("Add eggs", "list.txt")], typed="half a thought")
    ok, why = go(t)
    assert not ok and "typed" in why and t.typed == "half a thought" and not hasattr(t, "sent")
    t = Claude([("Add eggs", "list.txt")])
    sign = go(t)[1]["sign"]
    t.turns.append(("Add bread", "list.txt"))
    assert "changed since" in go(t, sign)[1] and len(t.turns) == 2 and not t.page
    t = Claude([("Add eggs", "list.txt")])
    t.stuck = True
    assert go(t, sign, code=False)[0] is False and len(t.turns) == 1 and not t.page
    assert "nothing to undo" in go(Claude([]))[1]
    assert "busy" in go(t, status="working")[1] and "busy" in go(t, status="blocked")[1] and "files" in go(t, tool="codex")[1] and not go(t, tool="")[0]


class OpenCode:
    def __init__(self, typed=""):
        self.typed, self.undone = typed, 0

    def screen(self):
        menu = ["  ┃ /undo   Undo previous message", "  ┃ /usage  View usage"] if self.typed.startswith("/") else []
        rows = self.typed.split("\n") if self.typed else ["Ask anything… \"Fix a TODO\""]
        return "\n".join(["  ┃  1 + eggs    █", "     done", "", *menu, "  ┃", *["  ┃  " + r for r in rows], "  ┃", "  ┃  Build · Opus · high", "  ╹▀▀▀▀", "  /work/shop:main"])

    def text(self, s):
        self.typed += s

    def keys(self, *ks):
        for k in ks:
            if k == "enter" and self.typed == "/undo":
                self.undone, self.typed = self.undone + 1, "Add eggs\nand bread"
            elif k == "ctrl+u":
                self.typed = self.typed[:self.typed.rfind("\n") + 1]
            elif k == "backspace":
                self.typed = self.typed[:-1]


def test_opencode():
    t = OpenCode()
    ok, r = go(t, tool="opencode")
    assert ok and t.undone == 0 and go(t, r["sign"], tool="opencode")[0] and t.undone == 1 and t.typed == ""
    t = OpenCode("half a thought")
    assert not go(t, tool="opencode")[0] and not go(t, "opencode", tool="opencode")[0] and t.undone == 0 and t.typed == "half a thought"


def test_opencode_says_what_was_taken_back(tmp_path):
    db = tmp_path / "o.db"
    con = sqlite3.connect(db)
    con.execute("create table session_v2 (id text, revert text, time_updated int)")
    con.execute("create table session_message (id text, session_id text, type text, time_created int, data text)")
    con.executemany("insert into session_message values (?,'s','user',?,?)", [(f"m{i}", i, json.dumps({"text": f"t{i}"})) for i in (1, 2, 3)])
    con.execute("insert into session_v2 values ('s',?,1)", (json.dumps({"messageID": "m2"}),))
    con.commit()
    assert [m.get("undone", False) for m in opencode_scan.conversation("s", db=str(db))["messages"]] == [False, True, True]
    con.execute("update session_v2 set revert=null")
    con.commit()
    assert not any(m.get("undone") for m in opencode_scan.conversation("s", db=str(db))["messages"])


def test_a_reporter_types_through_herdr():
    t = Claude([("Add eggs", "list.txt")])
    run = lambda *a: (t.text(a[3]) if a[1] == "send-text" else t.keys(*a[3:])) or (True, "ok")
    ok, r = beacon.execute({"op": "undo_turn", "args": {"pane": "w1:p1"}}, runner=run, herdr=lambda *a, **k: t.screen(), status_of=lambda p: "idle", agent_of=lambda p: "claude")
    assert ok and json.loads(r)["message"] == "Add eggs"
    assert beacon.execute({"op": "undo_turn", "args": {"pane": "w1:p1"}}, allow_control=False)[0] is False


def test_the_hub_remembers_what_was_taken_back(tmp_path):
    s = appsync.Shared(tmp_path / "s.json")
    s.take_back("a", 5, 9)
    s.take_back("a", 20, 30)
    s = appsync.Shared(tmp_path / "s.json")
    assert s.undone("a") == [[5, 9], [20, 30]] and s.undone("b") == []


def test_the_hub_shows_it_and_does_it(hub, monkeypatch):  # noqa: F811
    said = lambda t, x, role="user": {"role": role, "time": t, "items": [{"t": "text", "text": x}]}
    long = "Add eggs to the list " + "and more " * 20
    monkeypatch.setattr(server, "SHARED", appsync.Shared())
    monkeypatch.setattr(server, "chat_view", lambda q: (200, {"tool": "claude", "session": "s1", "messages": [said(1, "Add milk"), said(2, "ok", "assistant"), said(3, long), said(4, "ok", "assistant")]}))
    calls = []
    monkeypatch.setattr(server, "remote_op", lambda m, op, a, w: calls.append((m, op, a)) or (True, json.dumps({"ok": True} if "sign" in a else {"message": long[:70], "effect": "e", "warning": "", "code": True, "sign": "abc"})))
    token = sign_in(hub)[0]
    st, _, r = post(hub, "/api/app/undo", {"pane": "studio/w1:p1"}, token)
    assert st == 200 and r["message"] == long and r["time"] == 3 and r["sign"] == "abc" and server.SHARED.undone("s1") == []
    assert post(hub, "/api/app/undo", {"pane": "studio/w1:p1", "sign": "abc", "time": 3, "code": False}, token)[0] == 200
    assert calls[-1] == ("studio", "undo_turn", {"pane": "w1:p1", "sign": "abc", "code": False})
    assert post(hub, "/api/app/undo", {"pane": "studio/w1:p1", "sign": "abc", "time": 0}, token)[0] == 200 and len(server.SHARED.undone("s1")) == 1
    assert [m.get("undone", False) for m in server.mark_undone(server.chat_view({})[1])["messages"]] == [False, False, True, True]
    assert server.mark_undone(server.chat_view({})[1])["undone"][0][0] == 3
    assert post(hub, "/api/app/undo", {"pane": "studio/w1:p1"})[0] in (401, 403) and post(hub, "/api/app/undo", {"pane": "studio/-x y"}, token)[0] == 400
    monkeypatch.setattr(server, "remote_op", lambda *a: (False, "op 'undo_turn' is not allowed from the God View"))
    assert "too old" in post(hub, "/api/app/undo", {"pane": "studio/w1:p1"}, token)[2]["error"]


def test_a_narrow_terminal_breaks_the_lines():
    page = """▔▔▔▔▔
  Rewind

  Restore to the point
  before you sent this
  message:

  │ Read list.txt, then
  │ change eggs
  │ (9s ago)

  The conversation goes
  back to before this
  message.

  ❯ 1. Restore conversation
    2. Never mind

  enter to confirm · esc
  to go back"""
    d = undo.claude_detail(page)
    assert (d["message"], d["effect"], d["options"][0]) == ("Read list.txt, then change eggs", "The conversation goes back to before this message.", ("Restore conversation", True))

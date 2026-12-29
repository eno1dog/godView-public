"""When an OpenCode works and when it is done: from what it writes down, since herdr doesn't know the screen of 2.5."""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import beacon  # noqa: E402
import opencode_scan  # noqa: E402

FREE, BUSY = "  Build · model\n  ~/app:main   12K  ctrl+p commands", "  Build · model\n   [⋯] esc interrupt      12K  ctrl+p commands"


def look(now, turn=None, said="idle", screen=FREE, focused=False):
    snap = {"panes": [{"pane_id": "w1:p1", "agent": "opencode", "agent_status": said, "focused": focused}], "agents": [{"pane_id": "w1:p1", "agent_status": said}]}
    beacon.mark_opencode(snap, lambda pid: screen, now, lambda ps: {"w1:p1": tuple(x * 1000 for x in turn)} if turn else {})
    assert snap["agents"][0]["agent_status"] == snap["panes"][0]["agent_status"]
    return snap["panes"][0]["agent_status"]


def test_a_turn_is_seen_from_beginning_to_end():
    beacon._TURNS.clear()
    assert look(1000, (900, 950, 950)) == "idle"                       # finished before we looked: no news
    assert look(1010, (1009, 950, 1010)) == "working"
    assert look(1015, (1009, 950, 1010), said="blocked") == "blocked"  # herdr sees its questions
    assert look(1020, (1009, 1019, 1019)) == "done"
    assert look(1030, (1009, 1019, 1019)) == "done"
    assert look(1031, (1009, 1019, 1019), focused=True) == "idle" and look(1032, (1009, 1019, 1019)) == "idle"


def test_a_turn_between_two_looks_still_counts():
    beacon._TURNS.clear()
    assert look(1000, (900, 950, 950)) == "idle"
    assert look(1010, (1006, 1008, 1008)) == "working"
    assert look(1014, (1006, 1008, 1008)) == "done"


def test_a_killed_turn_does_not_work_forever():
    beacon._TURNS.clear()
    assert look(1000, (990, 950, 995)) == "working"
    assert look(2000, (990, 950, 995)) == "idle"
    assert look(2010, (990, 950, 995), screen=BUSY) == "working"       # a long one, still going


def test_without_records_its_screen_tells():
    beacon._TURNS.clear()
    assert look(1000) == "idle"
    assert look(1010, screen=BUSY) == "working"
    assert look(1020) == "done"
    assert look(1030, screen="you: press esc interrupt\n" + "x\n" * 6 + FREE) == "done"


def test_turns_are_read_from_opencodes_own_file(tmp_path):
    db = tmp_path / "opencode.db"
    con = sqlite3.connect(db)
    con.execute("create table session_v2 (id text, time_updated integer, time_busy integer, time_idle integer)")
    con.executemany("insert into session_v2 values (?,?,?,?)", [("a", 5, 4, 3), ("b", 5, None, None)])
    con.execute("create table session (id text, time_updated integer)")
    con.commit()
    con.close()
    assert opencode_scan.turns(["a", "b", None], db=str(db)) == {"a": (4, 3, 5)}
    assert opencode_scan.turns([], db=str(db)) == {} and opencode_scan.turns(["a"], db=str(tmp_path / "none.db")) == {}

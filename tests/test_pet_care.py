"""The pet explains itself: a why line for its mood and a care journal of what was done for it."""
import importlib.machinery
import importlib.util
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402
import petmoves  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod_care", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_mod_care", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)


def test_why_line_says_the_reason_for_each_mood():
    assert petmoves.why_line("blocked", blocked=2) == "2 agents waiting on your answer"
    assert petmoves.why_line("blocked", blocked=1) == "1 agent waiting on your answer"
    assert petmoves.why_line("working", working=3) == "3 agents working right now"
    assert petmoves.why_line("idle") == "nothing is waiting and nothing is working"
    assert petmoves.why_line("sleep") == "all quiet for over an hour"
    assert petmoves.why_line("yawn") == "it is late on your clock"
    assert petmoves.why_line("dance") == "something good just happened"
    assert petmoves.why_line("hide") == "a test failed on a screen"


def test_every_award_day_and_change_lands_in_the_care_journal():
    st = {}
    d0 = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    gvtools.award_day(st, d0)
    gvtools.award(st, "reply", 2)
    _, ms = gvtools.award(st, "new_project", 17)
    assert any("level up" in e["text"] for e in gvtools.petlife(st)["journal"])
    gvtools.take_inbox(st, [{"seq": 1, "kind": "name", "value": "Rex", "n": 1}, {"seq": 2, "kind": "pet", "value": "fox", "n": 1}])
    texts = [e["text"] for e in gvtools.petlife(st)["journal"]]
    assert any("day 1 in a row" in t for t in texts) and any("replies sent" in t and "×2" in t for t in texts)
    assert "named Rex" in texts and "switched to the fox" in texts
    for i in range(60):
        gvtools.journal_add(st, f"line {i}")
    assert len(gvtools.petlife(st)["journal"]) == gvtools.JOURNAL_MAX and gvtools.petlife(st)["journal"][-1]["text"] == "line 59"


def test_profile_carries_the_journal_and_changes_when_it_does():
    st = {"pet": "fox"}
    gvtools.journal_add(st, "named Rex", "name")
    p = gvtools.pet_profile(st, now=1000)
    assert p["journal"] == [{"t": p["journal"][0]["t"], "text": "named Rex", "kind": "name"}]
    sig = gvtools.pet_profile_sig(p)
    gvtools.journal_add(st, "replies sent", "xp")
    assert gvtools.pet_profile_sig(gvtools.pet_profile(st, now=1000)) != sig


def test_hub_cleans_and_carries_the_journal_and_writes_the_why_line(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "PET_FILE", tmp_path / "pet.json")
    monkeypatch.setattr(server, "PET", {"profile": None, "busy": 0.0})
    monkeypatch.setattr(server, "GV_REPORT_FILE", tmp_path / "gv.json")
    monkeypatch.setattr(server, "GV_REPORT", {"data": None})
    st = {"pet": "fox", "pet_name": "Rex"}
    gvtools.award(st, "reply", 2)
    gvtools.journal_add(st, "named Rex", "name")
    prof = gvtools.pet_profile(st, now=1000)
    prof["utc_offset"] = 0
    server.set_pet_profile(prof)
    noon = 12 * 3600
    d = server.pet_digest({"counts": {"working": 2}}, now=noon)
    assert d["why"] == "2 agents working right now" and len(d["journal"]) == 2 and "replies sent" in d["journal"][0]["text"]
    assert server.pet_digest({"counts": {"blocked": 1, "working": 2}}, now=noon)["why"] == "1 agent waiting on your answer"
    assert server.pet_digest({"counts": {}}, now=noon + 4000)["why"] == "all quiet for over an hour"
    assert server.pet_digest({"counts": {}}, now=3 * 3600)["why"] == "it is late on your clock"
    dirty = server.clean_pet_profile({"pet": "cat", "journal": [{"t": 1, "text": "x" * 999}, "bad", {"t": "?", "text": "kept", "kind": "y" * 99}, {}] * 30})
    assert len(dirty["journal"]) == 20 and dirty["journal"][0] == {"t": 1, "text": "x" * 160}
    assert dirty["journal"][1] == {"t": 0, "text": "kept", "kind": "y" * 16}


def test_gv_card_shows_the_why_line_and_care_journal():
    st = {"pet": "cat", "pet_name": "Mochi"}
    gvtools.award(st, "reply")
    app = object.__new__(gv.App)
    app.lock, app.state, app.pet_event = threading.Lock(), st, (None, 0.0)
    app.rows = [{"status": "working"}, {"status": "working"}]
    app.last_busy, app.cheer_until = time.time(), 0
    assert app.pet_why_now(time.time()) == "2 agents working right now"
    app.rows.append({"status": "blocked"})
    assert app.pet_why_now(time.time()) == "1 agent waiting on your answer"
    text = "\n".join(t for t, _ in gvtools.pet_card(st, why="1 agent waiting on your answer"))
    assert "why: 1 agent waiting on your answer" in text and "care journal" in text and "replies sent" in text


def test_a_long_job_is_not_a_question(monkeypatch):
    import server
    monkeypatch.setattr(server, "pet_profile", lambda: {"pet": "cat", "frames": {}})
    long = {"counts": {"working": 1, "blocked": 0}, "attention": [{"id": "w1:p1", "flags": ["working_long"]}]}
    assert server.pet_digest(long)["mood"] == "working"
    assert server.pet_digest({**long, "counts": {"working": 1, "blocked": 1}})["mood"] == "blocked"

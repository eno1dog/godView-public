"""The pet on read-only displays (the Pi kiosk): gv sends its pet to the hub, the digest carries it with a mood and frames."""
import importlib.machinery
import importlib.util
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod_pet", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_mod_pet", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)

STATE = {"pet": "fox", "pet_name": "Rex", "petlife": {"xp": 400, "streak": 3}}


def test_profile_matches_gv_pick_name_level_and_hat():
    p = gvtools.pet_profile(STATE, now=1000)
    assert (p["pet"], p["name"], p["level"], p["hat"], p["streak"], p["title"]) == ("fox", "Rex", 6, "party hat", 3, "helper")
    assert set(p["frames"]) == {"idle", "working", "blocked", "cheer", "yawn", "dance", "hide", "sleep"}
    assert all(len(f) == gvtools.PET_FRAMES for f in p["frames"].values())
    assert p["frames"]["idle"][0][0].strip() == "▲"                   # the hat sits on top
    assert p["frames"]["working"][0] != p["frames"]["working"][1]     # the paws take turns


def test_profile_reaction_and_cheer_only_while_they_last():
    assert gvtools.pet_profile(STATE, "dance", 1008, now=1000)["event"] == "dance"
    assert gvtools.pet_profile(STATE, "dance", 990, now=1000)["event"] == ""
    assert gvtools.pet_profile(STATE, None, 0, cheer_until=1005, now=1000)["event"] == "cheer"


def test_no_hat_at_level_one_and_pet_off_sends_no_frames():
    p = gvtools.pet_profile({"pet": "cat"}, now=1)
    assert p["hat"] == "" and len(p["frames"]["idle"][0]) == 3
    assert gvtools.pet_profile({"pet": "off"}, now=1)["frames"] == {}


def _hub(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "PET_FILE", tmp_path / "pet.json")
    monkeypatch.setattr(server, "PET", {"profile": None, "busy": 0.0})
    monkeypatch.setattr(server, "GV_REPORT_FILE", tmp_path / "gv-report.json")
    monkeypatch.setattr(server, "GV_REPORT", {"data": None})
    return server


def test_hub_keeps_the_profile_and_picks_the_mood_from_the_digest(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    assert server.pet_digest({"counts": {}}, now=1000) is None          # nothing until gv sends a pet
    prof = gvtools.pet_profile(STATE, now=1000)
    prof["utc_offset"] = 0
    server.set_pet_profile(prof)
    server.PET["profile"] = None                                          # read back from the file, as after a hub restart
    noon = 12 * 3600
    d = server.pet_digest({"counts": {"working": 2}, "attention": []}, now=noon)
    assert (d["mood"], d["name"], d["level"], d["hat"]) == ("working", "Rex", 6, "party hat")
    assert d["frames"] == prof["frames"]["working"] and d["fps"] == 5
    assert server.pet_digest({"counts": {"working": 1, "blocked": 1}}, now=noon)["mood"] == "blocked"
    assert server.pet_digest({"counts": {}, "attention": []}, now=noon + 60)["mood"] == "idle"
    assert server.pet_digest({"counts": {}}, now=noon + 4000)["mood"] == "sleep"   # an hour after agents last worked
    assert server.pet_digest({"counts": {}}, now=3 * 3600)["mood"] in ("yawn", "sleep")


def test_hub_reaction_and_gv_clock(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    prof = gvtools.pet_profile(STATE, "dance", 2_000_000_000, now=1000)
    prof["utc_offset"] = -5 * 3600
    server.set_pet_profile(prof)
    assert server.pet_digest({"counts": {"working": 1}}, now=1000)["mood"] == "dance"
    server.PET["profile"]["event_until"] = 0
    server.PET["busy"] = 0.0                                              # no work seen yet, so not the after-an-hour sleep
    # 07:00 UTC is 02:00 on gv's clock: a yawn
    assert server.pet_digest({"counts": {}}, now=7 * 3600)["mood"] == "yawn"


def test_hub_cleans_what_it_is_sent(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    p = server.clean_pet_profile({"pet": "x" * 99, "level": "9", "event": "rm -rf", "fps": 999,
                                  "frames": {"idle": [["a" * 99, 5]], "evil": [["x"]], "working": "no"}})
    assert len(p["pet"]) == 20 and p["level"] == 0 and p["event"] == "" and p["fps"] == 10
    assert p["frames"] == {"idle": [["a" * 40, "5"]]}
    try:
        server.clean_pet_profile(["no"])
        assert False
    except ValueError:
        pass


def test_pet_off_hides_it_from_the_digest(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    server.set_pet_profile(gvtools.pet_profile({"pet": "off"}, now=1))
    assert server.pet_digest({"counts": {}}, now=1) is None


def _app():
    app = object.__new__(gv.App)
    app.lock, app.state, app.pet_event = threading.Lock(), dict(STATE), (None, 0.0)
    sent = []

    class H:
        fail = False

        def post(self, path, body, timeout=40):
            if H.fail:
                raise gv.HubError("404")
            sent.append((path, body["pet"]))
            return {"ok": True}

        def get(self, path):
            raise gv.HubError("404")                                          # no inbox: only asked for when no other gv runs here
    app.hub = H()
    return app, sent, H


def test_gv_sends_on_change_not_every_pass_and_backs_off_an_old_hub():
    app, sent, H = _app()
    app.pet_sync(1000)
    app.pet_sync(1002)
    assert len(sent) == 1 and sent[0][0] == "/api/gv/report" and sent[0][1]["name"] == "Rex"
    app.state["pet_name"] = "Max"
    app.pet_sync(1004)
    assert len(sent) == 2 and sent[1][1]["name"] == "Max"
    app.pet_sync(1700)                                                    # every 10 minutes anyway
    assert len(sent) == 3
    app2, sent2, H2 = _app()
    H2.fail = True
    app2.pet_sync(1000)
    H2.fail = False
    app2.pet_sync(1030)                                                   # waits a minute after a failure
    assert sent2 == []
    app2.pet_sync(1061)
    assert len(sent2) == 1


LIMITS = [("claude", {"5h": (18.0, "2h32"), "week": (27.0, "5.3d"), "age": 1.3}), ("codex", None)]


def test_report_carries_limits_and_theme():
    rep = gvtools.gv_report({**STATE, "theme": "black"}, LIMITS, now=1000)
    assert rep["limits"] == [{"name": "claude", "age_s": 1, "5h": {"pct": 18.0, "resets": "2h32"}, "week": {"pct": 27.0, "resets": "5.3d"}},
                             {"name": "codex", "age_s": None}]
    assert rep["theme"]["id"] == "black" and rep["theme"]["bg"].startswith("#")
    assert gvtools.report_theme({"theme": "nope"})["id"] == gvtools.load_themes()[0]["id"]     # an unknown theme falls back


def test_hub_digest_limits_age_and_theme(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    rep = gvtools.gv_report({**STATE, "theme": "black"}, LIMITS, now=1000)
    rep["theme"]["bg"] = "red; evil"
    pet, data = server.set_gv_report(rep)
    assert pet["pet"] == "fox"
    server.GV_REPORT["data"] = None                                       # read back from the file
    lim = server.plan_limits_digest(now=data["updated"] + 60)
    assert lim[0]["5h"]["pct"] == 18.0 and lim[0]["age_s"] == 61 and lim[1]["age_s"] is None
    th = server.gv_report()["theme"]
    assert th["id"] == "black" and "bg" not in th                         # only #rrggbb colors pass
    try:
        server.set_gv_report("no")
        assert False
    except ValueError:
        pass


def test_gv_resends_when_a_limit_or_the_theme_changes():
    app, sent, H = _app()
    app.limits, app.themes = LIMITS, None
    app.pet_sync(1000)
    app.pet_sync(1002)
    app.limits = [("claude", {"5h": (19.0, "2h"), "week": (27.0, "5d"), "age": 1})]
    app.pet_sync(1004)
    app.state["theme"] = gvtools.load_themes()[1]["id"]                # another real theme
    app.pet_sync(1006)
    assert len(sent) == 3


def test_time_left_counts_on_while_gv_is_closed(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    row = {"pct": 42.0, "resets": "2h10"}
    assert server._counted_down(row, 30) == row
    assert server._counted_down(row, 3600) == {"pct": 42.0, "resets": "1h10"}
    assert server._counted_down(row, 8000) == {"pct": 0.0, "resets": "reset"}
    assert server._counted_down({"pct": 7.0, "resets": "3.1d"}, 86400)["resets"] == "2.1d"
    assert server._counted_down({"pct": 7.0, "resets": "1.1d"}, 43200)["resets"] == "14h24"
    for said in ("", "reset", "now"):
        assert server._counted_down({"pct": 0.0, "resets": said}, 9e5)["resets"] == said

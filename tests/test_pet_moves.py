"""The pet's moves: drawn once, played at the same moment in gv, the app and on displays."""
import threading
import time

import gvtools
import petmoves
import server
from tests.test_app_auth import get, hub, post, sign_in  # noqa: F401
from tests.test_auth import secured  # noqa: F401
from tests.test_pet_display import STATE, _hub, gv


def test_every_pet_does_every_move_in_one_steady_size():
    for pet in petmoves.PETS:
        for hat in (None, petmoves.hat_named("party hat"), petmoves.hat_named("star crown")):
            for name, (secs, say) in petmoves.MOVES.items():
                fr = petmoves.frames(pet, name, hat)
                assert len(fr) == secs * petmoves.FPS and say
                assert {len(f) for f in fr} == {petmoves.ROWS} and len({len(l) for f in fr for l in f}) == 1, (pet, name)
                assert len({tuple(f) for f in fr}) > 2, (pet, name)             # it really moves
                assert name == "magic" or all("".join(f).strip() for f in fr)


def test_what_it_does_by_itself_follows_from_the_clock():
    seen = {}
    for now in range(0, petmoves.EVERY * 40):
        got = petmoves.alone(now)
        if got:
            seen.setdefault(now // petmoves.EVERY, set()).add(got[0])
    assert len(seen) == 40 and all(len(v) == 1 for v in seen.values()) and len(set.union(*seen.values())) > 3


def test_the_hub_tells_every_screen_the_same_start(monkeypatch):
    monkeypatch.setattr(server, "PET_SHOW", {"move": None, "t": 0.0})
    monkeypatch.setattr(petmoves, "alone", lambda now, ahead=0: None)
    assert server.pet_show(1000) is None
    assert server.pet_play("disco", now=1000)["t"] == 1000
    assert server.pet_show(1007.9)["move"] == "disco" and not server.pet_show(1007.9)["own"] and server.pet_show(1008.1) is None
    try:
        server.pet_play("rm -rf")
        assert False
    except ValueError:
        pass


def test_its_own_moves_are_told_ahead_and_keep_one_start(monkeypatch):
    monkeypatch.setattr(server, "PET_SHOW", {"move": None, "t": 0.0})
    monkeypatch.setattr(petmoves, "alone", lambda now, ahead=0: ("look", 500) if 500 - ahead <= now < 505 else None)
    said = [server.pet_show(n) for n in (484, 486, 499, 502, 504.9, 505.1)]
    assert said[0] is None and said[-1] is None
    assert all(s["move"] == "look" and s["t"] == 500 and s["own"] for s in said[1:-1])


def test_a_display_gets_the_frames_and_the_app_gets_them_once(tmp_path, monkeypatch):
    s = _hub(tmp_path, monkeypatch)
    monkeypatch.setattr(s, "PET_SHOW", {"move": None, "t": 0.0})
    monkeypatch.setattr(petmoves, "alone", lambda now, ahead=0: ("look", now - 1))
    assert s.pet_moves()["moves"] == []
    s.set_pet_profile({**gvtools.pet_profile(STATE, now=1000), "utc_offset": 0})
    noon = 12 * 3600
    assert s.pet_digest({"counts": {}}, now=noon)["mood"] == "idle"                          # the app plays moves itself
    assert s.pet_digest({"counts": {"working": 1}}, now=noon, moving=True)["mood"] == "working"      # its own only when idle
    s.pet_play("spin", now=noon)
    d = s.pet_digest({"counts": {"working": 1}}, now=noon + 1, moving=True)
    assert d["frames"] == petmoves.frames("fox", "spin", petmoves.hat_named("party hat")) and d["fps"] == petmoves.FPS
    m = s.pet_moves()
    assert m["key"] == "fox/party hat" and {x["id"] for x in m["moves"]} == set(petmoves.MOVES)


def test_over_the_wire(hub, tmp_path, monkeypatch):  # noqa: F811
    _hub(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "PET_SHOW", {"move": None, "t": 0.0})
    server.set_pet_profile(gvtools.pet_profile(STATE))
    tok = sign_in(hub)[0]
    st, _, r = post(hub, "/api/app/move", {"move": "flip"}, tok)
    assert st == 200 and r["show"]["move"] == "flip" and abs(r["now"] - r["show"]["t"]) < 2
    assert post(hub, "/api/app/move", {"move": "nope"}, tok)[0] == 400 and post(hub, "/api/app/move", {"move": "flip"})[0] in (401, 403)
    assert len(get(hub, "/api/app/moves", tok)[1]["moves"]) == len(petmoves.MOVES)


def _app():
    app = object.__new__(gv.App)
    app.lock, app.state, app.pet_event, app.C = threading.Lock(), {"pet": "cat", "petlife": {"xp": 400}}, (None, 0.0), {k: 0 for k in ("dim", "warn", "bad", "ok", "accent")}
    app.cheer_until, app.last_busy, app.first_load, app.msg, sent = 0, time.time(), 1, "", []
    app.hub = type("H", (), {"post": lambda self, path, body, timeout=40: sent.append((path, body))})()
    return app, sent


def test_gv_plays_what_the_app_started_and_tells_what_it_started():
    app, sent = _app()
    app.pet_watch({"move": "disco", "ago": 2.0, "own": False})                   # no word about whose clock
    name, into = app.pet_moving(time.time(), idle=False)
    assert name == "disco" and 1.9 < into < 2.3
    app.pet_play("spin")
    for _ in range(50):
        if sent:
            break
        time.sleep(0.02)
    assert sent == [("/api/pet/move", {"move": "spin"})] and "Wheee" in app.msg
    app.pet_watch({"move": "disco", "ago": 2.0, "own": False})                   # an answer from just before
    assert app.pet_moving(time.time(), idle=False)[0] == "spin"
    app.pet_show = {"move": "look", "t": time.time() - 1, "own": True}
    assert app.pet_moving(time.time(), idle=False) is None and app.pet_moving(time.time(), idle=True)
    app.pet_play("surprise", quiet=True)
    assert app.pet_show["move"] in petmoves.MOVES


def test_gv_draws_it_in_the_planets_corner():
    app, _ = _app()
    for name in petmoves.MOVES:
        grid = [[" "] * 40 for _ in range(14)]

        def put(y, x, text, *a):
            assert 0 <= y < 14 and x >= 0
            for i, c in enumerate(text):
                grid[y][x + i] = c
        app.put, app._globe_box = put, (2, 1, 12, 36)
        app.pet_show = {"move": name, "t": time.time() - 0.2, "own": False}
        app.draw_globe_extras(0, 1)
        shown = ["".join(r).rstrip() for r in grid]
        assert "lv6" in shown[11] and any("(" in r for r in shown[6:12]), (name, shown)

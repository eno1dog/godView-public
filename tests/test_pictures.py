"""Pictures an agent made: which ones are listed, and which can be fetched."""
import base64
import json
import os
import time

import pytest

import beacon
import pictures
import server
from test_app_auth import get, hub, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 100


@pytest.fixture
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(pictures, "_ok", {})
    monkeypatch.setattr(pictures.tempfile, "gettempdir", lambda: str(tmp_path / "scratch"))
    home = tmp_path / "home"
    shop = home / "shop"
    (shop / "node_modules").mkdir(parents=True)
    (tmp_path / "scratch").mkdir()
    for f in ("home/shop/page.png", "home/shop/node_modules/x.png", "scratch/shot.png", "scratch/other.png", "home/private.png"):
        (tmp_path / f).write_bytes(PNG)
    (shop / "notes.txt").write_text("hello")
    record = home / "record.jsonl"
    record.write_text(json.dumps({"text": f"saved to {tmp_path}/scratch/shot.png, see /etc/logo.png"}) + "\n")
    return tmp_path, home, shop, record


def names(r):
    return sorted(x["name"] for x in r["pictures"])


def test_the_project_and_what_the_session_named(place):
    tmp, home, shop, record = place
    assert names(pictures.listing(str(shop), record, home)) == ["page.png", "shot.png"]
    assert names(pictures.listing(str(shop), None, home)) == ["page.png"]


def test_the_home_folder_is_no_project(place):
    tmp, home, shop, record = place
    assert pictures.in_folder(str(home), home) == [] and pictures.in_folder(str(tmp), home) == [] and pictures.in_folder("", home) == []


def test_old_ones_and_links_are_left_out(place):
    tmp, home, shop, record = place
    old = shop / "old.png"
    old.write_bytes(PNG)
    os.utime(old, (1, 1))
    (shop / "link.png").symlink_to(home / "private.png")
    assert names(pictures.listing(str(shop), None, home)) == ["page.png"]


def test_only_listed_pictures_can_be_fetched(place):
    tmp, home, shop, record = place
    get_ = lambda p: pictures.part(str(p), 0, str(shop), record, home)  # noqa: E731
    ok, r = get_(shop / "page.png")
    assert ok and base64.b64decode(r["data"]) == PNG and r["type"] == "image/png" and r["size"] == len(PNG)
    assert get_("page.png")[0] and get_(tmp / "scratch" / "shot.png")[0]
    for no in (home / "private.png", tmp / "scratch" / "other.png", shop / "notes.txt", shop / ".." / "private.png", "/etc/passwd", shop / "gone.png"):
        assert get_(no)[0] is False
    assert pictures.part(None, 0, str(shop), record, home)[0] is False and pictures.part("page.png", -1, str(shop), record, home)[0] is False


def test_a_picture_in_name_only_is_not_sent(place):
    tmp, home, shop, record = place
    (shop / "secret.png").write_text("not a picture")
    assert pictures.part("secret.png", 0, str(shop), record, home) == (False, "that isn't a picture")


def test_a_large_one_is_made_smaller_or_refused(place, monkeypatch):
    tmp, home, shop, record = place
    (shop / "big.png").write_bytes(PNG + b"\0" * 500_000)
    monkeypatch.setattr(pictures, "_smaller", lambda p, out: bool(open(out, "wb").write(b"\xff\xd8\xff" + b"1" * 50_000)))
    ok, r = pictures.part("big.png", 0, str(shop), record, home)
    assert ok and r["type"] == "image/jpeg" and r["size"] == 50_003 and len(json.dumps(r)) < 60_000
    (shop / "huge.png").write_bytes(PNG + b"\0" * pictures.MAX)
    monkeypatch.setattr(pictures, "_smaller", lambda p, out: False)
    assert "too large" in pictures.part("huge.png", 0, str(shop), record, home)[1]


def test_the_hub_puts_the_parts_together(place, monkeypatch):
    tmp, home, shop, record = place
    data = b"\x89PNG\r\n\x1a\n" + os.urandom(100_000)
    (shop / "page.png").write_bytes(data)
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": time.time(), "data": {"control": True, "panes": [{"pane_id": "w1:p1", "agent": "claude"}]}}})

    def ask(machine, op, args, wait=None):
        if op == "list_pictures":
            return pictures.listing(str(shop), record, home), None, 200
        ok, r = pictures.part(args["path"], args["at"], str(shop), record, home)
        return (r, None, 200) if ok else (None, r, 502)
    st, body = server.agent_pictures("box/w1:p1", ask)
    assert st == 200 and names(body) == ["page.png", "shot.png"]
    assert server.agent_picture("box/w1:p1", str(shop / "page.png"), ask) == (200, "image/png", data)
    assert server.agent_picture("box/w1:p1", "/etc/passwd", ask)[:2] == (409, None)
    assert server.agent_pictures("box/w9:p9", ask)[0] == 404 and server.agent_pictures("nope", ask)[0] == 404
    old = lambda *a, **k: (None, "op 'list_pictures' is not allowed", 502)  # noqa: E731
    assert "too old" in server.agent_pictures("box/w1:p1", old)[1]["error"]


def test_a_reporter_answers_for_its_own_panes_only(place, monkeypatch):
    tmp, home, shop, record = place
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [{"pane_id": "w1:p1", "agent": "claude", "cwd": str(shop)}, {"pane_id": "w1:p2", "cwd": str(shop)}]})
    monkeypatch.setattr(beacon, "session_record", lambda p, home=None: record)
    run = lambda pane, **k: beacon.execute({"op": "list_pictures", "args": {"pane": pane}}, home=home, **k)  # noqa: E731
    ok, r = run("w1:p1")
    assert ok and names(json.loads(r)) == ["page.png", "shot.png"]
    assert run("w1:p2")[0] is False and run("w1:p1", allow_control=False)[0] is False


def test_a_device_has_to_be_signed_in(hub):  # noqa: F811
    assert get(hub, "/api/app/pictures?pane=w1:p1", "")[0] in (401, 403)

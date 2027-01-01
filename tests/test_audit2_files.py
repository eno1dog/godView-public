"""Regression tests for file-transfer and trash fixes."""
import base64
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import files  # noqa: E402


def make_home(tmp_path):
    h = tmp_path / "me"
    for d in ("work/shop", "work/lib"):
        (h / d).mkdir(parents=True)
    return str(h)


def clear_coming():
    for tmp, _, _ in list(files._coming.values()):
        try:
            os.unlink(tmp)
        except OSError:
            pass
    files._coming.clear()


def test_linux_trash_path_is_url_encoded(tmp_path):
    h = make_home(tmp_path)
    p = Path(h) / "work" / "a b#é.txt"
    p.write_text("x")
    files.trash("~/work/a b#é.txt", h, "linux")
    info = (Path(h) / ".local/share/Trash/info/a b#é.txt.trashinfo").read_text()
    assert "Path=" + str(Path(os.path.realpath(h)) / "work/a%20b%23%C3%A9.txt") + "\n" in info
    assert (Path(h) / ".local/share/Trash/files/a b#é.txt").read_text() == "x"


def test_receive_reuses_id_and_cleans_up_old_and_bad_pieces(tmp_path):
    h = make_home(tmp_path)
    clear_coming()
    folder = "~/work/lib"
    part = base64.b64encode(b"hello ").decode()
    make = lambda fid, at, data, last=False, name="x.bin": files.run(
        "file_put", {"id": fid, "at": at, "data": data, "folder": folder, "name": name, "last": last}, h)
    try:
        assert make("abcdefgh1", 0, part)[0]
        old = files._coming["abcdefgh1"][0]
        assert Path(old).exists()
        assert make("abcdefgh1", 0, part)[0]                    # starting over replaces the old half-written file
        new = files._coming["abcdefgh1"][0]
        assert new != old and not Path(old).exists() and Path(new).exists()
        assert make("abcdefgh1", 6, base64.b64encode(b"world").decode(), last=True)[0]
        assert (Path(h) / "work/lib/x.bin").read_bytes() == b"hello world"
        assert "abcdefgh1" not in files._coming and list((Path(h) / "work/lib").glob(".gv-*.part")) == []

        assert make("abcdefgh2", 0, "!!!not-base64!!!", name="bad.bin")[0] is False
        assert "abcdefgh2" not in files._coming and list((Path(h) / "work/lib").glob(".gv-*.part")) == []

        assert make("abcdefgh3", 0, part, name="x3.bin")[0]
        tmp = files._coming["abcdefgh3"][0]
        assert make("abcdefgh3", 5, part, name="x3.bin")[0] is False           # out of order: aborted, not left behind
        assert "abcdefgh3" not in files._coming and not Path(tmp).exists()
        assert list((Path(h) / "work/lib").glob(".gv-*.part")) == []
    finally:
        clear_coming()


def test_stale_cleanup_ignores_a_file_already_gone(tmp_path):
    h = make_home(tmp_path)
    clear_coming()
    files._coming["stale123"] = (os.path.join(h, "work", ".gv-missing.part"), os.path.join(h, "work", "nope"), 0)
    try:
        assert files.run("file_put", {"id": "fresh1234", "at": 0, "data": base64.b64encode(b"x").decode(),
                                      "folder": "~/work/lib", "name": "n.bin", "last": True}, h)[0]
        assert "stale123" not in files._coming and (Path(h) / "work/lib/n.bin").read_bytes() == b"x"
    finally:
        clear_coming()

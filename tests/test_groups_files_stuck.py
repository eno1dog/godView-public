import base64
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import files  # noqa: E402
import groups  # noqa: E402
import stuck  # noqa: E402
import transcripts  # noqa: E402


def pane(i, cwd, machine="desk", main=""):
    return {"id": i, "machine": machine, "cwd": cwd, "main": main}


def test_a_chat_is_in_the_project_of_its_folder_unless_somebody_said_otherwise(tmp_path):
    told = []
    g = groups.Groups(tmp_path / "g.json", lambda: told.append(1))
    shop = g.save(None, " Shop ", [{"machine": "desk", "path": "/home/a/shop/"}, {"machine": "lab", "path": "/home/b/shop-app"}])
    api = g.save(None, "Shop API", [{"machine": "desk", "path": "/home/a/shop/api"}])
    panes = [pane("w1:p1", "/home/a/shop/web"), pane("w1:p2", "/home/a/shop/api/v2"), pane("w1:p3", "/home/a/shopping"), pane("lab/w1:p1", "/home/b/shop-app", "lab"),
             pane("w1:p4", "/home/a/shop", "lab"), pane("w1:p5", "/home/a/gv-worktrees/shop-claude-1", main="/home/a/shop")]
    of = g.view(panes)["of"]
    assert {k: v["name"] for k, v in of.items()} == {"w1:p1": "Shop", "w1:p2": "Shop API", "lab/w1:p1": "Shop", "w1:p5": "Shop"}      # the longest folder wins; same path elsewhere doesn't count
    g.put("w1:p3", shop, "/home/a/shopping")
    g.put("w1:p1", None, "/home/a/shop/web")
    v = groups.Groups(tmp_path / "g.json").view(panes)                                    # after a restart too
    assert v["of"]["w1:p3"]["by_hand"] and "w1:p1" not in v["of"] and v["groups"][0]["chats"] == ["w1:p3", "lab/w1:p1", "w1:p5"]
    assert "w1:p3" not in g.view([pane("w1:p3", "/home/a/other")])["of"]                    # the id was used again
    g.delete(shop)
    assert [x["id"] for x in g.view(panes)["groups"]] == [api] and "w1:p3" not in g.view(panes)["of"]
    assert len(told) == 5 and (tmp_path / "g.json").stat().st_mode & 0o777 == 0o600


def test_what_can_not_be_a_project(tmp_path):
    g = groups.Groups(tmp_path / "g.json")
    g.save(None, "Shop", [])
    for name, folders in (("", []), ("shop", []), ("x" * 61, []), ("A\nB", None), ("Home", [{"machine": "desk", "path": "/home/a"}]), ("Up", [{"machine": "desk", "path": "/home/a/b/../.."}]), ("Rel", [{"machine": "desk", "path": "a/b/c"}])):
        with pytest.raises(groups.GroupError):
            g.save(None, name, folders)
    for f in (lambda: g.save("gone", "New", []), lambda: g.delete("gone"), lambda: g.put("w1:p1", "gone", "")):
        with pytest.raises(groups.GroupError):
            f()


def test_folders_that_look_like_one_project_are_offered():
    known = [("desk", "/home/a/p/godView"), ("desk", "/home/a/p/godView-public"), ("lab", "/home/b/godView-ios"), ("desk", "/home/a/p/godView/docs"), ("desk", "/home/a/p/shop"), ("desk", "/home/a/p/notes")]
    (one,) = groups.suggest(known, [])
    assert one["name"] == "God View" and [f["path"] for f in one["folders"]] == ["/home/a/p/godView", "/home/a/p/godView-public", "/home/b/godView-ios"]
    assert groups.suggest(known, [{"folders": one["folders"]}]) == []


def test_a_worktree_knows_its_checkout(tmp_path):
    wt = tmp_path / "copies" / "shop-1"
    (wt / "src").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {tmp_path}/shop/.git/worktrees/shop-1\n")
    (tmp_path / "shop" / ".git").mkdir(parents=True)
    home = str(tmp_path)
    real = os.path.realpath(home)
    assert groups.main_folder(f"{real}/copies/shop-1/src", home) == f"{tmp_path}/shop"
    assert groups.main_folder(f"{real}/shop", home) == groups.main_folder("/", home) == groups.main_folder("", home) == ""


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "me"
    for d in ("work/shop/src", "work/lib", ".ssh", "Library", "Documents"):
        (h / d).mkdir(parents=True)
    (h / "work/shop/a.txt").write_text("hello\napi_key=abcdefgh12345\n")
    (h / "work/shop/.env").write_text("X=1")
    (h / "work/shop/server.key").write_text("k")
    (h / ".ssh/id_rsa").write_text("k")
    (tmp_path / "outside.txt").write_text("no")
    (h / "work/shop/out").symlink_to(tmp_path / "outside.txt")
    (h / "work/shop/keys").symlink_to(h / ".ssh")
    return str(h)


def test_files_are_listed_and_private_ones_stay_closed(home, tmp_path):
    ok, d = files.run("file_list", {"path": "~/work/shop"}, home)
    assert ok and [(x["name"], x["dir"]) for x in d["items"]] == [("src", True), ("a.txt", False)] and d["shown"] == "~/work/shop" and d["closed"] == 2
    assert files.run("file_list", {"path": "~"}, home)[1]["parent"] is None
    ok, d = files.run("file_text", {"path": "~/work/shop/a.txt"}, home)
    assert ok and "hello" in d["text"] and "abcdefgh" not in d["text"]
    for p in ("~/work/shop/.env", "~/work/shop/server.key", "~/.ssh/id_rsa", "~/work/shop/keys/id_rsa", "~/work/shop/out", "~/Library", str(tmp_path / "outside.txt"), "~/../outside.txt", "", None, "a\0b", "/"):
        for op in ("file_list", "file_text", "file_part", "file_trash")[0 if p else 1:]:      # no path: the list begins at home
            assert files.run(op, {"path": p, "at": 0}, home)[0] is False, (op, p)


def test_a_reporter_can_say_it_in_one_answer_and_only_does_what_it_was_started_for(home):
    import beacon
    h = Path(home)
    (h / "work/lib/long.txt").write_text("\u4e16\n" * 30_000)
    for i in range(500):
        (h / "work/lib" / (f"{i:03d}" + "\u4e16" * 60)).write_text("")
    run = lambda op, a, **k: beacon.execute({"op": op, "args": {"pane": "w0:p0", **a}}, home=home, **k)      # noqa: E731
    ok, said = run("file_text", {"path": "~/work/lib/long.txt"})
    assert ok and len(said) < 60_000 and json.loads(said)["cut"]
    ok, said = run("file_list", {"path": "~/work/lib"})
    d = json.loads(said)
    assert ok and len(said) < 60_000 and d["items"] and len(d["items"]) + d["more"] == 501
    ok, said = run("file_part", {"path": "~/work/lib/long.txt", "at": 0})
    assert ok and len(said) < 60_000
    assert not run("file_list", {"path": "~"}, allow_control=False)[0]
    assert "--allow-create" in run("file_mkdir", {"folder": "~/work", "name": "n"})[1] and not (h / "work/n").exists()
    assert run("file_mkdir", {"folder": "~/work", "name": "n"}, allow_create=True)[0] and (h / "work/n").is_dir()
    assert not run("file_put", {"id": "abcdefgh9", "at": 0, "data": 5, "folder": "~/work", "name": "x"}, allow_create=True)[0]


def test_files_move_and_never_overwrite(home):
    h = Path(home)
    assert files.run("file_mkdir", {"folder": "~/work", "name": "new"}, home)[0] and (h / "work/new").is_dir()
    ok, d = files.run("file_move", {"path": "~/work/shop/a.txt", "folder": "~/work/new", "name": "b.txt"}, home)
    assert ok and (h / "work/new/b.txt").read_text().startswith("hello") and not (h / "work/shop/a.txt").exists()
    (h / "work/lib/b.txt").write_text("mine")
    assert files.run("file_move", {"path": "~/work/new/b.txt", "folder": "~/work/lib"}, home) == (False, "there is already something called b.txt there")
    assert (h / "work/lib/b.txt").read_text() == "mine" and (h / "work/new/b.txt").exists()
    for a in ({"path": "~/work", "folder": "~/work/lib"}, {"path": "~/Documents", "folder": "~/work"}, {"path": "~/work/lib", "name": ".hid"}, {"path": "~/work/lib", "name": "a/b"}, {"path": "~", "folder": "~/work"},
              {"path": "~/work/lib", "folder": "~/.ssh"}, {"path": "~/work/lib/b.txt", "name": "x.key"}):
        assert files.run("file_move", a, home)[0] is False, a


def test_the_bin_keeps_everything(home):
    h = Path(home)
    for n in (1, 2):
        (h / "work/a.txt").write_text(str(n))
        files.trash("~/work/a.txt", home, "darwin")
    assert sorted(p.read_text() for p in (h / ".Trash").iterdir()) == ["1", "2"]
    (h / "work/c.txt").write_text("3")
    files.trash("~/work/c.txt", home, "linux")
    assert (h / ".local/share/Trash/files/c.txt").exists() and f"/work/c.txt\n" in (h / ".local/share/Trash/info/c.txt.trashinfo").read_text()
    (h / "work/lib/.git").mkdir()
    for p in ("~/work", "~/work/lib", "~"):
        with pytest.raises(files.FileError):
            files.trash(p, home, "darwin")


def test_a_file_travels_in_parts_and_gets_its_name_once_it_is_whole(home):
    h, data = Path(home), os.urandom(files.PART * 2 + 10)
    (h / "work/shop/big.bin").write_bytes(data)
    parts = [files.part("~/work/shop/big.bin", at, home) for at in range(0, len(data), files.PART)]
    assert len(parts) == 3 and parts[0]["size"] == len(data)
    for i, p in enumerate(parts):
        a = {"id": "abcdefgh1", "at": i * files.PART, "data": p["data"], "folder": "~/work/lib", "name": "big.bin", "last": i == 2}
        assert not (h / "work/lib/big.bin").exists() and files.run("file_put", a, home)[0]
    assert (h / "work/lib/big.bin").read_bytes() == data and [p.name for p in (h / "work/lib").iterdir()] == ["big.bin"]
    assert files.run("file_put", {**a, "at": 0, "id": "abcdefgh2"}, home)[0] is False                      # the name is taken
    assert files.run("file_put", {**a, "at": 5, "id": "abcdefgh3", "name": "n"}, home)[0] is False         # no beginning


def step(what="npm test", bad=False, name="Bash"):
    return {"t": "tool", "name": name, "summary": what, **({"bad": True} if bad else {})}


def said(*items):
    return [{"role": "user", "items": [{"t": "text", "text": "go"}]}, {"role": "assistant", "items": list(items)}]


def test_what_looks_stuck_and_what_does_not():
    look = lambda items, **k: (stuck.look(said(*items), 10_000, **{"since": 0, "updated": 9_990, **k}) or {}).get("kind")      # noqa: E731
    assert look([step()] * 5) == "same" and look([step()] * 4) is None and look([step()] * 5, since=9_900) is None
    assert look([step("edit a"), step()] * 5) == "same" and look([step(f"edit {i}") for i in range(20)]) is None
    assert look([step("sleep 60; gh run view")] * 9) is None and look([step("curl localhost", True)] * 5) == "same"             # waiting is looking again
    assert look([step(f"try {i}", True) for i in range(6)]) == "fails" and look([step(f"try {i}", True) for i in range(6)] + [step("ok")]) is None
    assert look([step("make")], updated=10_000 - 1800) == "quiet" and look([], updated=None) is None
    assert stuck.look(said(*[step()] * 9) + [{"role": "user", "items": []}], 10_000, 9_990, 0) is None                           # a new turn starts fresh


def test_a_failed_step_is_marked_and_its_output_is_not_sent():
    use = lambda i: {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "id": i, "name": "Bash", "input": {"command": "make " + i}}]}}      # noqa: E731
    done = lambda i, bad: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "is_error": bad, "content": "private output"}]}}        # noqa: E731
    recs = [use("a"), done("a", True), use("b"), done("b", False), done("gone", True)]
    msgs = transcripts._group(transcripts._parse("\n".join(map(json.dumps, recs)).encode(), transcripts._claude_items))
    assert [(x["summary"], x.get("bad")) for x in msgs[0]["items"]] == [("make a", True), ("make b", False)] and len(msgs) == 1 and "private" not in json.dumps(msgs) and "_call" not in json.dumps(msgs)
    call = {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "call_id": "c1", "arguments": "{\"cmd\":\"make\"}"}}
    out = lambda n: {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": f"Process exited with code {n}\nprivate output"}}      # noqa: E731
    for n, bad in ((2, True), (0, False)):
        msgs = transcripts._group(transcripts._parse("\n".join(map(json.dumps, [call, out(n)])).encode(), transcripts._codex_items))
        assert msgs[0]["items"][0].get("bad") is bad and "private" not in json.dumps(msgs)


def _hub(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "SHARED", server.appsync.Shared())
    monkeypatch.setattr(server, "GROUPS", groups.Groups(tmp_path / "g.json", server.SHARED.touch))
    monkeypatch.setattr(server, "STUCK", {})
    monkeypatch.setattr(server, "STUCK_LOOK", {})
    return server


def test_the_hub_says_once_that_an_agent_may_be_stuck(tmp_path, monkeypatch):
    server, told = _hub(tmp_path, monkeypatch), []
    monkeypatch.setattr(server.PUSH, "notify_event", lambda *a, **k: told.append((a, k["workspace"])))
    rows, chat = {"lab/w1:p1": ("working", "/home/b/shop", "s"), "w1:p1": ("idle", "/x", "")}, lambda q: (200, {"messages": said(*[step()] * 6)})
    for t in (0, 100, 600, 800):
        server.stuck_tick(t, rows, chat)
    assert told == [(("stuck", "lab/w1:p1"), "shop")] and server.STUCK["lab/w1:p1"]["kind"] == "same"
    server.stuck_tick(900, {"lab/w1:p1": ("idle", "/home/b/shop", "s")}, chat)
    assert server.STUCK == {}


def test_the_hub_keeps_projects_and_moves_files_between_computers(tmp_path, monkeypatch, home):
    server = _hub(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "group_panes", lambda: [pane("w1:p1", home + "/work/shop")])
    monkeypatch.setattr(server, "projects_now", lambda: [])
    st, d = server.groups_change({"op": "save", "name": "Shop", "folders": []})
    assert st == 200 and server.groups_change({"op": "put", "pane": "w1:p1", "group": d["id"]})[1]["of"]["w1:p1"]["name"] == "Shop"
    assert server.groups_change({"op": "put", "pane": "w9:p9", "group": d["id"]})[0] == 404 and server.groups_change({"op": "x"})[0] == 400
    me = server.gitview.machine_name()
    monkeypatch.setattr(server, "group_panes", lambda: [pane("w1:p1", home + "/work/shop", me)])
    assert server.file_change({"op": "trash", "path": home + "/work/shop"})[0] == 409                 # a session works there

    def ask(machine, op, a):
        ok, r = files.run(op, a, home)
        return (200, r) if ok else (409, {"error": r})
    (Path(home) / "work/shop/big.bin").write_bytes(b"x" * (files.PART + 5))
    assert server.file_send("a", "~/work/shop/big.bin", "b", "~/work/lib", ask)[0] == 200
    assert (Path(home) / "work/lib/big.bin").stat().st_size == files.PART + 5
    assert server.file_send("a", "~/work/shop/big.bin", "b", "~/work/lib", ask)[0] == 409             # never over what is there

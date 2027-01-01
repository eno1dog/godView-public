"""Setup commands of a project run in its new worktrees, and only after a person read exactly those."""
import json
import os
import time
from pathlib import Path

import beacon
import gitview
import pytest
import server
import wtsetup
from test_isolated_sessions import _start, git, repo


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/sh")
    d = repo(tmp_path)

    def says(text):
        (d / wtsetup.NAME).write_text(text)
        git(d, "add", "-A")
        git(d, "commit", "-qm", "setup")
    n = iter(range(1, 99))
    return d, says, lambda: gitview.session_worktree(str(d), "claude", now=next(n))[1]


def test_nothing_runs_before_someone_read_it(proj):
    d, says, new = proj
    assert wtsetup.begin(new())["state"] == "none"
    says("echo hi > made.txt\n")
    wt = new()
    r = wtsetup.begin(wt)
    assert r["state"] == "unread" and "godctl worktree-setup" in r["say"] and not (Path(wt) / "made.txt").exists()
    heard = []
    assert wtsetup.main(str(d), ask=lambda q: "n", say=heard.append) == 0 and wtsetup.begin(wt)["state"] == "unread"
    wtsetup.main(str(d), ask=lambda q: "y", say=heard.append)
    assert "    echo hi > made.txt" in heard and os.stat(wtsetup.store()).st_mode & 0o777 == 0o600
    assert wtsetup.begin(wt) == {"state": "ok", "say": "ran its setup commands"} and (Path(wt) / "made.txt").read_text() == "hi\n"
    assert not (d / "made.txt").exists()
    says("echo other > made.txt\n")                                   # changed: a new yes
    assert wtsetup.begin(new())["state"] == "unread"
    wtsetup.main(str(d), ask=lambda q: "y", say=heard.append)
    assert wtsetup.begin(new())["state"] == "ok"
    wtsetup.main(str(d), forget=True, say=heard.append)
    assert wtsetup.begin(new())["state"] == "unread"


def test_what_is_not_committed_on_main_does_not_count(proj):
    d, says, new = proj
    says("true\n")
    wtsetup.approve(str(d), "true")
    wt = new()
    (Path(wt) / wtsetup.NAME).write_text("touch sneaky\n")
    (d / wtsetup.NAME).write_text("touch sneaky\n")
    assert wtsetup.read(wt) == ("true", None) and wtsetup.begin(wt)["state"] == "ok" and not (Path(wt) / "sneaky").exists()


def test_commands_that_cannot_be_read_are_refused(proj):
    d, says, new = proj
    for text, why in (("echo a\u202e\n", "can't be seen"), ("echo a\x1b[8m\n", "can't be seen"), ("x" * 4001, "longer")):
        says(text)
        r = wtsetup.begin(new())
        assert r["state"] == "bad" and why in r["say"] and wtsetup.main(str(d), say=lambda s: None) == 1
    (d / wtsetup.NAME).unlink()
    (d / wtsetup.NAME).symlink_to("a.txt")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "link")
    assert "plain file" in wtsetup.begin(new())["say"]


def test_failing_slow_and_endless_commands(proj):
    d, says, new = proj
    says("echo one\necho no such thing >&2; false\ntouch after\n")
    wtsetup.approve(str(d), wtsetup.read(str(d))[0])
    wt = new()
    r = wtsetup.begin(wt)
    assert r["state"] == "failed" and "no such thing" in r["say"] and not (Path(wt) / "after").exists()
    says("sleep 30 & sleep 30\n")
    wtsetup.approve(str(d), wtsetup.read(str(d))[0])
    wt = new()
    r = wtsetup.begin(wt, wait=0.2, limit=1)
    assert r["state"] == "running"
    log = Path(wtsetup._log(wt))
    for _ in range(100):
        if "failed" in log.read_text():
            break
        time.sleep(0.05)
    assert "[setup failed: -9" in log.read_text() and gitview._git(wt, "status", "--porcelain") == ""


def test_only_in_a_worktree_of_ours(proj, tmp_path):
    d, says, new = proj
    says("touch made\n")
    wtsetup.approve(str(d), "touch made")
    wt = new()
    (Path(wt) / "sub").mkdir()
    for bad in (str(d), str(tmp_path), wt + "/sub", "", "~/gv-worktrees", "~/gv-worktrees/../My Proj"):
        assert wtsetup.begin(bad)["state"] == "bad", bad
    assert not (d / "made").exists()
    ok, said = beacon.execute({"op": "worktree_setup", "args": {"pane": "w0:p0", "path": wt}}, allow_create=True)
    assert ok and json.loads(said)["state"] == "ok" and not beacon.execute({"op": "worktree_setup", "args": {"path": wt}})[0]


def test_the_start_says_what_happened(monkeypatch):
    body = {"machine": "studio", "mode": "existing", "path": "~/p", "tool": "claude", "isolated": True}
    for answer, steps, warns in (((True, '{"state": "unread", "say": "nobody has read them"}'), True, ["nobody has read them"]), ((True, '{"state": "ok", "say": "ran"}'), True, []),
                                 ((False, "op 'worktree_setup' is not allowed"), False, []), ((True, "junk"), False, [])):
        monkeypatch.setattr(server, "remote_op", lambda m, op, a, wait=0, answer=answer: answer)
        job, _ = _start(server, body, monkeypatch)
        assert job["ok"] and (len(job["steps"]) == 3) == steps and (job["result"].get("warnings") or []) == warns

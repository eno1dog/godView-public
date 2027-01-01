"""Which repositories a session works in, and a diff that shows every file."""
import subprocess

import pytest

import gitview
import server
import transcripts

HOME = "/Users/me"
SHOP, SITE, INNER = HOME + "/My Code/shop", HOME + "/My Code/site", HOME + "/My Code/shop/vendored"
ALL = [SHOP, SITE, INNER, HOME + "/test"]


def chat(*tools):
    return [{"role": "assistant", "items": [{"t": "tool", "name": n, "summary": s, **(m[0] if m else {})} for n, s, *m in tools]}]


def top(cwd, *tools):
    w = gitview.worked_in(ALL, cwd, chat(*tools))
    return sorted(w, key=lambda t: -w[t])


def test_a_session_started_at_home_is_found_by_the_files_it_edits():
    assert top(HOME, ("Edit", SHOP + "/a.py"), ("WebSearch", "x")) == [SHOP]


def test_edits_elsewhere_count_more_than_the_folder_it_started_in():
    assert top(SITE, ("Bash", "ls"), ("Edit", SHOP + "/a.py"), ("Bash", "git status")) == [SHOP, SITE]


@pytest.mark.parametrize("said", [f'cd "{SHOP}" && make', f"cd {SHOP.replace(' ', chr(92) + ' ')}; make", f'git -C "{SHOP}" log', "cd ~/My\\ Code/shop && ls",
                                  f'cat "{SHOP}/a.py"', f'cd "{HOME}/My Code"; cat shop/a.py', 'cd "My Code/shop/src" && ls'])
def test_shell_commands_say_where_they_work(said):
    assert top(HOME, ("Bash", said)) == [SHOP]


def test_words_that_only_look_like_a_repository_do_not_count():
    assert top(HOME, ("Bash", "run test now"), ("Bash", f"ls '{SHOP}2'"), ("Bash", "npm test")) == []


def test_a_repository_inside_another_is_the_one_that_is_meant():
    assert top(HOME, ("Edit", INNER + "/x.c")) == [INNER] and top(HOME, ("Bash", f'ls "{INNER}/x"')) == [INNER]


def test_codex_patches_and_its_working_folder():
    assert top(SITE, ("apply_patch", "*** Begin Patch *** Update File: src/a.py @@ -x +y")) == [SITE]
    assert top(HOME, ("exec_command", "make", {"dir": SHOP})) == [SHOP]
    call = {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": '{"cmd": "make", "workdir": "/w"}'}}
    assert transcripts._codex_items(call)[0][3] == {"t": "tool", "name": "exec_command", "summary": "make", "whole": True, "dir": "/w"}


def test_only_the_commits_of_the_checked_out_branch():
    cs = [{"h": "d", "p": ["b"], "r": ["other"]}, {"h": "c", "p": ["a"], "r": ["HEAD -> main"]}, {"h": "b", "p": ["a"], "r": []}, {"h": "a", "p": [], "r": []}]
    assert [c["h"] for c in gitview.own_commits(cs)] == ["c", "a"]


def test_the_hub_answers_for_a_session_on_another_computer(monkeypatch):
    def repo(path, dirty):
        return {"name": path.split("/")[-1], "path": path, "branch": "main", "dirty": dirty, "commits": [{"h": "a" * 40, "p": [], "t": 5, "a": "Ann", "r": ["HEAD -> main"], "s": "first"}]}
    monkeypatch.setitem(server.MACHINES, "box", {"t": 0, "data": {"panes": [{"pane_id": "w1:p1", "cwd": SITE}]}})
    monkeypatch.setitem(server.GIT_REMOTE, "box", {"t": 0, "repos": [repo(SITE, 0), repo(SHOP, 2)]})
    server.AGENT_REPOS.clear()
    st, r = server.agent_repos("box/w1:p1", chat=lambda q: (200, {"messages": chat(("Edit", SHOP + "/a.py"))}))
    assert st == 200 and [(x["name"], x["dirty"], x["here"], x["machine"]) for x in r["repos"]] == [("shop", 2, False, "box"), ("site", 0, True, "box")]
    assert r["repos"][0]["rows"] == [{"h": "a" * 40, "t": 5, "a": "Ann", "s": "first"}]
    server.AGENT_REPOS.clear()
    st, r = server.agent_repos("box/w1:p1", chat=lambda q: (404, {"error": "transcript not found yet"}))
    assert [x["name"] for x in r["repos"]] == ["site"] and r["read"] is False
    assert server.agent_repos("box/w9:p9")[0] == 404
    server.AGENT_REPOS.clear()


# ---------- the diff ----------
@pytest.fixture
def repo(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Ann", "-c", "user.email=ann@example.com", *a], check=True, capture_output=True)
    git("init", "-q")
    for n in ("a.txt", "b.txt"):
        (tmp_path / n).write_text("one\n")
    git("add", "-A"), git("commit", "-qm", "first")
    return tmp_path


def test_new_files_are_shown_with_their_lines_but_never_likely_keys(repo):
    (repo / "docs").mkdir()
    (repo / "docs" / "new.md").write_text("hello\nthere\n")
    (repo / ".env").write_text("KEY=abc123\n")
    (repo / "pic.bin").write_bytes(b"\0\1")
    t = gitview.worktree_diff(repo)
    assert "diff --git a/docs/new.md b/docs/new.md\nnew file mode" in t and "@@ -0,0 +1,2 @@\n+hello\n+there\n" in t
    assert "abc123" not in t and t.split("Untracked files")[1].split() [-2:] == [".env", "pic.bin"]


def test_one_long_file_never_hides_the_others(repo):
    (repo / "a.txt").write_text("line\n" * 30000)
    (repo / "b.txt").write_text("one\ntwo\n")
    t = gitview.worktree_diff(repo)
    assert len(t) <= 60000 and "+two" in t and "… cut: " in t and t.index("… cut: ") < t.index("+two")

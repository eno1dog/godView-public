import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import projects  # noqa: E402
from projects import ProjectError  # noqa: E402


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "Projects").mkdir(parents=True)
    return str(h)


class FakeHerdr:
    def __init__(self, existing=()):
        self.calls, self.existing, self.panes = [], list(existing), 0

    def __call__(self, *a):
        self.calls.append(a)
        if a[:2] == ("workspace", "create"):
            return {"result": {"workspace": {"workspace_id": "w9"}, "root_pane": {"pane_id": "w9:p1"}}}
        if a[:2] == ("agent", "list"):
            return {"result": {"agents": [{"name": n} for n in self.existing]}}
        if a[:2] == ("pane", "split"):
            self.panes += 1
            return {"result": {"pane": {"pane_id": f"w9:p{self.panes + 1}"}}}
        return {"result": {}}


HAVE = lambda x: "/usr/bin/" + x   # noqa: E731
GIT_ID = ["git", "-c", "user.name=T", "-c", "user.email=t@t"]


def run_with_identity(cmd, **kw):                                           # make `git commit` work without a global identity
    if cmd[:3] == ["git", "-C", cmd[2]] and "commit" in cmd:
        cmd = ["git", "-C", cmd[2], "-c", "user.name=T", "-c", "user.email=t@t"] + cmd[3:]
    if cmd[:3] == ["git", "-C", cmd[2]] and cmd[3:4] == ["config"]:
        return subprocess.CompletedProcess(cmd, 0, "set", "")
    return subprocess.run(cmd, **kw)


def test_folders_must_be_inside_home_and_not_hidden(home):
    for bad in ("/etc", "/", home, "~/../x", "~/.ssh/proj", "~/Library/x", "../../etc"):
        with pytest.raises(ProjectError):
            projects.resolve(bad.replace("~", home), home)
    assert projects.resolve("Projects/a", home) == os.path.join(home, "Projects", "a")
    assert projects.shown(os.path.join(home, "Projects"), home) == "~/Projects"


def test_names_urls_branches_and_tools_are_checked(home):
    base = {"parent": "Projects", "name": "ok name", "tool": "shell", "count": 0}
    assert projects.plan(base, home, HAVE)["path"].endswith("Projects/ok name")
    for bad in ("", ".hidden", "../x", "a/b", "x" * 70, "bad.", "semi;colon"):
        with pytest.raises(ProjectError):
            projects.plan(dict(base, name=bad), home, HAVE)
    for url in ("--upload-pack=evil", "ext::sh -c id", "file:///etc", "/local/path", "http://plain", "https://x y", "git@host:ok/repo.git;rm"):
        with pytest.raises(ProjectError):
            projects.plan(dict(base, mode="clone", clone_url=url), home, HAVE)
    ok = projects.plan(dict(base, mode="clone", clone_url="git@github.com:me/repo.git"), home, HAVE)
    assert ok["git"] == "clone"
    assert projects.plan(dict(base, mode="clone", clone_url="https://github.com/me/repo.git"), home, HAVE)["git"] == "clone"
    for key, val in (("branch", "bad branch"), ("branch", "a..b"), ("tool", "rm"), ("count", 9), ("count", "x"), ("gitignore", "evil"), ("model", "a b"), ("prompt", "x" * 4001)):
        with pytest.raises(ProjectError):
            projects.plan({**base, "git": "init", "tool": "claude", "count": 1, key: val}, home, HAVE)
    with pytest.raises(ProjectError, match="not installed"):
        projects.plan(dict(base, tool="claude", count=1), home, lambda x: None)


def test_never_overwrites_an_existing_folder(home):
    os.makedirs(os.path.join(home, "Projects", "taken"))
    with pytest.raises(ProjectError, match="already exists"):
        projects.plan({"parent": "Projects", "name": "taken"}, home, HAVE)


def test_creates_folder_git_files_first_commit_and_agents(home):
    h = FakeHerdr(existing=["demo-1"])
    r = projects.create({"parent": "Projects", "name": "demo", "git": "init", "branch": "main", "readme": True, "gitignore": "python", "agents_md": True, "claude_md": True,
                         "first_commit": True, "tool": "claude", "count": 3, "model": "sonnet", "prompt": "Read the README and propose a plan", "label": "Demo"},
                        home=home, herdr=h, which=HAVE, run=run_with_identity, sleep=lambda s: None)
    p = Path(r["path"])
    assert p == Path(home) / "Projects" / "demo" and (p / ".git").is_dir()
    assert {f.name for f in p.iterdir()} >= {"README.md", ".gitignore", "AGENTS.md", "CLAUDE.md", ".git"}
    assert "__pycache__/" in (p / ".gitignore").read_text()
    log = subprocess.run(["git", "-C", str(p), "log", "--format=%s"], capture_output=True, text=True).stdout.split()
    assert log == ["Initial", "commit"]
    starts = [c for c in h.calls if c[:2] == ("agent", "start")]
    assert [c[2] for c in starts] == ["demo-2", "demo-3", "demo-4"]                      # demo-1 was taken
    assert all(c[3:5] == ("--kind", "claude") and c[-2:] == ("--model", "sonnet") for c in starts)
    assert len([c for c in h.calls if c[:2] == ("pane", "split")]) == 2
    assert [c[3] for c in h.calls if c[:2] == ("agent", "prompt")] == ["Read the README and propose a plan"] * 3
    assert r["workspace"] == "w9" and len(r["agents"]) == 3 and any("first commit made" in n for n in r["notes"])


def test_shell_only_opens_a_workspace_and_starts_nothing(home):
    h = FakeHerdr()
    r = projects.create({"parent": "Projects", "name": "plain", "git": "none", "tool": "shell"}, home=home, herdr=h, which=HAVE, sleep=lambda s: None)
    assert Path(r["path"]).is_dir() and not (Path(r["path"]) / ".git").exists()
    assert [c[:2] for c in h.calls] == [("workspace", "list"), ("workspace", "create")] and r["agents"] == []


def test_existing_repo_is_left_alone_and_no_identity_means_no_commit(home):
    p = Path(home) / "Projects" / "old"
    p.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=p, check=True)
    (p / "README.md").write_text("mine\n")
    def run_no_identity(cmd, **kw):
        if cmd[:3] == ["git", "-C", str(p)] and cmd[3:4] == ["config"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        return subprocess.run(cmd, **kw)
    r = projects.create({"mode": "existing", "path": str(p), "git": "init", "readme": True, "first_commit": True, "tool": "shell"}, home=home, herdr=FakeHerdr(), which=HAVE, run=run_no_identity)
    assert (p / "README.md").read_text() == "mine\n"                                      # never overwritten
    assert any("already a git repository" in n for n in r["notes"]) and any("no first commit" in n for n in r["notes"])


def test_clone_uses_a_safe_command_and_reports_failure(home):
    seen = []

    def run(cmd, **kw):
        seen.append((cmd, kw.get("env", {}).get("GIT_TERMINAL_PROMPT")))
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: could not read Username")
    with pytest.raises(ProjectError, match="git clone failed"):
        projects.create({"mode": "clone", "parent": "Projects", "name": "c", "clone_url": "https://github.com/me/private.git", "tool": "shell"}, home=home, herdr=FakeHerdr(), which=HAVE, run=run)
    assert seen[0][0][:4] == ["git", "clone", "--quiet", "--"] and seen[0][1] == "0"       # `--` ends options; credentials are never prompted for


def test_list_dirs_hides_dotfolders_and_stays_in_home(home):
    for d in ("Projects/b", "Projects/a", "Projects/.git", "Projects/node_modules", "Library"):
        os.makedirs(os.path.join(home, d), exist_ok=True)
    r = projects.list_dirs(os.path.join(home, "Projects"), home)
    assert r["dirs"] == ["a", "b"] and r["path"] == "~/Projects" and r["parent"] == "~"
    top = projects.list_dirs("", home)
    assert top["path"] == "~" and top["parent"] is None and "Library" not in top["dirs"]
    for bad in ("/etc", os.path.join(home, "..")):
        with pytest.raises(ProjectError):
            projects.list_dirs(bad, home)


# ---------- Claude Code's trust question, and starting agents that wait for you ----------
import prompts  # noqa: E402

TRUST_SCREEN = """(base) user@host test % claude
────────────────────────────────────────────────────────────────────────────────
 Accessing workspace:
 /Users/user/Desktop/AI Projects/01_Agents-and-Swarms/test
 Quick safety check: Is this a project you created or one you trust? (Like your own code, a well-known open source
 project, or work from your team). If not, take a moment to review what's in this folder first.
 Claude Code'll be able to read, edit, and execute files here.
 Security guide
 ❯ No, exit
   Yes, I trust this folder
 Enter to confirm · Esc to cancel
"""


def test_the_trust_question_is_a_permission_prompt_with_safe_keys():
    pr = prompts.parse_prompt(TRUST_SCREEN, TRUST_SCREEN)
    assert pr["options"] == ["Reject", "Allow once"] and pr["selected"] == 0 and pr["axis"] == "v"
    assert pr["summary"][0].startswith("Claude Code asks whether to trust") and pr["summary"][1].endswith("/test")
    assert prompts.keys_for_choice(pr, "once") == (["down", "enter"], None)                      # move to "Yes", confirm
    assert prompts.keys_for_choice(pr, "reject") == (["enter"], None)                            # already on "No, exit"
    flipped = TRUST_SCREEN.replace("❯ No, exit\n   Yes", "  No, exit\n ❯ Yes")
    assert prompts.keys_for_choice(prompts.parse_prompt(flipped, flipped), "once") == (["enter"], None)
    assert prompts.parse_prompt("just a shell prompt\n$ ", "") is None
    assert prompts.parse_claude_trust(TRUST_SCREEN.split("Security guide")[0]) is None           # no options on screen: not a prompt we can answer


NEW_TRUST_SCREEN = """(base) user@host zz % claude
────────────────────────────────────────────────────────────────────────────────
 Trust this folder?
 /Users/user/Projects/zz-gv-e2e
 Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions
 ❯ No, exit
   Yes, I trust this folder
 enter to confirm · esc to cancel
"""


def test_the_new_trust_wording_is_answered_too():
    # Claude Code's wording changed in Dec 2026; new projects sat on this question until someone answered it
    pr = prompts.parse_claude_trust(NEW_TRUST_SCREEN)
    assert pr and pr["options"] == ["Reject", "Allow once"] and pr["selected"] == 0
    assert pr["summary"][1] == "/Users/user/Projects/zz-gv-e2e"
    assert prompts.keys_for_choice(pr, "once") == (["down", "enter"], None)


class BlockedClaude(FakeHerdr):
    """herdr whose `agent start` fails after the wait, because Claude Code is sitting on its trust question (as it did for you)."""
    def __init__(self, screens):
        super().__init__()
        self.screens, self.started = list(screens), []

    def __call__(self, *a):
        if a[:2] == ("agent", "start"):
            self.calls.append(a)
            self.started.append(a[2])
            self.existing.append(a[2])
            raise RuntimeError("herdr agent start failed: timed out waiting for the agent to be ready")
        if a[:2] == ("pane", "read"):
            self.calls.append(a)
            return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return super().__call__(*a)


def test_a_agent_waiting_on_a_question_is_started_once_and_does_not_fail_the_project(home):
    h = BlockedClaude([TRUST_SCREEN])
    r = projects.create({"parent": "Projects", "name": "t", "git": "none", "tool": "claude", "count": 1, "prompt": "hello"}, home=home, herdr=h, which=HAVE, sleep=lambda s: None)
    assert h.started == ["t-1"]                                                                # never typed a second time into the question
    assert Path(r["path"]).is_dir() and r["workspace"] == "w9"                                 # the project exists even though the agent is waiting
    assert r["agents"][0]["ready"] is False
    assert any("waiting for you" in w for w in r["warnings"]) and any("first prompt not sent" in w for w in r["warnings"])
    assert [c for c in h.calls if c[:2] == ("agent", "prompt")] == []                          # a prompt must not be typed into a trust question


def test_trust_option_answers_the_question_like_a_person_and_then_sends_the_prompt(home):
    h = BlockedClaude([TRUST_SCREEN])
    steps = []
    r = projects.create({"parent": "Projects", "name": "t2", "git": "none", "tool": "claude", "count": 1, "trust": True, "prompt": "plan it"}, home=home, herdr=h, which=HAVE,
                        sleep=lambda s: None, progress=steps.append)
    keys = [c for c in h.calls if c[:2] == ("pane", "send-keys")]
    assert keys == [("pane", "send-keys", "w9:p1", "down", "enter")]
    assert any("trusted the folder" in n for n in r["notes"]) and r["agents"][0]["ready"] is True
    assert [c[3] for c in h.calls if c[:2] == ("agent", "prompt")] == ["plan it"]
    assert steps[0] == "checked the request" and "opened a herdr workspace" in steps and any("trust" in s for s in steps)
    h2 = BlockedClaude(["plain shell, nothing to answer"])
    r2 = projects.create({"parent": "Projects", "name": "t3", "git": "none", "tool": "claude", "count": 1, "trust": True}, home=home, herdr=h2, which=HAVE, sleep=lambda s: None)
    assert [c for c in h2.calls if c[:2] == ("pane", "send-keys")] == [] and any("no trust question appeared" in n for n in r2["notes"])    # never presses keys blindly


WORKTREE_TRUST_SCREEN = """────────────────────────────────────────────────────────────────────────────────
 Trust this repository?
 /Users/user/Projects/app
 Opened from /Users/user/gv-worktrees/app-claude-1222-204202
 Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions
 ❯ No, exit
   Yes, I trust this repository
 enter to confirm · esc to cancel
"""


def test_the_worktree_trust_question_is_answered_too():
    # an isolated session (gv N in its own worktree): Claude Code asks about the main repository instead of the folder
    pr = prompts.parse_claude_trust(WORKTREE_TRUST_SCREEN)
    assert pr and pr["options"] == ["Reject", "Allow once"] and pr["selected"] == 0
    assert pr["summary"][1] == "/Users/user/Projects/app"
    assert prompts.keys_for_choice(pr, "once") == (["down", "enter"], None)


def test_the_first_prompt_waits_out_a_moment_of_blocked_after_the_trust_answer(home):
    class StillBlocked(BlockedClaude):
        def __init__(self, screens, blocked_for):
            super().__init__(screens)
            self.left = blocked_for

        def __call__(self, *a):
            if a[:2] == ("agent", "prompt"):
                self.calls.append(a)
                if self.left > 0:
                    self.left -= 1
                    raise RuntimeError('herdr agent prompt failed: {"error":{"code":"agent_blocked"}}')
                return {}
            return super().__call__(*a)
    h = StillBlocked([NEW_TRUST_SCREEN], blocked_for=2)
    r = projects.create({"parent": "Projects", "name": "t5", "git": "none", "tool": "claude", "count": 1, "trust": True, "prompt": "go"}, home=home, herdr=h, which=HAVE, sleep=lambda s: None)
    assert len([c for c in h.calls if c[:2] == ("agent", "prompt")]) == 3 and not any("first prompt not sent" in w for w in r["warnings"])
    h = StillBlocked([NEW_TRUST_SCREEN], blocked_for=99)
    r = projects.create({"parent": "Projects", "name": "t6", "git": "none", "tool": "claude", "count": 1, "trust": True, "prompt": "go"}, home=home, herdr=h, which=HAVE, sleep=lambda s: None)
    assert len([c for c in h.calls if c[:2] == ("agent", "prompt")]) == 8 and any("first prompt not sent" in w for w in r["warnings"])    # gives up, says so


def test_an_agent_that_never_started_is_tried_once_more_then_reported(home):
    class NeverStarts(FakeHerdr):
        def __call__(self, *a):
            if a[:2] == ("agent", "start"):
                self.calls.append(a)
                raise RuntimeError("the pane is not at a shell prompt")
            return super().__call__(*a)
    h = NeverStarts()
    r = projects.create({"parent": "Projects", "name": "t4", "git": "none", "tool": "codex", "count": 1}, home=home, herdr=h, which=HAVE, sleep=lambda s: None)
    assert len([c for c in h.calls if c[:2] == ("agent", "start")]) == 2 and r["agents"][0]["ready"] is False and r["warnings"]


# ---------- one more session in an existing workspace ----------
class FakeWs(FakeHerdr):
    """A herdr with one open workspace w4 ("weather") of two tabs; the tab on screen has two panes."""
    def __init__(self, cwd, existing=()):
        super().__init__(existing)
        self.cwd = cwd

    def __call__(self, *a):
        if a[:2] == ("workspace", "list"):
            self.calls.append(a)
            return {"result": {"workspaces": [{"workspace_id": "w4", "label": "weather", "active_tab_id": "w4:t2"}, {"workspace_id": "w5", "label": "other"}]}}
        if a[:2] == ("pane", "list"):
            self.calls.append(a)
            return {"result": {"panes": [{"pane_id": "w4:p1", "tab_id": "w4:t1", "workspace_id": "w4", "cwd": self.cwd},
                                         {"pane_id": "w4:p2", "tab_id": "w4:t2", "workspace_id": "w4", "cwd": self.cwd},
                                         {"pane_id": "w4:p3", "tab_id": "w4:t2", "workspace_id": "w4", "cwd": self.cwd}]}}
        if a[:2] == ("pane", "split"):
            self.calls.append(a)
            return {"result": {"pane": {"pane_id": "w4:p9"}}}
        return super().__call__(*a)


def test_add_session_splits_the_shown_tab_in_the_workspaces_own_folder(tmp_path):
    h = FakeWs(str(tmp_path), existing=["weather-4"])
    r = projects.add_session({"workspace": "w4", "tool": "claude", "model": "opus", "prompt": "hi", "path": "/etc"}, herdr=h, which=HAVE, sleep=lambda s: None)
    split = [c for c in h.calls if c[:2] == ("pane", "split")]
    assert split == [("pane", "split", "w4:p3", "--direction", "down", "--cwd", str(tmp_path), "--no-focus")]   # never the folder in the request
    starts = [c for c in h.calls if c[:2] == ("agent", "start")]
    assert len(starts) == 1 and starts[0][2] == "weather-5" and starts[0][-2:] == ("--model", "opus")             # weather-4 was taken
    assert ("agent", "prompt", "weather-5", "hi") in h.calls
    assert r["path"] == str(tmp_path) and r["workspace"] == "w4" and r["pane"] == "w4:p9"
    assert not [c for c in h.calls if c[:2] == ("workspace", "create")]


def test_add_session_shell_only_splits_and_bad_requests_are_refused(tmp_path):
    h = FakeWs(str(tmp_path))
    r = projects.add_session({"workspace": "w4", "tool": "shell", "prompt": "ignored"}, herdr=h, which=HAVE, sleep=lambda s: None)
    assert r["agents"] == [] and not [c for c in h.calls if c[:2] in (("agent", "start"), ("agent", "prompt"))]
    for bad in ({"workspace": "w9", "tool": "shell"}, {"workspace": "w4;rm", "tool": "shell"}, {"workspace": "", "tool": "shell"},
                {"workspace": "w4", "tool": "rm"}, {"workspace": "w4", "tool": "claude", "model": "a b"}):
        with pytest.raises(ProjectError):
            projects.add_session(bad, herdr=FakeWs(str(tmp_path)), which=HAVE, sleep=lambda s: None)
    with pytest.raises(ProjectError, match="not installed"):
        projects.add_session({"workspace": "w4", "tool": "codex"}, herdr=FakeWs(str(tmp_path)), which=lambda x: None)


def test_a_template_adds_its_files_and_the_first_commit_names_it(home):
    t = {"README.md": "# demo\n", "BACKLOG.md": "## Now\n", "notes/IDEAS.md": "ideas\n", ".gitignore": ".env\n", "CLAUDE.md": "@AGENTS.md\n"}
    r = projects.create({"parent": "Projects", "name": "tpl", "git": "init", "first_commit": True, "tool": "shell", "template_files": t,
                         "readme": True, "claude_md": True}, home=home, herdr=FakeHerdr(), which=HAVE, run=run_with_identity, sleep=lambda s: None)
    p = Path(r["path"])
    assert (p / "notes" / "IDEAS.md").read_text() == "ideas\n" and (p / "BACKLOG.md").read_text() == "## Now\n"
    assert (p / "CLAUDE.md").read_text() == "@AGENTS.md\n"                     # the template's copy, not the built-in one
    log = subprocess.run(["git", "-C", str(p), "log", "--format=%s"], capture_output=True, text=True).stdout.strip()
    assert log == "Start from the template"
    st = subprocess.run(["git", "-C", str(p), "status", "--short"], capture_output=True, text=True).stdout
    assert st == ""                                                               # everything is in the first commit


def test_a_template_can_only_add_files_inside_the_new_folder(home):
    for bad in ({"../escape.md": "x"}, {"/etc/x": "x"}, {".git/config": "x"}, {"a/../../b": "x"}, {"ok.md": 5},
                {"big.md": "x" * (65 * 1024)}, {f"f{i}.md": "x" for i in range(31)}):
        with pytest.raises(projects.ProjectError):
            projects.plan({"parent": "Projects", "name": "bad", "tool": "shell", "template_files": bad}, str(home), which=HAVE)


def test_existing_folders_never_get_template_files(home):
    p = Path(home) / "Projects" / "old"
    p.mkdir(parents=True)
    pl = projects.plan({"mode": "existing", "path": str(p), "tool": "shell", "template_files": {"BACKLOG.md": "x"}}, str(home), which=HAVE)
    assert pl["template"] == {}


def test_opencode_2_gets_the_chosen_model_through_a_standalone_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "opencode_takes_model_flag", lambda *a, **k: False)
    h = FakeWs(str(tmp_path))
    r = projects.add_session({"workspace": "w4", "tool": "opencode", "model": "horizon-gpu/gemma-4-31b"}, herdr=h, which=HAVE, sleep=lambda s: None)
    runs = [c for c in h.calls if c[:2] == ("pane", "run")]
    assert runs == [("pane", "run", "w4:p9", """export OPENCODE_CONFIG_CONTENT='{"model": "horizon-gpu/gemma-4-31b"}'""")]
    start = [c for c in h.calls if c[:2] == ("agent", "start")][0]
    assert start[-2:] == ("--", "--standalone") and h.calls.index(runs[0]) < h.calls.index(start)
    assert not [w for w in r.get("warnings", []) if "model" in w]


def test_opencode_without_a_model_starts_as_usual(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "opencode_takes_model_flag", lambda *a, **k: False)
    h = FakeWs(str(tmp_path))
    projects.add_session({"workspace": "w4", "tool": "opencode"}, herdr=h, which=HAVE, sleep=lambda s: None)
    assert not [c for c in h.calls if c[:2] == ("pane", "run")]
    assert "--standalone" not in [c for c in h.calls if c[:2] == ("agent", "start")][0]


def test_symlinks_cannot_escape_home_or_reach_hidden_folders(tmp_path, home):
    import os
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, os.path.join(home, "Projects", "escape"))
    with pytest.raises(ProjectError):
        projects.resolve("Projects/escape", home, must_exist=True)
    with pytest.raises(ProjectError):
        projects.resolve("Projects/escape/new", home)
    with pytest.raises(ProjectError):
        projects.list_dirs(os.path.join(home, "Projects", "escape"), home)
    secret = os.path.join(home, ".hidden")
    os.makedirs(secret)
    os.symlink(secret, os.path.join(home, "Projects", "peek"))
    with pytest.raises(ProjectError):
        projects.resolve("Projects/peek", home, must_exist=True)
    os.makedirs(os.path.join(home, "Projects", "real"))
    os.symlink(os.path.join(home, "Projects", "real"), os.path.join(home, "Projects", "alias"))
    assert projects.resolve("Projects/alias", home, must_exist=True) == os.path.join(home, "Projects", "alias")   # inside home is fine


def test_an_agent_can_open_in_the_home_folder_itself_but_it_never_becomes_a_project(home):
    for path in ("~", str(home)):
        pl = projects.plan({"mode": "existing", "path": path if path != "~" else str(home), "tool": "claude", "trust": True}, str(home), which=HAVE)
        assert pl["path"] == str(home) and pl["git"] == "none" and not pl["files"] and not pl["trust"]
    for more in ({"git": "init"}, {"readme": True}, {"agents_md": True}, {"gitignore": "python"}):
        with pytest.raises(ProjectError):
            projects.plan({"mode": "existing", "path": str(home), "tool": "claude", **more}, str(home), which=HAVE)
    with pytest.raises(ProjectError):
        projects.plan({"mode": "existing", "path": os.path.dirname(str(home)), "tool": "claude"}, str(home), which=HAVE)
    before = sorted(os.listdir(home))
    projects.create({"mode": "existing", "path": str(home), "tool": "codex", "count": 1}, home=str(home), herdr=FakeHerdr(), which=HAVE, sleep=lambda s: None)
    assert sorted(os.listdir(home)) == before

"""godctl init and the installed commands."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import setup_here

ROOT = Path(__file__).resolve().parent.parent


def test_missing_git_stops_before_anything_is_made(monkeypatch):
    lines = []
    assert setup_here.run(out=lines.append, which=lambda n: None) == 1
    assert "MISSING  git" in lines[1] and "Install what is missing" in lines[-1]


def test_init_creates_private_keys_in_the_data_folder_and_prints_the_next_steps(tmp_path):
    code = tmp_path / "code"                                                 # a clean copy: this folder may have keys of its own
    code.mkdir()
    for f in [*ROOT.glob("*.py"), *ROOT.glob("*.example.json"), ROOT / "godctl", ROOT / "MANAGER.md"]:
        shutil.copy(f, code)
    env = dict(os.environ, GODVIEW_DATA=str(tmp_path / "data"), HOME=str(tmp_path))
    for _ in range(2):                                                       # running it again keeps the same keys
        r = subprocess.run([sys.executable, str(code / "godctl"), "init", "--port", "9911"], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        key = (tmp_path / "data" / "agent.key").read_text()
    assert (tmp_path / "data" / "agent.key").stat().st_mode & 0o077 == 0 and (tmp_path / "data" / "beacon.key").exists()
    assert (tmp_path / "data" / "agent.key").read_text() == key and key.strip() not in r.stdout
    assert "--port 9911" in r.stdout and "no password" in r.stdout


def test_every_file_the_hub_serves_is_in_the_package():
    import fnmatch
    import re
    toml = (ROOT / "pyproject.toml").read_text()
    globs = re.findall(r'"([^"]+)"', toml.split("godview_app = [")[1].split("]")[0])
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("godctl_pkg", str(ROOT / "godctl"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    for f in {f for files in mod.BUNDLES.values() for f in files if not (ROOT / f).is_dir()}:
        assert (f.endswith(".py") and "/" not in f) or any(fnmatch.fnmatch(f, g) for g in globs), f


def test_what_to_do_now_starts_with_the_setup(monkeypatch):
    import server
    monkeypatch.setattr(server, "data_problem", lambda: "")
    monkeypatch.setattr(server, "load_agent_key", lambda: "k")
    monkeypatch.setenv("GODVIEW_INSTALLED", "1")
    lines = []
    assert setup_here.run(out=lines.append, which=lambda n: None if n == "herdr" else "/bin/" + n) == 0
    said = "\n".join(lines)
    assert "1. godctl setup" in said and "3. gv" in said and "not yet  herdr" in said
    assert "http://127.0.0.1:8787/godview" in said and "Never open the hub to the internet" in said


@pytest.fixture
def newcomer(tmp_path, monkeypatch):
    """A made-up home and no real programs: nothing here may touch the computer the tests run on."""
    import joining
    import service
    monkeypatch.setattr(joining, "find_hubs", lambda: [])                      # never the real network of whoever runs this
    monkeypatch.setenv("HOME", str(tmp_path)); monkeypatch.setenv("SHELL", "/bin/zsh"); monkeypatch.setenv("PATH", "/usr/bin:/bin")
    for k in ("ZDOTDIR", "GODVIEW_BIN"):
        monkeypatch.delenv(k, raising=False)
    did = []
    monkeypatch.setattr(service, "_run", lambda *c: did.append(c) or (0, ""))
    monkeypatch.setattr(service, "our_hub", lambda *a: None)
    monkeypatch.setattr(service, "answers", lambda *a: False)
    monkeypatch.setattr(service, "install_hub", lambda **k: did.append(("hub", k)) or {"open": "http://x", "removed": True})
    monkeypatch.setattr(setup_here.shutil, "which", lambda n: None)
    monkeypatch.setattr(setup_here, "get_herdr", lambda: did.append(("get herdr",)) or "/opt/h/herdr")
    monkeypatch.setattr(setup_here, "herdr_runs", lambda: ("get herdr",) in did)
    return tmp_path, did


def test_setup_says_what_it_will_do_before_the_first_yes_and_ends_with_one_line(newcomer, monkeypatch):
    import joining
    import service
    home, did = newcomer
    monkeypatch.setattr(service, "our_hub", lambda *a: 8787 if any(d[0] == "hub" for d in did) else None)
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.10")
    monkeypatch.setattr(joining, "open_hub", lambda out: None)
    said, asked = [], []
    assert setup_here.setup(ask=lambda q: asked.append(q) or "", out=said.append) == 0
    text = "\n".join(said)
    for fact in ("herdr", "herdr.dev", "add-ons", "~/.zshrc", "starting now and at every login",
                 "godctl setup --undo", "no password", "any program", "control your agents"):
        assert fact in text.split("Do this now?")[0], fact
    assert sum(x.startswith("  ok      ") for x in said) == 4 and said[-1] == setup_here.ENDING
    assert len(asked) == 2 and "password" in asked[1] and "[y/N]" in asked[1]       # Tailscale alone, and no by default
    assert not any("projects" in q.lower() for q in asked)


def test_add_ons_are_part_of_the_first_yes(newcomer, monkeypatch):
    import doctor
    home, did = newcomer
    calls = []
    monkeypatch.setattr(doctor, "fix", lambda **k: calls.append(k) or 0)
    asked, said = [], []
    assert setup_here.setup(ask=lambda q: asked.append(q) or "", out=said.append) == 0
    assert len(calls) == 1 and calls[0]["yes"] is True and calls[0]["quiet"] is True
    assert len(asked) == 1 and "  ok      add-ons for your coding tools" in said


def test_tailscale_is_a_second_question_that_can_open_the_hub_with_a_password(newcomer, monkeypatch):
    import joining
    import service
    home, did = newcomer
    monkeypatch.setattr(service, "our_hub", lambda *a: 8787)
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.10")
    opened = []
    monkeypatch.setattr(joining, "open_hub", lambda out: opened.append(1) or "100.64.0.10:8787")
    asked, said = [], []
    answers = iter(["", ""])
    assert setup_here.setup(ask=lambda q: asked.append(q) or next(answers), out=said.append) == 0
    assert len(asked) == 2 and not opened and said[-1] == setup_here.ENDING
    asked.clear(); said.clear(); answers = iter(["", "y"])
    assert setup_here.setup(ask=lambda q: asked.append(q) or next(answers), out=said.append) == 0
    assert len(asked) == 2 and opened == [1] and "Open at http://100.64.0.10:8787/godview" in said and said[-1] == setup_here.ENDING


def test_setup_asks_once_and_no_changes_nothing(newcomer):
    home, did = newcomer
    for answer in ("n", "what", EOFError):
        asked, said = [], []

        def ask(q):
            asked.append(q)
            if answer is EOFError:
                raise EOFError
            return answer
        assert setup_here.setup(ask=ask, out=said.append) == 1 and len(asked) == 1
        assert any("herdr" in x for x in said) and any("~/.zshrc" in x for x in said) and any("--undo" in x for x in said)      # what it will do is said before the question
    assert not did and not list(home.iterdir())


def test_setup_does_everything_and_undo_gives_the_file_back(newcomer):
    home, did = newcomer
    rc = home / ".zshrc"
    rc.write_text("alias ll='ls -l'\n\n\n")
    setup_here.add_to_shell(rc, "zsh", "/b", ROOT)
    assert setup_here.remove_from_shell(rc) and rc.read_text() == "alias ll='ls -l'\n\n\n"                       # to the last empty line
    rc.write_text("alias ll='ls -l'\n")
    assert setup_here.setup(ask=lambda q: "", out=lambda s: None) == 0
    assert ("get herdr",) in did and ("hub", {}) in did
    text = rc.read_text()
    assert text.startswith("alias ll='ls -l'\n") and "deploy/herdr-auto.zsh" in text and str(home / ".local/bin") in text
    assert setup_here.setup(yes=True, out=lambda s: None) == 0 and rc.read_text() == text                       # twice is the same as once
    assert setup_here.setup(undo=True, out=lambda s: None) == 0
    assert rc.read_text() == "alias ll='ls -l'\n" and ("hub", {"uninstall": True}) in did
    assert not [f for f in home.rglob("*herdr*") if f.is_file()]


def test_one_step_that_fails_does_not_stop_the_others(newcomer, monkeypatch):
    home, did = newcomer
    monkeypatch.setattr(setup_here, "get_herdr", lambda: None)
    said = []
    assert setup_here.setup(yes=True, out=said.append) == 1
    assert any("FAILED  herdr was not installed" in x for x in said) and ("hub", {}) in did and (home / ".zshrc").exists()


def test_a_herdr_started_by_hand_or_running_is_left_alone(newcomer):
    import service
    home, did = newcomer
    path, _ = service._herdr_file()
    path.parent.mkdir(parents=True)
    path.write_text("my own")
    assert "already" in service.keep_herdr("/opt/h/herdr", True) and not service.forget_herdr() and path.read_text() == "my own"
    path.unlink()
    service.keep_herdr("/opt/h/herdr", True)
    assert path.exists() and not any("bootstrap" in c or "--now" in c for c in did)                             # its agents live in the running one
    assert service.forget_herdr() and not path.exists()


def test_the_add_on_goes_where_each_shell_looks_and_only_once(tmp_path):
    f = setup_here.shell_file
    assert f(tmp_path, "/bin/bash", "linux")[0].name == ".bashrc" and f(tmp_path, "/bin/bash", "darwin")[0].name == ".bash_profile"
    (tmp_path / ".profile").write_text("")
    assert f(tmp_path, "/bin/bash", "darwin")[0].name == ".profile"                                             # a new .bash_profile would hide it
    assert f(tmp_path, "/usr/bin/fish", "linux") == (None, "fish")
    rc = tmp_path / ".bashrc"
    rc.write_text("source ~/.config/godview/herdr-auto.bash\n")
    setup_here.add_to_shell(rc, "bash", "/b", ROOT)
    assert rc.read_text().count("herdr-auto") == 1


@pytest.mark.parametrize("shell", ["zsh", "bash"])
def test_an_alias_does_not_break_a_new_window(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"no {shell} here")
    rc = tmp_path / f".{shell}rc"
    rc.write_text('alias claude="/x/claude"\n')
    setup_here.add_to_shell(rc, shell, "/b", ROOT)
    env = {"HOME": str(tmp_path), "ZDOTDIR": str(tmp_path), "PATH": "/usr/bin:/bin", "TERM": "dumb"}
    r = subprocess.run([shell, "-i", "-c", "type codex; echo fine"], env=env, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert "fine" in r.stdout and "function" in r.stdout, r.stderr
    assert "herdr-auto" not in r.stderr and "parse error" not in r.stderr, r.stderr


def test_gv_says_when_nothing_can_show_up():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("gvmod_setup", str(ROOT / "gv"))
    gv = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(gv)
    assert gv.no_herdr({"local_herdr": False, "machines": []})
    assert not gv.no_herdr({"local_herdr": True, "machines": []}) and not gv.no_herdr({})
    assert not gv.no_herdr({"local_herdr": False, "machines": [{"machine": "studio"}]})          # a hub alone on a server is fine
    assert gv.health({"local_name": "a", "local_herdr": False, "machines": []}, None, {"skip": [], "short": {}})[0][0] == "warn"


def test_setup_says_only_what_is_true_here(newcomer, monkeypatch):
    import service
    home, did = newcomer
    said = []
    monkeypatch.setattr(service, "our_hub", lambda *a: 8787)
    setup_here.setup(ask=lambda q: "n", out=said.append)
    assert setup_here.NO_PASSWORD not in said                       # a hub that runs already may have one
    said.clear()
    monkeypatch.setattr(service, "our_hub", lambda *a: None)
    monkeypatch.setattr(setup_here.shutil, "which", lambda n, **k: "/x/herdr" if n == "herdr" else None)
    monkeypatch.setenv("GODVIEW_BIN", "/home/me/my bin")
    setup_here.setup(ask=lambda q: "n", out=said.append)
    assert setup_here.NO_PASSWORD in said and "  herdr, which runs your agents (already installed)" in said
    assert said[-1] == "Nothing was changed. Later:  '/home/me/my bin/godctl' setup"       # this window doesn't know godctl yet


def test_the_end_says_why_this_window_does_not_know_gv(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GODVIEW_BIN", raising=False)

    def end(shell, system="darwin", known=False):
        monkeypatch.setenv("SHELL", shell)
        monkeypatch.setattr(setup_here, "KNOWN", known)
        said = []
        setup_here.ending(said.append, system=system)
        assert said[-1] == setup_here.ENDING
        return "\n".join(said)
    assert "doesn't know gv yet" in end("/bin/zsh") and "or type this here:  exec zsh\n" in end("/bin/zsh")
    assert "exec bash -l\n" in end("/bin/bash") and "exec bash\n" in end("/bin/bash", "linux")         # the file each one reads
    fish = end("/usr/bin/fish")
    assert "exec" not in fish and str(tmp_path / ".local" / "bin") in fish
    assert end("/bin/zsh", known=True) == setup_here.ENDING                                          # set up again: nothing to open

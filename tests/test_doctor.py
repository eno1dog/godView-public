"""godctl doctor: says what is wrong in plain words, changes nothing without a yes, and can take it back."""
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import claude_status  # noqa: E402
import doctor  # noqa: E402

LIMITS = {"five_hour": {"used_percentage": 40, "resets_at": 2_000_000_000}, "seven_day": {"used_percentage": 9, "resets_at": 2_000_000_000}}
installed = doctor.installed                                  # before conftest puts another in its place


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A computer with Claude, Codex and Antigravity, whose herdr remembers which add-ons it put in."""
    monkeypatch.setattr(doctor, "installed", installed)
    has = {"claude": "current (v10)", "codex": "not installed", "antigravity-cli": "needs repair (v2)", "gemini": "not installed"}
    did = []

    def herdr(*a, **k):
        did.append(a)
        if a[:2] == ("integration", "status"):
            return True, "\n".join(f"{n}: {s} (/home/me/x)" for n, s in has.items()) + "\nletta (experimental): not installed (/home/me/y)"
        if a[0] == "integration":
            has[a[2]] = "current (v10)" if a[1] == "install" else "not installed"
        return True, "herdr 0.9.5" if a[0] == "--version" else ""
    which = lambda n: "/bin/" + n if n in ("claude", "codex", "agy", "herdr") else None      # noqa: E731
    return type("PC", (), {"home": str(tmp_path), "has": has, "did": did, "kw": {"home": str(tmp_path), "which": which, "herdr": herdr}})


def test_it_looks_without_touching_anything(pc):
    out = []
    rows = doctor.look(**pc.kw, hub=lambda: (doctor.OK, "the hub runs", ""), tailscale=lambda: None)
    assert doctor.say(rows, out.append) == 0 and not list(Path(pc.home).iterdir()) and not any(a[1:2] in (("install",), ("uninstall",)) for a in pc.did)
    text = "\n".join(out)
    assert "Codex, Antigravity" in text and "godctl doctor --fix" in text and "herdr 0.9.5 runs" in text and "Everything needed is in place" in text
    bare = doctor.look(home=pc.home, which=lambda n: None, herdr=lambda *a, **k: (False, ""))
    assert [r[0] for r in bare] == [doctor.BAD, doctor.BAD] and all(r[2] for r in bare) and doctor.say(bare, out.append) == 1


def test_a_no_changes_nothing(pc):
    assert doctor.fix(**pc.kw, ask=lambda q: "n", out=lambda s: None) is None
    assert not list(Path(pc.home).iterdir()) and pc.has["codex"] == "not installed"


def test_fix_keeps_your_own_status_line_and_undo_gives_everything_back(pc, monkeypatch, capfd):
    home = Path(pc.home)
    mine = {"model": "opus", "statusLine": {"type": "command", "command": "read x; echo mine", "padding": 0}}
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text(json.dumps(mine))
    assert doctor.fix(**pc.kw, ask=lambda q: "", out=lambda s: None) == 0
    now = json.loads((home / ".claude/settings.json").read_text())
    assert "claude_status.py" in now["statusLine"]["command"] and now["model"] == "opus" and now["statusLine"]["padding"] == 0
    assert pc.has["codex"].startswith("current") and pc.has["antigravity-cli"].startswith("current")
    assert doctor.fix(**pc.kw, ask=lambda q: "", out=lambda s: None) is None                      # nothing left to do
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"rate_limits": LIMITS})))
    assert claude_status.main(pc.home) == 0 and capfd.readouterr().out == "mine\n" and doctor.limits_kept(pc.home)
    assert doctor.undo(home=pc.home, herdr=pc.kw["herdr"], out=lambda s: None)
    assert json.loads((home / ".claude/settings.json").read_text()) == mine
    assert pc.has["codex"] == "not installed" and pc.has["antigravity-cli"].startswith("current")      # that one was there before
    assert not doctor.undo(home=pc.home, herdr=pc.kw["herdr"], out=lambda s: None)


def test_settings_it_cannot_read_are_left_alone(pc):
    f = Path(pc.home, ".claude/settings.json")
    f.parent.mkdir()
    f.write_text("{ // mine\n}")
    assert doctor.fix(**pc.kw, yes=True, out=lambda s: None) == 1 and f.read_text() == "{ // mine\n}"


def test_fix_quiet_does_the_work_without_its_own_question_or_step_lines(pc):
    said = []
    assert doctor.fix(**pc.kw, yes=True, quiet=True, out=said.append) == 0
    assert pc.has["codex"].startswith("current") and pc.has["antigravity-cli"].startswith("current") and said == []


def test_the_status_line_without_one_of_your_own(tmp_path, monkeypatch, capsys):
    for raw, want in ((json.dumps({"model": {"display_name": "Opus"}, "context_window": {"used_percentage": 12.4}}), "Opus · ctx: 12%\n"), ("not json", "\n"), ("[]", "\n")):
        monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
        assert claude_status.main(str(tmp_path)) == 0 and capsys.readouterr().out == want
    f = tmp_path / "l.json"
    assert claude_status.keep({"rate_limits": LIMITS}, str(f)) and claude_status.keep({"rate_limits": {"five_hour": {"used_percentage": 50}}}, str(f))
    assert json.loads(f.read_text())["rate_limits"] == {"five_hour": {"used_percentage": 50}, "seven_day": LIMITS["seven_day"]}
    assert not any(claude_status.keep(x, str(f)) for x in ({}, [], {"rate_limits": None}, {"rate_limits": {"other": {}}}))

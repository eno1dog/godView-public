"""roles.json: which computers only relay models and which folders are protected. A mistake in it never drops a protection quietly."""
import json
from pathlib import Path

import pytest

import server
import starts

ROOT = Path(__file__).resolve().parent.parent


def load(tmp_path, text):
    f = tmp_path / "roles.json"
    f.write_text(text if isinstance(text, str) else json.dumps(text))
    starts.load_roles(f)


def test_without_a_file_only_god_views_own_folder_is_protected(tmp_path):
    starts.load_roles(tmp_path / "none.json")
    assert starts.RELAY_MACHINES == () and starts.is_protected("/x/godView/sub") and not starts.is_protected("/x/my-dashboard")


def test_the_file_adds_relays_and_protected_folders(tmp_path):
    load(tmp_path, {"relay_machines": ["gpu-box"], "protected_names": ["My-Dashboard"]})
    assert starts.RELAY_MACHINES == ("gpu-box",) and starts.is_protected("~/code/my-dashboard/src") and starts.is_protected("/x/godview")
    assert "gpu-box" in starts.relay_why("gpu-box")
    starts.load_roles(ROOT / "roles.example.json")                       # the shipped example is valid


@pytest.mark.parametrize("bad", ["{", "[]", {"relay_machine": ["x"]}, {"protected_names": "x"}, {"protected_names": [""]},
                                 {"protected_names": ["/a/b"]}, {"relay_machines": [1]}])
def test_a_mistake_is_an_error_and_keeps_what_was_there(tmp_path, bad):
    load(tmp_path, {"relay_machines": ["gpu-box"], "protected_names": ["dash"]})
    with pytest.raises(ValueError):
        load(tmp_path, bad)
    assert starts.RELAY_MACHINES == ("gpu-box",) and starts.is_protected("/x/dash")


def test_the_hub_does_not_start_with_a_broken_roles_file(tmp_path, monkeypatch):
    (tmp_path / "roles.json").write_text("{oops")
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server.auth, "load_record", lambda *a: None)
    monkeypatch.setattr(server.auth, "sessions_path", lambda: tmp_path / "sessions.json")
    monkeypatch.setattr(server, "instance_lock", lambda port: pytest.fail("must stop before this"))
    monkeypatch.setattr("sys.argv", ["server.py", "--port", "1"])
    for g in ("AUTH_ON", "AUTH_RECORD", "LOCAL_TRUSTED", "SESSIONS"):
        monkeypatch.setattr(server, g, getattr(server, g))
    with pytest.raises(SystemExit) as e:
        server.main()
    assert "roles.json" in str(e.value)


def test_starting_work_on_a_relay_is_refused_with_the_configured_name(tmp_path):
    load(tmp_path, {"relay_machines": ["gpu-box"]})
    ok, why = server.session_worktree("gpu-box", "x", "x")
    assert not ok and why == "gpu-box only relays models to your other computers; no work is started there"


def test_your_name_and_branch_prefix_come_from_the_file(tmp_path, monkeypatch):
    for g in ("PERSON", "BRANCH_PREFIX"):
        monkeypatch.setattr(starts, g, getattr(starts, g))
    load(tmp_path, {"person": "sam", "branch_prefix": "robo"})
    assert starts.PERSON == "sam" and starts.branch_name(0).startswith("robo/")
    for bad in ({"person": "a b"}, {"person": ""}, {"branch_prefix": "Robo/x"}, {"branch_prefix": 3}):
        with pytest.raises(ValueError):
            load(tmp_path, bad)
    assert starts.BRANCH_PREFIX == "robo"


def test_saved_prefixes_count_as_agent_branches(tmp_path, monkeypatch):
    import gitview
    f = tmp_path / "prefixes"
    f.write_text("robo\nBad/one\n")
    monkeypatch.setattr(gitview, "PREFIX_FILE", str(f))
    monkeypatch.setattr(gitview, "PREFIXES", gitview.PREFIXES)
    monkeypatch.setattr(gitview, "AGENT_BRANCH", gitview.AGENT_BRANCH)
    gitview.know_prefixes("helper")
    assert all(gitview.AGENT_BRANCH.match(b) for b in ("robo/x", "helper/x", "assistant/x", "gv/x", "self-review/x")) and not gitview.AGENT_BRANCH.match("main/x")
    assert "refs" not in gitview.PREFIXES and "Bad/one" not in gitview.PREFIXES


def test_the_assistants_tools_name_the_person_when_one_is_set(tmp_path, monkeypatch):
    import godsimple
    (tmp_path / "person").write_text("Sam\n")
    monkeypatch.delenv("GODVIEW_PERSON", raising=False)
    assert godsimple.person_name(tmp_path / "person") == "Sam" and godsimple.person_name(tmp_path / "none") is None
    monkeypatch.setattr(godsimple, "PERSON", "Sam")
    close = next(t for t in godsimple.tool_schemas() if t["name"] == "close")["description"]
    assert "Only when Sam asks" in close and "the user" not in close

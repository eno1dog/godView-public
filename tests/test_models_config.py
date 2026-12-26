"""models.json: which provider and model new OpenCode agents start on. Without it: OpenCode's own default, nothing checked."""
import json
import subprocess
from pathlib import Path

import pytest

import server
import spinup

ROOT = Path(__file__).resolve().parent.parent
MINE = {"provider": "lab", "default_model": "m1", "label": "Lab", "note": "Connect to the VPN first.", "check_url": "https://llm.example.edu/v1/models",
        "fallback_models": ["m1", "m2"]}


def load(tmp_path, d):
    f = tmp_path / "models.json"
    f.write_text(d if isinstance(d, str) else json.dumps(d))
    spinup.load_config(f)


@pytest.fixture
def herdr(monkeypatch):
    calls = []

    def fake(*a):
        calls.append(a)
        return {"result": {"agents": [], "workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "w1:p1"}}}
    monkeypatch.setattr(spinup, "herdr", fake)
    monkeypatch.setattr(spinup.time, "sleep", lambda s: None)
    return calls


def test_without_a_file_agents_start_on_opencodes_own_default(tmp_path, monkeypatch, herdr):
    spinup.load_config(tmp_path / "none.json")
    monkeypatch.setattr(spinup.urllib.request, "urlopen", lambda *a, **k: pytest.fail("nothing to check"))
    r = spinup.spinup(str(tmp_path), 1)
    assert herdr[-1][:2] == ("agent", "start") and "-m" not in herdr[-1] and "default" in r["model"]


def test_without_a_provider_any_model_in_opencodes_config_can_be_chosen_by_full_name(tmp_path, monkeypatch, herdr):
    spinup.load_config(tmp_path / "none.json")
    oc = tmp_path / "opencode.json"
    oc.write_text(json.dumps({"provider": {"a": {"models": {"x": {}}, "options": {"apiKey": "secret"}}, "b": {"models": {"y": {}}}, "c": {}}}))
    monkeypatch.setattr(spinup, "CONFIG", str(oc))
    assert spinup.models() == ["a/x", "b/y"]
    spinup.spinup(str(tmp_path), 1, "b/y")
    assert herdr[-1][-2:] == ("-m", "b/y")
    with pytest.raises(spinup.SpinupError):
        spinup.spinup(str(tmp_path), 1, "b/z")


def test_a_configured_provider_is_used_checked_and_named(tmp_path, monkeypatch, herdr):
    load(tmp_path, MINE)
    asked = []
    monkeypatch.setattr(spinup.urllib.request, "urlopen", lambda url, timeout: asked.append(url))
    assert spinup.spinup(str(tmp_path), 1)["model"] == "lab/m1"
    assert herdr[-1][-3:] == ("--", "-m", "lab/m1") and asked == [MINE["check_url"]]
    monkeypatch.setattr(spinup, "service_reachable", lambda *a: False)
    with pytest.raises(spinup.SpinupError) as e:
        spinup.spinup(str(tmp_path), 1)
    assert str(e.value) == "llm.example.edu is not reachable. Connect to the VPN first."


@pytest.mark.parametrize("bad", ["{", "[]", {"providr": "x"}, {"provider": 1}, {"fallback_models": "m1"}, {"check_url": "file:///etc/passwd"}])
def test_a_mistake_is_an_error_and_keeps_what_was_there(tmp_path, bad):
    load(tmp_path, MINE)
    with pytest.raises(ValueError):
        load(tmp_path, bad)
    assert (spinup.PROVIDER, spinup.DEFAULT_MODEL) == ("lab", "m1")


def test_the_shipped_example_is_valid():
    spinup.load_config(ROOT / "models.example.json")
    assert spinup.PROVIDER and spinup.CHECK_URL


def test_the_service_name_under_opencodes_input_box_is_not_output(monkeypatch):
    monkeypatch.setattr(spinup, "LABEL", "Lab")
    assert server.tail_lines("real output\n  ┃  GLM 5.3 Lab Service") == ["real output"]
    monkeypatch.setattr(spinup, "LABEL", "")
    assert len(server.tail_lines("real output\n  ┃  GLM 5.3 Lab Service")) == 2


def test_the_page_offers_opencodes_default_only_when_the_hub_has_none():
    src = (ROOT / "index.html").read_text()
    fn = src[src.index("function modelOptions(m)"):src.index("async function formNewProject()")]
    js = "const esc = x => x;" + fn + """
      console.log(modelOptions({models: ['a', 'b'], default: 'b'})); console.log(modelOptions({models: ['a'], default: ''}));"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out == ["<option >a</option><option selected>b</option>", "<option value=\"\" selected>OpenCode's default</option><option >a</option>"]

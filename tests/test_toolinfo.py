import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import toolinfo  # noqa: E402


CATALOG = {"models": [{"slug": "gpt-6-sol", "visibility": "list", "priority": 2}, {"slug": "gpt-6.3-astra", "visibility": "list", "priority": 1},
                      {"slug": "gpt-5.6-terra", "visibility": "hide", "priority": 9}, {"slug": "codex-auto-review", "visibility": "hide", "priority": 10}]}


def fake_run(cmd, **kw):
    if cmd == ["codex", "debug", "models"]:
        return subprocess.CompletedProcess(cmd, 0, json.dumps(CATALOG), "")
    assert cmd == ["opencode", "models"]
    return subprocess.CompletedProcess(cmd, 0, "horizon-gpu/glm-5.3\nhorizon-gpu/gptoss-120b\nmac-studio/gemma4:31b\nopencode/big-pickle\nnot a model line\n\n", "")


def test_each_tool_gets_its_own_models(tmp_path):
    cp = tmp_path / ".claude" / "projects" / "-x-proj"
    cp.mkdir(parents=True)
    (cp / "s.jsonl").write_text('{"message":{"model":"claude-opus-5-5"}}\n{"message":{"model":"claude-sonnet-5-5"}}\n{"message":{"model":"claude-sonnet-5-5"}}\n{"message":{"model":"<synthetic>"}}\n')
    cx = tmp_path / ".codex" / "sessions" / "2026" / "11" / "16"
    cx.mkdir(parents=True)
    (tmp_path / ".codex" / "config.toml").write_text('model = "gpt-5.6-terra"\nservice_tier = "priority"\n')
    (cx / "rollout-a.jsonl").write_text('{"type":"turn_context","payload":{"model":"gpt-6-luna"}}\n{"payload":{"model":"codex-auto-review"}}\n')
    oc = tmp_path / ".config" / "opencode"
    oc.mkdir(parents=True)
    (oc / "opencode.json").write_text(json.dumps({"model": "horizon-gpu/glm-5.3"}))
    (tmp_path / ".claude.json").write_text(json.dumps({"additionalModelOptionsCache": [{"value": "claude-opus-5-6", "disabled": False},
                                                                                       {"value": "cc-update-required-1", "disabled": True}]}))
    have = {"opencode", "claude", "codex"}
    d = toolinfo.detect(home=tmp_path, which=lambda b: "/bin/" + b if b in have else None, run=fake_run)
    assert [m["id"] for m in d["opencode"]["models"]] == ["horizon-gpu/glm-5.3", "horizon-gpu/gptoss-120b", "mac-studio/gemma4:31b", "opencode/big-pickle"]
    assert {m["group"] for m in d["opencode"]["models"]} == {"horizon-gpu", "mac-studio", "opencode"} and d["opencode"]["default"] == "horizon-gpu/glm-5.3"
    ids = [m["id"] for m in d["claude"]["models"]]
    assert ids[:4] == ["opus", "sonnet", "fable", "haiku"] and ids[4:8] == toolinfo.CLAUDE_CURRENT    # aliases, then every current model
    assert ids[8:] == ["claude-opus-5-6"]               # what this account is offered; models used are already listed; disabled ones aren't
    # Codex: its config, then its whole catalog best first (hidden ones after), then anything else its sessions used; never the review model
    assert [m["id"] for m in d["codex"]["models"]] == ["gpt-5.6-terra", "gpt-6.3-astra", "gpt-6-sol", "gpt-6-luna"] and d["codex"]["default"] == "gpt-5.6-terra"
    assert d["hermes"] == {"installed": False, "models": [], "default": None}


def test_a_tool_that_is_not_installed_offers_nothing_and_nothing_raises(tmp_path):
    d = toolinfo.detect(home=tmp_path, which=lambda b: None, run=fake_run)
    assert all(not v["installed"] and v["models"] == [] for v in d.values())
    boom = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))   # noqa: E731
    assert toolinfo.detect(home=tmp_path, which=lambda b: "/bin/x", run=boom)["opencode"]["models"] == []


def test_tools_pushed_by_a_reporter_are_bounded_and_validated():
    good = {t: {"installed": True, "models": [{"id": "a/b", "group": "g"}], "default": "a/b"} for t in toolinfo.BINARIES}
    assert toolinfo.clean(good)["opencode"]["models"][0]["id"] == "a/b"
    evil = {"opencode": {"installed": 1, "models": [{"id": "bad id; rm", "group": "x"}, {"id": "ok-model", "group": "y" * 300}] + [{"id": f"m{i}"} for i in range(500)], "default": "has space"}}
    c = toolinfo.clean(evil)
    assert [m["id"] for m in c["opencode"]["models"][:2]] == ["ok-model", "m0"] and len(c["opencode"]["models"]) == 199 and c["opencode"]["default"] is None
    assert len(c["opencode"]["models"][0]["group"]) == 50 and toolinfo.clean("nope") is None


def test_codex_catalog_falls_back_to_its_cached_copy(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "models_cache.json").write_text(json.dumps(CATALOG))
    assert toolinfo.codex_catalog(tmp_path, which=lambda b: None) == [("gpt-6.3-astra", True), ("gpt-6-sol", True), ("gpt-5.6-terra", False)]
    assert toolinfo.codex_catalog(tmp_path / "nowhere", which=lambda b: None) == []

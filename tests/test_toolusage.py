import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import toolusage  # noqa: E402


def line(**o):
    return json.dumps(o) + "\n"


def test_claude_sessions_are_summed_once_per_message_and_split_by_day_and_model(tmp_path):
    d = tmp_path / ".claude" / "projects" / "-Users-x-proj"
    d.mkdir(parents=True)
    u = lambda i, o, cr=0, cw=0: {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}   # noqa: E731
    (d / "s1.jsonl").write_text(
        line(type="user", message={"role": "user"}) +
        line(type="assistant", cwd="/Users/x/proj", timestamp="2026-11-10T15:00:00Z", message={"id": "m1", "model": "claude-opus-4-6", "usage": u(10, 5, 1000, 50)}) +
        line(type="assistant", cwd="/Users/x/proj", timestamp="2026-11-10T15:00:01Z", message={"id": "m1", "model": "claude-opus-4-6", "usage": u(10, 40, 1000, 50)}) +     # same message, streamed again
        line(type="assistant", cwd="/Users/x/proj", timestamp="2026-11-11T15:00:00Z", message={"id": "m2", "model": "claude-sonnet-4-5", "usage": u(100, 20)}) +
        "not json with \"usage\" in it\n")
    r = toolusage.summarize(tmp_path, now=1763300000)["claude"]            # mid November 2026
    t = r["totals"]
    assert (t["sessions"], t["input"], t["output"], t["cache_read"], t["cache_write"]) == (1, 110, 60, 1000, 50)
    assert [(x["d"], x["in"], x["out"], x["msgs"]) for x in r["days"]] == [("2026-11-10", 10, 40, 1), ("2026-11-11", 100, 20, 1)]
    assert {m["model"]: m["tokens"] for m in r["models"]} == {"claude-opus-4-6": 50, "claude-sonnet-4-5": 120}
    assert r["projects"] == [{"cwd": "/Users/x/proj", "tokens": 170}]


def test_codex_counts_plain_rollouts_and_reports_how_many_compressed_ones_were_skipped(tmp_path):
    d = tmp_path / ".codex" / "sessions" / "2026" / "11" / "10"
    d.mkdir(parents=True)
    tc = {"input_tokens": 1000, "cached_input_tokens": 600, "output_tokens": 50, "reasoning_output_tokens": 20}
    (d / "rollout-a.jsonl").write_text(line(type="turn_context", timestamp="2026-11-10T10:00:00Z", payload={"model": "gpt-5", "cwd": "/Users/x/p"}) +
                                       line(type="event_msg", timestamp="2026-11-10T10:00:05Z", payload={"type": "token_count", "info": {"total_token_usage": {**tc, "input_tokens": 500}}}) +
                                       line(type="event_msg", timestamp="2026-11-10T10:01:00Z", payload={"type": "token_count", "info": {"total_token_usage": tc}}))
    (d / "rollout-b.jsonl.zst").write_bytes(b"\x28\xb5\x2f\xfd")
    r = toolusage.summarize(tmp_path, now=1763300000)["codex"]
    assert r["skipped"] == 1 and r["totals"]["sessions"] == 1 and (r["totals"]["input"], r["totals"]["output"], r["totals"]["cache_read"], r["totals"]["reasoning"]) == (400, 50, 600, 20)
    assert r["models"] == [{"model": "gpt-5", "tokens": 450}]


def test_missing_or_broken_records_never_raise_and_unchanged_files_are_not_reread(tmp_path, monkeypatch):
    assert toolusage.summarize(tmp_path) == {}
    d = tmp_path / ".claude" / "projects" / "p"
    d.mkdir(parents=True)
    (d / "a.jsonl").write_bytes(b"\xff\xfe garbage \"usage\"\n")
    assert toolusage.summarize(tmp_path)["claude"]["totals"]["sessions"] == 1
    calls = []
    real = toolusage._claude_file
    monkeypatch.setattr(toolusage, "_claude_file", lambda p: calls.append(p) or real(p))
    toolusage._CACHE.clear()
    toolusage.summarize(tmp_path); toolusage.summarize(tmp_path)
    assert len([p for p in calls if tmp_path in p.parents]) == 1      # another test's thread may still be counting this computer's own files


def test_past_sessions_find_claude_and_plain_codex_sessions_with_titles_and_skip_running_ones(tmp_path):
    import os
    cd = tmp_path / ".claude" / "projects" / "-x"
    cd.mkdir(parents=True)
    a, b = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    (cd / f"{a}.jsonl").write_text(line(type="file-history-snapshot") + line(type="user", cwd="/Users/x/proj", message={"role": "user", "content": "<command-name>/clear</command-name>"}) +
                                   line(type="user", cwd="/Users/x/proj", message={"role": "user", "content": [{"type": "text", "text": "Fix   the parser\nplease"}]}))
    (cd / f"{b}.jsonl").write_text(line(type="user", cwd="/Users/x/other", message={"role": "user", "content": "second"}))
    xd = tmp_path / ".codex" / "sessions" / "2026" / "11" / "10"
    xd.mkdir(parents=True)
    c = "33333333-3333-4333-8333-333333333333"
    (xd / f"rollout-2026-11-10T10-00-00-{c}.jsonl").write_text(line(type="session_meta", payload={"id": c, "cwd": "/Users/x/cx"}) + line(type="event_msg", payload={"type": "user_message", "message": "write tests"}))
    (xd / "rollout-2026-11-10T10-00-00-44444444-4444-4444-8444-444444444444.jsonl.zst").write_bytes(b"zst")
    now = 1763300000
    for f in list(cd.glob("*.jsonl")) + list(xd.glob("*.jsonl")):
        os.utime(f, (now - 7200, now - 7200))
    os.utime(cd / f"{b}.jsonl", (now - 10, now - 10))                      # touched seconds ago: probably running
    r = toolusage.past_sessions(home=tmp_path, now=now)
    got = {x["id"]: x for x in r}
    assert set(got) == {a, c} and got[a]["title"] == "Fix the parser please" and got[a]["cwd"] == "/Users/x/proj" and got[a]["tool"] == "claude"
    assert got[c]["tool"] == "codex" and got[c]["title"] == "write tests" and got[c]["cwd"] == "/Users/x/cx"
    assert [x["id"] for x in toolusage.past_sessions(exclude_ids=[a], home=tmp_path, now=now)] == [c]
    assert toolusage.past_sessions(home=tmp_path, now=now + 40 * 86400) == []                      # older than the window

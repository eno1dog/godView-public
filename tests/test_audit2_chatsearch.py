"""Regression tests for windowed, time-bounded transcript search."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import chatsearch  # noqa: E402

SID = "11111111-2222-4333-8444-555555555551"


def claude(text, i=1, role="assistant"):
    return {"type": role, "uuid": f"u{i}", "cwd": "/work/shop", "timestamp": "2026-12-01T10:00:01Z",
            "message": {"role": role, "id": f"m{i}", "content": [{"type": "text", "text": text}]}}


def write_home(tmp_path, rows):
    d = tmp_path / ".claude/projects/-work-shop"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{SID}.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return f


def test_a_word_across_a_window_boundary_is_found_once(tmp_path, monkeypatch):
    monkeypatch.setattr(chatsearch, "CHUNK", 64)
    f = write_home(tmp_path, [claude("nothing")])
    for pad in range(0, 121):
        row = claude("p" * pad + " needlex " + "s" * 50, 2)
        f.write_text("\n".join(json.dumps(r) for r in [claude("older"), row]) + "\n")
        hits, cut = chatsearch._in_file(f, "claude", ["needlex"], time.monotonic() + 10)
        assert not cut and len(hits) == 1, pad
        assert "needlex" in hits[0]["text"]
        assert 0 < hits[0]["to"] <= f.stat().st_size


def test_search_walks_back_through_many_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(chatsearch, "CHUNK", 64)
    rows = [claude("needle older", 1)] + [claude("padding " * 60, i) for i in (2, 3, 4)]
    write_home(tmp_path, rows)
    r = chatsearch.search("needle", tmp_path, "")
    assert not r["partial"] and [h["text"] for c in r["chats"] for h in c["hits"]] == ["needle older"]


def test_one_absurdly_long_record_is_skipped_not_read_into_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(chatsearch, "MAX_LINE", 1000)
    huge = claude("needle " + "x" * 2000, 2)
    write_home(tmp_path, [claude("needle good", 1), huge])
    hits, cut = chatsearch._in_file(next(tmp_path.rglob("*.jsonl")), "claude", ["needle"], time.monotonic() + 10)
    texts = [h["text"] for h in hits]
    assert not cut and texts == ["needle good"] and all("xxxx" not in t for t in texts)


def test_a_passed_deadline_cuts_the_file_scan_and_search_is_partial(tmp_path, monkeypatch):
    f = write_home(tmp_path, [claude("needle here")])
    assert chatsearch._in_file(f, "claude", ["needle"], time.monotonic() - 1) == ([], True)
    assert len(chatsearch._in_file(f, "claude", ["needle"], time.monotonic() + 10)[0]) == 1

    def cut(*a, **k):
        return [], True
    monkeypatch.setattr(chatsearch, "_in_file", cut)
    assert chatsearch.search("needle", tmp_path, "") == {"chats": [], "partial": True}

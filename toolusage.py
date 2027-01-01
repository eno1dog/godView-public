"""Token usage of Claude Code and Codex on this computer, read from their own session records. Standard library only, read-only.

Claude Code writes one JSON line per message under ~/.claude/projects/*/*.jsonl, with the model's token counts. Codex writes rollout files under
~/.codex/sessions; recent ones are compressed with zstd, which the standard library cannot read, so only uncompressed rollouts are counted (the
result says how many were skipped). Tokens = input + output (+ reasoning for Codex); cache reads and writes are reported separately.
Per-file results are cached by size and modification time, so a repeat scan only reads files that changed.
"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

DAYS = 30
MAX_FILES = 400
_CACHE = {}          # path -> ((mtime_ns, size), result)


def _day(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return None


def _new():
    return {"totals": {"sessions": 0, "input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}, "days": {}, "models": {}, "projects": {}, "skipped": 0}


def _claude_file(path):
    """{day: [in, out, cache_read, cache_write, msgs]}, {model: tokens}, cwd, tokens: one pass over a Claude Code session file."""
    msgs, cwd = {}, ""
    with open(path, "r", errors="ignore") as fh:
        for line in fh:
            if '"usage"' not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            m = o.get("message")
            u = m.get("usage") if isinstance(m, dict) else None
            if o.get("type") != "assistant" or not isinstance(u, dict):
                continue
            cwd = o.get("cwd") or cwd
            key = m.get("id") or o.get("uuid") or len(msgs)
            rec = (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0), int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0))
            prev = msgs.get(key)
            if not prev or sum(rec) >= sum(prev[0]):          # a streamed message repeats with growing counts: keep the largest
                msgs[key] = (rec, _day(o.get("timestamp")), m.get("model") or "")
    days, models, tot = {}, {}, [0, 0, 0, 0]
    for rec, day, model in msgs.values():
        for i in range(4):
            tot[i] += rec[i]
        if day:
            d = days.setdefault(day, [0, 0, 0, 0, 0])
            for i in range(4):
                d[i] += rec[i]
            d[4] += 1
        if model and not model.startswith("<"):
            models[model] = models.get(model, 0) + rec[0] + rec[1]
    return {"days": days, "models": models, "cwd": cwd, "tot": tot, "n": len(msgs)}


def _codex_file(path):
    last, model, cwd = None, "", ""
    with open(path, "r", errors="ignore") as fh:
        for line in fh:
            if '"token_count"' in line:
                try:
                    info = json.loads(line)["payload"]["info"]
                    if info and info.get("total_token_usage"):
                        last = (info["total_token_usage"], _day(json.loads(line).get("timestamp")))
                except (ValueError, KeyError, TypeError):
                    continue
            elif '"turn_context"' in line or '"session_meta"' in line:
                try:
                    p = json.loads(line).get("payload", {})
                    model = p.get("model") or model
                    cwd = p.get("cwd") or cwd
                except ValueError:
                    continue
    if not last:
        return None
    u, day = last
    rec = [int(u.get("input_tokens") or 0) - int(u.get("cached_input_tokens") or 0), int(u.get("output_tokens") or 0), int(u.get("cached_input_tokens") or 0), 0]
    reasoning = int(u.get("reasoning_output_tokens") or 0)
    return {"days": {day: rec + [1]} if day else {}, "models": {model: rec[0] + rec[1]} if model else {}, "cwd": cwd, "tot": rec, "n": 1, "reasoning": reasoning}


def _cached(path, fn):
    try:
        st = path.stat()
    except OSError:
        return None
    k = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(str(path))
    if hit and hit[0] == k:
        return hit[1]
    try:
        r = fn(path)
    except OSError:
        return None
    _CACHE[str(path)] = (k, r)
    return r


def _fold(out, r, cutoff_day):
    if not r:
        return
    t = out["totals"]
    t["sessions"] += 1
    t["input"] += r["tot"][0]
    t["output"] += r["tot"][1]
    t["cache_read"] += r["tot"][2]
    t["cache_write"] += r["tot"][3]
    t["reasoning"] += r.get("reasoning", 0)
    for day, v in r["days"].items():
        if day >= cutoff_day:
            d = out["days"].setdefault(day, [0, 0, 0, 0, 0])
            for i in range(5):
                d[i] += v[i]
    for m, n in r["models"].items():
        out["models"][m] = out["models"].get(m, 0) + n
    if r["cwd"]:
        out["projects"][r["cwd"]] = out["projects"].get(r["cwd"], 0) + r["tot"][0] + r["tot"][1]


def _finish(out):
    days = [{"d": d, "in": v[0], "out": v[1], "reason": 0, "cache": v[2] + v[3], "msgs": v[4]} for d, v in sorted(out["days"].items())]
    return {"totals": out["totals"], "days": days,
            "models": [{"model": m, "tokens": n} for m, n in sorted(out["models"].items(), key=lambda kv: -kv[1])[:8]],
            "projects": [{"cwd": c, "tokens": n} for c, n in sorted(out["projects"].items(), key=lambda kv: -kv[1])[:8]],
            "skipped": out["skipped"], "since": DAYS}


def _recent_files(root, pattern, cutoff_ts):
    try:
        fs = [(f.stat().st_mtime, f) for f in root.glob(pattern)]
    except OSError:
        return []
    return [f for t, f in sorted(fs, key=lambda x: -x[0])[:MAX_FILES]]


def summarize(home=None, now=None):
    """{"claude": {...}, "codex": {...}} for the tools that have records here. Never raises."""
    home = Path(home) if home else Path.home()
    now = now if now is not None else time.time()
    cutoff_day = datetime.fromtimestamp(now - DAYS * 86400).strftime("%Y-%m-%d")
    res = {}
    try:
        files = _recent_files(home / ".claude" / "projects", "*/*.jsonl", now)
        if files:
            out = _new()
            for f in files:
                _fold(out, _cached(f, _claude_file), cutoff_day)
            res["claude"] = _finish(out)
    except Exception:
        pass
    try:
        root = home / ".codex" / "sessions"
        plain = _recent_files(root, "*/*/*/rollout-*.jsonl", now)
        zst = len(list(root.glob("*/*/*/rollout-*.jsonl.zst"))) if root.is_dir() else 0
        if plain or zst:
            out = _new()
            out["skipped"] = zst
            for f in plain:
                _fold(out, _cached(f, _codex_file), cutoff_day)
            res["codex"] = _finish(out)
    except Exception:
        pass
    return res


# ---------- past sessions of Claude Code and Codex (so they can be resumed like OpenCode's) ----------
import re  # noqa: E402

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PAST_DAYS = 30


def _title(text):
    t = " ".join(str(text or "").split())
    if not t or t.startswith(("<", "Caveat:", "[Request interrupted")):
        return ""
    return t[:90]


def _head(path, want_codex=False, max_lines=400):
    """(id, cwd, title) from the start of a session file."""
    sid = cwd = title = ""
    try:
        with open(path, "r", errors="ignore") as fh:
            for i, line in enumerate(fh):
                if i > max_lines or (cwd and title and (sid or not want_codex)):
                    break
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(o, dict):
                    continue
                p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
                if want_codex:
                    if o.get("type") == "session_meta":
                        sid, cwd = p.get("id") or sid, p.get("cwd") or cwd
                    elif o.get("type") == "event_msg" and p.get("type") == "user_message" and not title:
                        title = _title(p.get("message"))
                else:
                    cwd = cwd or o.get("cwd") or ""
                    m = o.get("message")
                    if o.get("type") == "user" and isinstance(m, dict) and not title:
                        c = m.get("content")
                        title = _title(c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict)) if isinstance(c, list) else "")
    except OSError:
        pass
    return sid, cwd, title


def past_sessions(exclude_ids=(), home=None, now=None, limit=30, quiet_s=90):
    """Recent Claude Code and Codex sessions that are not running: [{id, title, cwd, updated (ms), tokens, model, tool}], newest first."""
    home = Path(home) if home else Path.home()
    now = now if now is not None else time.time()
    skip = {x for x in exclude_ids if x}
    out = []
    for tool, root, pat in (("claude", home / ".claude" / "projects", "*/*.jsonl"), ("codex", home / ".codex" / "sessions", "*/*/*/rollout-*.jsonl")):
        for f in _recent_files(root, pat, now)[:60]:
            try:
                mt = f.stat().st_mtime
            except OSError:
                continue
            if now - mt > PAST_DAYS * 86400 or now - mt < quiet_s:             # very recent files are most likely running right now
                continue
            sid, cwd, title = _head(f, want_codex=(tool == "codex"))
            if tool == "claude":
                sid = f.stem
            elif not UUID_RE.match(sid or ""):
                m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", f.name)
                sid = m.group(1) if m else ""
            if not UUID_RE.match(sid) or sid in skip or not cwd:
                continue
            out.append({"id": sid, "title": title or "(untitled)", "cwd": cwd, "updated": int(mt * 1000), "tokens": 0, "model": None, "tool": tool})
    import otherchats
    out += otherchats.past(skip, home, now, PAST_DAYS, quiet_s)
    out.sort(key=lambda x: -x["updated"])
    return out[:limit]

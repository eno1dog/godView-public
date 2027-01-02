"""Find words in what was said in any coding session on this computer: Claude Code, Codex and OpenCode, running or ended.

Reads the agents' own records each time, newest first: nothing is indexed, copied or changed. Only what you and the agent said counts,
never tool output, and secrets are masked as in the chat view. Standard library only."""
import json
import mmap
import re
import sqlite3
import time
from pathlib import Path

import opencode_scan
import toolusage
import transcripts

BUDGET_S = 11.0                                          # only the first search after a start comes near it
MOST_CHATS = 25
HITS = 3                                                 # shown per chat
AROUND = 90                                              # characters on each side of the first word
READ_MAX = 400_000_000
CHUNK = 4_000_000                                        # transcript memory is read a window at a time, never all at once
MAX_LINE = 4_000_000                                     # one absurd record is skipped instead of read into memory
FILES = (("claude", (".claude", "projects"), "*/*.jsonl"), ("codex", (".codex", "sessions"), "*/*/*/rollout-*.jsonl"))


def words_of(q):
    """What to look for: up to 6 words, or one phrase in quotes. They all have to be in the same message."""
    q = " ".join(str(q or "").split())[:200]
    if len(q) > 2 and q[0] in "\"“" and q[-1] in "\"”":
        return [q[1:-1].lower()] if q[1:-1].strip() else []
    return [w for w in dict.fromkeys(q.lower().split()) if w][:6]


def snippet(text, words):
    """The part of a message around the first word, on one line."""
    flat = " ".join(text.split())
    low = flat.lower()
    at = min((i for i in (low.find(w) for w in words) if i >= 0), default=0)
    a, b = max(0, at - AROUND), min(len(flat), at + AROUND + 60)
    if a:
        a = flat.find(" ", a, at) + 1 or a
    return ("…" if a else "") + flat[a:b].strip() + ("…" if b < len(flat) else "")


def _has(text, words):
    low = " ".join(text.split()).lower()
    return all(w in low for w in words)


def _after_lines(mm, size, pos, n=12):
    """Byte offset just after the nth line following `pos`, or the end of the file."""
    to = pos
    for _ in range(n):
        if to >= size:
            return size
        nxt = mm.find(b"\n", to + 1)
        if nxt < 0:
            return size
        to = nxt
    return min(to + 1, size)


def _in_file(path, tool, words, until=None):
    """The newest messages in one record that have all the words: ([{role, time, text, to}], cut).
    `to` is where to stop reading to see it with what came next. `cut` is True when the time budget ran out.
    Reads the file in windows from the end, so a big transcript never takes gigabytes of memory."""
    size = path.stat().st_size
    base = max(0, size - READ_MAX)
    if size == 0:
        return [], False
    if until is not None and time.monotonic() > until:
        return [], True
    key = max((w for phrase in words for w in phrase.split()), key=len)
    key = json.dumps(key, ensure_ascii=False)[1:-1].encode()
    parse, found, tries = transcripts.PARSERS[tool], [], 0
    chunk = max(CHUNK, len(key) + 1)
    with open(path, "rb") as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            pos = size
            while len(found) < HITS and tries < 3000:
                if until is not None and time.monotonic() > until:
                    return found, True
                wstart = max(base, pos - chunk)
                if wstart >= pos:
                    break
                low = mm[wstart:pos].lower()                 # a window only: same length, much faster than a case-insensitive search
                idx_end, moved = len(low), False
                while len(found) < HITS and tries < 3000:
                    if until is not None and time.monotonic() > until:
                        return found, True
                    idx = low.rfind(key, 0, idx_end)
                    if idx < 0:
                        break
                    at = wstart + idx
                    start = max(base, mm.rfind(b"\n", 0, at) + 1)
                    end = mm.find(b"\n", at)
                    end = size if end < 0 else end
                    tries += 1
                    rec = None
                    if end - start <= MAX_LINE:
                        try:
                            rec = json.loads(mm[start:end].decode("utf-8", "ignore"))
                        except ValueError:
                            rec = None
                    for _, role, tm, item in parse(rec) if isinstance(rec, dict) else []:
                        if role == "note":                     # the line between two answers: nobody said it
                            continue
                        if item.get("t") == "text" and _has(item["text"], words):
                            found.append({"role": role, "time": tm, "text": snippet(item["text"], words), "to": _after_lines(mm, size, end)})
                            break
                    if start <= wstart:
                        pos, moved = start, True
                        break
                    idx_end = start - wstart
                if len(found) >= HITS or tries >= 3000:
                    break
                if moved:
                    if pos <= base:
                        break
                    continue
                if wstart <= base:
                    break
                pos = max(base, min(wstart + len(key) - 1, pos - 1))
        finally:
            mm.close()
    return found, False


def _files(home):
    out = []
    for tool, root, pat in FILES:
        for f in home.joinpath(*root).glob(pat):
            try:
                out.append((f.stat().st_mtime, tool, f))
            except OSError:
                continue
    return sorted(out, key=lambda x: -x[0])


def _opencode(words, db, until):
    """The same for OpenCode's database, newest first."""
    likes = ["%" + re.sub(r"([\\%_])", r"\\\1", w).replace(" ", "%") + "%" for w in words]
    cond = lambda col: " and ".join([f"{col} like ? escape '\\'"] * len(likes))   # noqa: E731
    said = [(f"select session_id, time_created as t, 'user' as role, json_extract(data,'$.text') as text from session_message where type='user' and {cond('data')}"),
            (f"select session_id, time_created as t, 'assistant' as role, json_extract(data,'$.text') as text from session_part where type='text' and {cond('data')}"),
            (f"select p.session_id, p.time_created as t, json_extract(m.data,'$.role') as role, json_extract(p.data,'$.text') as text from part p join message m on m.id=p.message_id "
             f"where json_extract(p.data,'$.type')='text' and {cond('p.data')}")]
    chats, cut = {}, False
    con = opencode_scan._open(db)
    try:
        con.set_progress_handler(lambda: 1 if time.monotonic() > until else 0, 20000)
        for q in said:
            try:
                rows = con.execute(q + " order by t desc limit 400", likes).fetchall()
            except sqlite3.OperationalError as e:
                if "interrupt" in str(e):
                    cut = True
                    break
                continue                                 # a layout this version of OpenCode doesn't have
            for r in rows:
                if r["text"] and _has(r["text"], words) and not transcripts._skip_user_text(r["text"]):
                    c = chats.setdefault(r["session_id"], {"tool": "opencode", "session": r["session_id"], "hits": []})
                    c["hits"].append({"role": r["role"] if r["role"] == "user" else "assistant", "time": r["t"], "text": snippet(transcripts.redact(r["text"]), words), "to": r["t"] + 1})
        con.set_progress_handler(None, 0)                # names are quick to look up
        out = []
        for sid, c in chats.items():
            row = next(iter(opencode_scan._query(con, "select id,title,directory,parent_id,time_updated from {t} where id=?", (sid,))), None)
            if not row or row["parent_id"]:              # a helper's own talk with itself
                continue
            c["hits"] = sorted({(h["time"], h["text"]): h for h in c["hits"]}.values(), key=lambda h: -h["time"])[:HITS]
            out.append({**c, "title": row["title"] or "(untitled)", "cwd": row["directory"] or "", "updated": row["time_updated"] or 0})
        return out, cut
    finally:
        con.close()


def search(q, home=None, db=None, budget=BUDGET_S):
    """{"chats": [{tool, session, title, cwd, updated (ms), hits}], "partial": True if there wasn't time for everything}, newest chat first."""
    words = words_of(q)
    if not words or len("".join(words)) < 2:
        return {"chats": [], "partial": False}
    until, home, chats, partial = time.monotonic() + budget, Path(home) if home else Path.home(), [], False
    db = db if db is not None else opencode_scan.find_db()
    if db:
        try:
            chats, partial = _opencode(words, db, time.monotonic() + budget / 2)
        except sqlite3.Error:
            pass
    n = 0
    for mt, tool, f in _files(home):
        if n >= MOST_CHATS:
            break
        if time.monotonic() > until:
            partial = True
            break
        try:
            hits, cut = _in_file(f, tool, words, until)
        except (OSError, MemoryError, ValueError):
            continue
        if cut:
            partial = True
        if not hits:
            if cut:
                break
            continue
        sid, cwd, title = toolusage._head(f, want_codex=(tool == "codex"))
        if tool == "claude":
            sid = f.stem
        if not transcripts.SAFE_ID.match(sid or ""):
            if cut:
                break
            continue
        n += 1
        chats.append({"tool": tool, "session": sid, "title": title or "(untitled)", "cwd": cwd, "updated": int(mt * 1000), "hits": hits})
        if cut:
            break
    chats.sort(key=lambda c: -max(h["time"] or 0 for h in c["hits"]))
    return {"chats": chats[:MOST_CHATS], "partial": partial}

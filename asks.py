"""What Claude Code asks permission for, from Claude Code itself instead of from its screen. Standard library only.

ask_hook.py runs when Claude Code asks (its PermissionRequest hook) and writes the exact request in DIR. Claude shows its normal question at the
same time, and the first answer counts: so with the network gone, God View stopped or this file broken, the person just answers in the terminal.

Two modes, saved in FILE. "watch": the request is only compared with what was read from the screen (LOG), nothing is answered here.
"answer": Allow once and Reject, pressed in God View, go to Claude Code through the hook instead of through keys. Never by itself, never "always".
"""
import json
import os
import re
import secrets
import time
from pathlib import Path

MODES = ("watch", "answer")
WAIT_S = 600                                             # how long a hook stays for an answer; the question itself stays as long as it likes
KEEP_S = 7 * 86400
LOG_MAX = 400_000
ID_RE = re.compile(r"^[0-9]{10,14}-[0-9a-f]{12}$")
PANE_RE = re.compile(r"^[A-Za-z0-9:_-]{1,40}$")
WHAT = ("command", "file_path", "notebook_path", "url", "pattern", "query", "path")      # what a tool call is about, the first there is


def _home(home):
    return Path(home) if home else Path.home()


def folder(home=None):
    return _home(home) / ".local" / "state" / "godview" / "asks"


def settings_file(home=None):
    return _home(home) / ".config" / "godview" / "asks.json"


def mode(home=None):
    try:
        m = json.loads(settings_file(home).read_text())["mode"]
        return m if m in MODES else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write(path, d):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(d, f)
    os.replace(tmp, path)


# ---------- the hook's side
def begin(event, pane, home=None, now=None):
    """Write down one request. Returns its id, or None when it isn't one we follow."""
    if event.get("hook_event_name") != "PermissionRequest" or not PANE_RE.match(pane or "") or not isinstance(event.get("tool_name"), str):
        return None
    sid = str(event.get("session_id") or "")
    if not sid or os.path.basename(str(event.get("transcript_path") or "")) != sid + ".jsonl":
        return None                                          # not Claude Code: Devin runs Claude's hooks too, and would only ask once this one is done
    now = now or time.time()
    aid = f"{int(now * 1000)}-{secrets.token_hex(6)}"
    given = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    about = next((str(given[k]) for k in WHAT if given.get(k)), "")
    _write(folder(home) / f"{aid}.json", {"id": aid, "t": now, "pane": pane, "session": str(event.get("session_id") or ""), "tool": event["tool_name"][:80],
                                          "cwd": str(event.get("cwd") or ""), "about": about[:20000], "cut": len(about) > 20000, "pid": os.getppid()})
    return aid


def wait(aid, home=None, seconds=WAIT_S, sleep=time.sleep, clock=time.time, alive=None):
    """Stay until God View answers ("allow" or "deny"), or None: answered in the terminal, called off, or too late."""
    alive = alive or (lambda: os.getppid() != 1)
    ask, answer, end = folder(home) / f"{aid}.json", folder(home) / f"{aid}.answer", clock() + seconds
    try:
        while clock() < end and alive():
            taken = answer.with_suffix(".taken")
            try:
                os.rename(answer, taken)                 # from here on it can't be called back
                said = json.loads(taken.read_text()).get("behavior")
                return said if said in ("allow", "deny") else None
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError):
                return None
            if not ask.exists():
                return None
            sleep(0.25)
        return None
    finally:
        for f in (ask, answer):
            f.unlink(missing_ok=True)


def output(said):
    d = {"behavior": said, **({"message": "The user said no to this in God View."} if said == "deny" else {})}
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": d}})


# ---------- God View's side
def waiting(pane, home=None, now=None):
    """The requests of one pane that are written down, newest first."""
    out, now = [], now or time.time()
    try:
        files = [f for f in folder(home).iterdir() if f.suffix in (".json", ".taken", ".answer")]
    except OSError:
        return out
    for f in files:
        try:
            old = now - f.stat().st_mtime > WAIT_S + 60
            d = {} if old or f.suffix != ".json" else json.loads(f.read_text())
            if old:
                f.unlink(missing_ok=True)
            elif d.get("pane") == pane and ID_RE.match(str(d.get("id"))):
                out.append(d)
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(out, key=lambda d: d["t"], reverse=True)


def settle(pane, session, home=None, now=None):
    """This chat isn't asking any more: its hooks can go home. (Claude Code may leave them waiting after an answer in the terminal.)"""
    for a in waiting(pane, home, now):
        if session and a.get("session") == session and (now or time.time()) - a["t"] > 5:
            (folder(home) / f"{a['id']}.json").unlink(missing_ok=True)


def _bare(s):
    return re.sub(r"[\s│┃|…]+", "", str(s or ""))


def same(ask, pr):
    """Whether a request is the one read from the screen: some whole lines there are exactly what it is about."""
    about, cwd = str(ask.get("about") or ""), str(ask.get("cwd") or "")
    if not about or ask.get("cut"):
        return False
    want = {_bare(about)} | ({_bare(os.path.relpath(about, cwd))} if about.startswith("/") and cwd.startswith("/") and "\n" not in about else set())
    lines = [_bare(x) for x in (pr or {}).get("summary") or []][1:]                     # the first one is the question itself
    return any("".join(lines[i:j]) in want for i in range(len(lines)) for j in range(i + 1, len(lines) + 1))


def match(pane, pr, session, home=None, now=None):
    """The one request that is certainly the question on this pane's screen, or None. A background Claude started from the same
    terminal asks under the same pane, so it has to be the chat on the screen that asks, and for exactly what stands there."""
    if not pr or pr.get("agent") != "claude" or not session:
        return None
    hits = [a for a in waiting(pane, home, now) if a.get("session") == session and same(a, pr)]
    return hits[0] if len(hits) == 1 else None


def answer(ask, choice, home=None):
    """Hand Allow once or Reject to the waiting hook. True when it is there for it to take."""
    behavior = {"once": "allow", "reject": "deny"}.get(choice)
    file = folder(home) / f"{ask['id']}.json"
    if not behavior or not file.exists():
        return False
    _write(file.with_suffix(".answer"), {"behavior": behavior, "t": time.time()})
    return True


def call_back(ask, home=None):
    """Take an answer back that the hook hasn't taken. False: it has it, so nothing else may answer."""
    try:
        os.unlink(folder(home) / f"{ask['id']}.answer")
        return True
    except FileNotFoundError:
        return False


def through_hook(pane, pr, choice, read, session, home=None, sleep=time.sleep, tries=20):
    """Answer the question on this pane's screen through the hook. (True, said) when it is gone; (False, why) when the hook took the answer and
    the question still stands; None when the hook isn't there for it: then keys may answer."""
    if mode(home) != "answer" or choice not in ("once", "reject"):
        return None
    ask = match(pane, pr, session, home)
    if not ask or not answer(ask, choice, home):
        return None
    for i in range(tries):
        sleep(0.25)
        now = read()
        if not now or now.get("sig") != pr.get("sig"):
            call_back(ask, home)
            return True, "answered"
        if i == 7 and call_back(ask, home):              # two seconds and nobody took it: the hook is gone
            return None
    return False, "Claude Code has your answer, but the question is still on its screen. Look at its terminal."


# ---------- does the screen say the same? (the trial before anything is answered this way)
SEEN = {}
SEEN_DONE = {}                     # key -> when it was logged; a None in SEEN says it was


def compare(pane, pr, session, home=None, now=None):
    """Note once per question whether the hook had it too. Called with each question read from a Claude's screen."""
    if not pr or pr.get("agent") != "claude" or not {"Allow once", "Reject"} & set(pr.get("options") or []) or mode(home) is None:
        return None
    now, key = now or time.time(), (pane, pr.get("sig"))
    first = SEEN.setdefault(key, now)
    if first is None:
        return None
    asks = [a for a in waiting(pane, home, now) if a.get("session") == session]
    hit = match(pane, pr, session, home, now)
    if not hit and now - first < 5:                      # the hook may be a moment behind
        return None
    SEEN[key] = None
    SEEN_DONE[key] = now
    for k in [k for k, v in SEEN.items() if (now - (SEEN_DONE.get(k, 0) if v is None else v)) > 3600]:
        SEEN.pop(k, None)
        SEEN_DONE.pop(k, None)
    for k in [k for k in SEEN_DONE if k not in SEEN]:
        SEEN_DONE.pop(k, None)
    r = "same" if hit else "different" if asks else "no hook"
    _log({"t": int(now), "pane": pane, "result": r, "tool": (hit or (asks[0] if asks else {})).get("tool", "")}, home)       # never what it asked
    return r


def _log(d, home=None):
    f = folder(home).parent / "asks.log"
    try:
        f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if f.exists() and f.stat().st_size > LOG_MAX:
            os.replace(f, f.with_suffix(".log.1"))
        with os.fdopen(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as fh:
            fh.write(json.dumps(d) + "\n")
    except OSError:
        pass


def report(home=None, now=None):
    """{"mode", "since", "same", "different", "no hook"} over the last week."""
    out, now = {"mode": mode(home), "since": None, "same": 0, "different": 0, "no hook": 0}, now or time.time()
    try:
        lines = (folder(home).parent / "asks.log").read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
            if now - d["t"] < KEEP_S and d["result"] in out:
                out[d["result"]] += 1
                out["since"] = min(out["since"] or d["t"], d["t"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


# ---------- on and off
def _hook_line():
    import shlex
    import sys
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve().parent / 'ask_hook.py'))}"


def _ours(entry):
    return isinstance(entry, dict) and any("ask_hook.py" in str(h.get("command")) for h in entry.get("hooks") or [] if isinstance(h, dict))


def turn(to, home=None):
    """"watch", "answer" or None (off). Only our own entry in ~/.claude/settings.json is added or removed."""
    import doctor
    if to is not None and to not in MODES:
        raise ValueError("watch, answer or off")
    file = _home(home) / ".claude" / "settings.json"
    d = {}
    if file.exists():
        try:
            d = json.loads(file.read_text())
            if not isinstance(d, dict) or not isinstance(d.get("hooks", {}), dict) or not isinstance(d.get("hooks", {}).get("PermissionRequest", []), list):
                raise ValueError
        except ValueError:
            raise RuntimeError("~/.claude/settings.json can't be read as expected, so it was left alone") from None
    hooks = dict(d.get("hooks") or {})
    rest = [e for e in hooks.get("PermissionRequest") or [] if not _ours(e)]
    new = rest + ([{"hooks": [{"type": "command", "command": _hook_line(), "timeout": WAIT_S + 20}]}] if to else [])
    if new != (hooks.get("PermissionRequest") or []):
        if new:
            hooks["PermissionRequest"] = new
        else:
            hooks.pop("PermissionRequest", None)
        had = d.pop("hooks", None)
        if hooks or (had is not None and not to and had == {}):
            d["hooks"] = hooks
        if file.exists():
            backup = file.with_name("settings.json.before-godview-asks")
            if not backup.exists():
                import shutil
                shutil.copy2(file, backup)
        doctor._save(file, d, file.stat().st_mode & 0o777 if file.exists() else 0o600)
    if to:
        _write(settings_file(home), {"mode": to})
    else:
        settings_file(home).unlink(missing_ok=True)
        for f in folder(home).glob("*.json"):            # hooks that wait go home; their questions stay on the screen
            f.unlink(missing_ok=True)
    return to

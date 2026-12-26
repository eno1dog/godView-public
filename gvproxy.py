#!/usr/bin/env python3
"""gvproxy: run an attached session between iTerm and herdr, and make ctrl+] (or ctrl+b then q, d or x) always come back.

Why: Codex (and Claude) switch the terminal into the kitty keyboard protocol. iTerm then sends ctrl+b as an escape
sequence and also reports key releases, including the Ctrl key itself. If that release lands between ctrl+b and q,
herdr drops its prefix and the q goes into the agent: you can't get out. This sits in the middle, owns the
ctrl+b prefix in every encoding, ignores release/repeat/modifier-only reports while waiting for the second key, and
on q disconnects the session (it keeps running). Any other key after ctrl+b is passed on as ctrl+b + that key.

  gvproxy.py CMD [ARGS...]      run CMD in a pty with this filter; exits with CMD's status (0 on ctrl+b q)
"""
import os
import re
import select
import signal
import struct
import sys
import termios
import time
import tty
import fcntl

CSI_U = re.compile(rb"^\x1b\[(\d+)(?::\d*)*(?:;(\d*)(?::(\d+))?)?(?:;[\d:]*)?u$")
MODIFIER_KEYS = set(range(57441, 57453))                 # kitty codes for shift/ctrl/alt/super/hyper/meta, left and right
BACK_KEYS = {ord(c) for c in "qQdDxX"}
JUMP_KEYS = {ord("w"): "next", ord("W"): "next", ord("-"): "prev", ord("b"): "prev"}   # after ctrl+b: w = what needs you next, - = the session before
LAST_ACTION = {"v": "back"}                                # how the last run() was left: back (to gv), next or prev                   # after ctrl+b: q (herdr's own), d (tmux habit), x (gv's close key)
# iTerm scales a badge to fill a share of the window, so short text comes out huge. Leading braille blanks
# (invisible, but they count as width) shrink it to a small note in the top-right corner.
BADGE = "\u2800" * 46 + "⌃]\u00a0→\u00a0gv"           # non-breaking spaces: never wraps in a narrow window
LOG = os.environ.get("GVPROXY_LOG")
HL_OFF, HL_ON = b"\x1b]1337;HighlightCursorLine=false\x07", b"\x1b]1337;HighlightCursorLine=true\x07"
RESET = (b"\x1b[<20u\x1b[>4;0m\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?2004l"
         b"\x1b[?25h\x1b[?1l\x1b[?66l\x1b[?1049l"
         b"\x1b[r\x1b[?7h\x1b[0m\x1b[0 q")                  # scroll region, line wrap, colours and cursor shape too
PASTE_START, PASTE_END = b"\x1b[200~", b"\x1b[201~"
PASSIVE_RE = re.compile(rb"^\x1b\[(<[0-9;]*[Mm]|[IO])$")    # mouse reports (SGR) and focus in/out: not keys you pressed
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def plain(s):
    """Hub-supplied text (session titles) with terminal control characters removed, so it can't move the cursor or inject escapes."""
    return _CTRL_RE.sub("", str(s or ""))


def tokens(data):
    """Split input into keys: whole escape sequences (CSI / SS3 / alt+key) or single bytes. Returns (keys, leftover)."""
    out, i, n = [], 0, len(data)
    while i < n:
        b = data[i]
        if b != 0x1b:
            out.append(data[i:i + 1])
            i += 1
            continue
        if i + 1 >= n:
            break                                            # lone ESC so far: wait for more (or a timeout)
        nxt = data[i + 1]
        if nxt == 0x5b:                                      # CSI ... final byte 0x40-0x7e
            j = i + 2
            while j < n and not (0x40 <= data[j] <= 0x7e):
                j += 1
            if j >= n:
                break
            out.append(data[i:j + 1])
            i = j + 1
        elif nxt == 0x4f and i + 2 < n:                      # SS3 x
            out.append(data[i:i + 3])
            i += 3
        elif nxt == 0x4f:
            break
        else:
            out.append(data[i:i + 2])                        # alt+key
            i += 2
    return out, data[i:]


def classify(key):
    """('press'|'release'|'repeat'|'modifier', codepoint or None, ctrl?) for one key token."""
    m = CSI_U.match(key)
    if m:
        code, mods, ev = int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)
        if code in MODIFIER_KEYS:
            return "modifier", code, False
        kind = {2: "repeat", 3: "release"}.get(ev, "press")
        return kind, code, bool((mods - 1) & 4)
    if len(key) == 1:
        b = key[0]
        if 1 <= b <= 26:
            return "press", ord("a") + b - 1, True
        return "press", b, False
    return "press", None, False


class Keys:
    """The ctrl+b prefix, owned here. feed(bytes) -> (bytes to pass to the session, detach?)."""

    def __init__(self):
        self._pend_t = None
        self.action = None
        self.armed = False
        self.held = b""
        self.pending = b""
        self.pasting = False

    def feed(self, data):
        keys, self.pending = tokens(self.pending + data)
        if not self.pending:
            self._pend_t = None                              # a new partial sequence starts its own 50 ms clock
        out = b""
        for k in keys:
            if self.pasting or k == PASTE_START:              # a paste is text for the session, even if it holds ⌃] or ⌃b
                self.pasting = k != PASTE_END
                out += (self.held if self.armed else b"") + k
                self.armed, self.held = False, b""
                continue
            if self.armed and PASSIVE_RE.match(k):
                out += k                                     # the mouse moved or the window got focus: still waiting for your key
                continue
            kind, code, ctrl = classify(k)
            if not self.armed:
                if kind == "press" and (code == 0x1d or (code == ord("]") and ctrl)):
                    self.action = "back"
                    return out, True                         # ctrl+]: the one-key way back (raw or kitty-encoded)
                if kind == "press" and (code == 0x1c or (code == ord("\\") and ctrl)):
                    self.action = "next"
                    return out, True                         # ctrl+\: one key to the next thing that needs you (again and again; home when done)
                if kind == "press" and code == ord("b") and ctrl:
                    self.armed, self.held = True, k
                else:
                    out += k
                continue
            if kind in ("release", "repeat", "modifier"):
                continue                                     # what broke herdr's prefix: ignore while waiting
            self.armed = False
            if code in BACK_KEYS and not ctrl:
                self.action = "back"
                return out, True
            if (code in JUMP_KEYS and not (ctrl and code == ord("b"))) or code == 0x1f:   # Control still held (⌃b ⌃w) counts too; 0x1f is ⌃-.
                # ⌃b ⌃b is left alone: it is how a literal ⌃b reaches the agent (Claude Code uses ⌃b)
                self.action = JUMP_KEYS.get(code, "prev")                # leave, and gv opens the next waiting session (or the one before)
                return out, True
            out += self.held + k                             # not ours: hand ctrl+b and the key on to herdr
        return out, False

    @property
    def pending_since(self):
        if not self.pending:
            self._pend_t = None
            return time.time()
        if getattr(self, "_pend_t", None) is None:
            self._pend_t = time.time()
        return self._pend_t

    def flush(self):
        """A lone ESC that never grew into a sequence is just Esc. After ⌃b it cancels the prefix: nothing is sent
        (before, the Esc went to the agent, interrupting Claude, and ⌃b stayed armed so the next q left the session)."""
        p, self.pending = self.pending, b""
        self._pend_t = None
        if self.armed and p == b"\x1b":
            self.armed, self.held = False, b""
            return b""
        return p


def badge(text):
    """iTerm's badge: faint text in the session's top-right corner (other terminals ignore it)."""
    import base64
    return b"\x1b]1337;SetBadgeFormat=" + base64.b64encode(text.encode()) + b"\x07"


def _copy_size(src, dst, reserve=0):
    """Give the session our window's size, less `reserve` rows at the bottom (kept for the gv bar)."""
    try:
        sz = fcntl.ioctl(src, termios.TIOCGWINSZ, b"\0" * 8)
        rows, cols, xp, yp = struct.unpack("HHHH", sz)
        if reserve and rows > reserve + 4:
            rows -= reserve
        fcntl.ioctl(dst, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, xp, yp))
    except OSError:
        pass


def _size(fd):
    try:
        rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
        return rows, cols
    except OSError:
        return 24, 80


def _reap(pid, wait):
    """Wait for the child; if it won't go after `wait` seconds, end it (it is only the viewer, never the session)."""
    import time
    end = time.time() + wait
    while True:
        try:
            done, st = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return 0
        if done:
            return os.waitstatus_to_exitcode(st)
        if time.time() > end:
            for sig in (signal.SIGHUP, signal.SIGKILL):
                try:
                    os.killpg(pid, sig)
                except OSError:
                    pass
            end = time.time() + 5
        time.sleep(0.05)


STATUS = os.path.join(os.path.expanduser("~"), ".cache", "gv", "status.json")
NOTES = ("bar", "corner", "off")


def note_mode():
    """How gv shows itself inside a session: 'bar' (a line at the bottom), 'corner' (iTerm's badge) or 'off'. Set in gv: / -> session note."""
    m = os.environ.get("GV_NOTE")
    if not m:
        try:
            import gvtools
            m = gvtools.load_state().get("session_note")
        except Exception:
            m = None
    return m if m in NOTES else "bar"


def _status(status_path, now):
    import json
    try:
        with open(status_path) as f:
            st = json.load(f)
        return st if now - st.get("t", 0) < 30 else {}
    except (OSError, ValueError, TypeError):
        return {}


def bar_text(cols, status_path=STATUS, now=None):
    """The bottom line inside a session: [(text, role)] fitting `cols`. Roles: key, info, wait."""
    st = _status(status_path, now or time.time())
    try:
        need, working = int(st.get("need") or 0), int(st.get("working") or 0)
    except (TypeError, ValueError):
        need, working = 0, 0
    names = [plain(x) for x in (st.get("waiting") or []) if isinstance(x, str)]
    ready = [plain(x) for x in (st.get("ready") or []) if isinstance(x, str)] if isinstance(st.get("ready"), list) else []
    parts = [(" ⌃] ", "key"), ("back to gv", "info")]
    if need:
        parts += [("  ·  ", "info"), (f"{need} waiting: " + ", ".join(names) if names else f"{need} waiting on you", "wait")]
    if ready:                                                  # finished and not opened since: ready for your next prompt
        parts += [("  ·  ", "info"), (f"✓ {len(ready)} ready: " + ", ".join(ready), "ready")]
    if need or ready:
        parts += [("  ·  ", "info"), ("⌃\\", "key"), (" jumps to it, again brings you back", "info")]
    elif st:
        parts += [("  ·  ", "info"), ("nothing waiting on you" + (f" · {working} working" if working else ""), "info")]
    out, room = [], cols - 1
    for text, role in parts:
        if room <= 0:
            break
        if len(text) > room:
            text = text[: max(0, room - 1)] + "…"
        out.append((text, role))
        room -= len(text)
    return out


def bar_bytes(rows, cols, status_path=STATUS, now=None, colors=None):
    """Draw the bar on the last row and put the cursor back where the session left it."""
    c = {"ready": 114, **(colors or {"bg": 236, "info": 250, "key": 81, "wait": 214})}
    seq = [f"\x1b7\x1b[{rows};1H\x1b[0m\x1b[48;5;{c['bg']}m\x1b[2K"]
    for text, role in bar_text(cols, status_path, now):
        seq.append(f"\x1b[38;5;{c[role]}m" + ("\x1b[1m" if role in ("key", "wait", "ready") else "\x1b[22m") + text)
    seq.append("\x1b[0m\x1b8")
    return "".join(seq).encode()


def bar_colors():
    """The bar in gv's theme (its muted text, accent and amber on a panel shade); a quiet grey bar without one."""
    try:
        import gvtools
        tid = gvtools.load_state().get("theme") or "black"
        t = next((x for x in gvtools.load_themes() if x["id"] == tid), None)
        if t and tid != "black":
            x = gvtools.xterm256
            return {"bg": x(gvtools.mix(t["bg"], t["text"], 0.12)), "info": x(t["muted"]), "key": x(t["working"]), "wait": x(t["blocked"]), "ready": x(t["done"])}
    except Exception:
        pass
    return None


def badge_text(status_path=STATUS, now=None):
    """The corner note: how to get back, and how many sessions wait on you (from gv's status file, if fresh)."""
    import json
    text = BADGE
    try:
        with open(status_path) as f:
            st = json.load(f)
        if (now or time.time()) - st.get("t", 0) < 30 and st.get("need"):
            text += f"\u00a0·\u00a0{int(st['need'])}\u00a0waiting"
        if (now or time.time()) - st.get("t", 0) < 30 and isinstance(st.get("ready"), list) and st["ready"]:
            text += f"\u00a0·\u00a0{len(st['ready'])}\u00a0ready"
    except (OSError, ValueError, TypeError):
        pass
    return text


def run(argv):
    import pty
    LAST_ACTION["v"] = "ended"                               # until it is left some other way: a failed start never replays the last hop
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)
    stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
    mode = note_mode()
    reserve = 1 if mode == "bar" else 0
    colors = bar_colors() if mode == "bar" else None
    _copy_size(stdin, fd, reserve)
    resized = {"v": True}

    def on_winch(*_):
        _copy_size(stdin, fd, reserve)
        resized["v"] = True

    class _Leave(Exception):
        pass

    def on_term(signum, _frame):
        raise _Leave(signum)
    old_winch = signal.signal(signal.SIGWINCH, on_winch)
    old_term, old_hup = signal.signal(signal.SIGTERM, on_term), signal.signal(signal.SIGHUP, on_term)
    saved = termios.tcgetattr(stdin)
    # Agents draw their own selection (OpenCode's blue bar, Claude's ❯). iTerm's cursor-line band would follow the hidden
    # cursor and fight it, so it is off inside a session and back on (the shell's setting) when you leave.
    shown = badge_text() if mode == "corner" else ""
    os.write(stdout, (badge(shown) if mode == "corner" else badge("")) + HL_OFF)
    bar_dirty, bar_last = True, None
    tty.setraw(stdin)
    keys, detached, status, left = Keys(), False, None, 0
    last_out, last_check = time.time(), time.time()
    try:
        while True:
            try:
                r, _, _ = select.select([stdin, fd], [], [], 0.05 if keys.pending else 0.15 if (mode == "bar" and bar_dirty) else 1.0)
            except InterruptedError:
                continue
            except _Leave as e:
                left = e.args[0] if e.args else 0
                break
            if keys.pending and (not r or time.time() - keys.pending_since > 0.05):
                os.write(fd, keys.flush())                   # a lone Esc: send it after 50 ms even while the agent keeps printing
                if not r:
                    continue
            now = time.time()
            if mode == "corner" and now - last_check > 3 and now - last_out > 0.3:   # refresh the note only between the agent's own output
                last_check = now
                text = badge_text(now=now)
                if text != shown:
                    shown = text
                    os.write(stdout, badge(shown))
            if mode == "bar" and now - last_out > 0.12:              # the agent has paused drawing: (re)draw the bar under it
                if resized["v"]:
                    resized["v"], bar_dirty = False, True
                if now - last_check > 2:
                    last_check = now
                    rows, cols = _size(stdout)
                    if bar_text(cols, now=now) != bar_last:
                        bar_dirty = True
                if bar_dirty:
                    rows, cols = _size(stdout)
                    bar_last = bar_text(cols, now=now)
                    os.write(stdout, bar_bytes(rows, cols, now=now, colors=colors))
                    bar_dirty = False
            if fd in r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                os.write(stdout, data)
                last_out = time.time()
                bar_dirty = True                                     # its output may have cleared our line
            if stdin in r:
                data = os.read(stdin, 4096)
                if not data:
                    break
                out, detach = keys.feed(data)
                if LOG:                                      # only sizes and the action: never the keystrokes themselves (passwords, prompts)
                    try:
                        with open(LOG, "a") as f:
                            f.write(f"in={len(data)} out={len(out)} detach={detach} armed={keys.armed} action={keys.action}\n")
                    except OSError:
                        pass
                if out:
                    os.write(fd, out)
                if detach:
                    detached = True
                    break
    except _Leave as e:
        left = e.args[0] if e.args else 0
    finally:
        for step in (
                lambda: termios.tcsetattr(stdin, termios.TCSADRAIN, saved),
                lambda: signal.signal(signal.SIGWINCH, old_winch),
                lambda: signal.signal(signal.SIGTERM, old_term),
                lambda: signal.signal(signal.SIGHUP, old_hup),
                lambda: mode == "bar" and os.write(stdout, f"\x1b7\x1b[{_size(stdout)[0]};1H\x1b[0m\x1b[2K\x1b8".encode()),
                lambda: os.write(stdout, RESET + badge("") + HL_ON),   # leave the terminal as we found it (keyboard mode, mouse, alt screen)
                lambda: _swallow(stdin),                               # key-release codes of ⌃] still on their way must not reach gv as keys
                lambda: os.close(fd)):                                 # hang up on the attach: it lets go, the session keeps running
            try:
                step()
            except (OSError, termios.error, ValueError):
                pass
        try:
            status = _reap(pid, wait=1.5 if detached else 30)
        except OSError:
            status = None
    LAST_ACTION["v"] = (keys.action or "back") if detached else "ended"
    return 0 if detached else (status or left or 0)


def _swallow(fd, quiet=0.12, most=0.6):
    """Throw away input that arrives in the next moment (until `quiet` s pass with nothing, at most `most` s)."""
    import time as _t
    end = _t.time() + most
    try:
        while _t.time() < end:
            r, _, _ = select.select([fd], [], [], quiet)
            if not r:
                break
            os.read(fd, 4096)
        termios.tcflush(fd, termios.TCIFLUSH)
    except (OSError, ValueError, termios.error):
        pass


def standalone(argv, ask=None):
    """A popped-out window: no gv list behind it, so ⌃b w asks gv what needs you next and opens it right here, and ⌃b -
    goes back to the session before. ⌃] (or the session ending) closes the window as before."""
    import json
    import subprocess
    gv = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gv")
    ask = ask or (lambda cur: json.loads(subprocess.run([sys.executable, gv, "next-open", json.dumps(cur)], capture_output=True,
                                                         text=True, timeout=30).stdout or "{}"))
    trail, status, cur_id = [], 0, os.environ.get("GV_ROW_ID") or None   # which session this window shows (gv sets it)
    while True:
        status = run(argv)
        act = LAST_ACTION.get("v")
        if act == "next":
            try:
                nxt = ask({"argv": argv, "id": cur_id})
            except (OSError, ValueError, subprocess.SubprocessError):
                nxt = {}
            if nxt.get("argv"):
                trail.append((argv, cur_id))
                argv, cur_id = nxt["argv"], nxt.get("id")
                os.write(sys.stdout.fileno(), f"\x1b[2J\x1b[H  opening {nxt.get('name', 'the next one')}…\r\n".encode())
                continue
            if trail:                                       # everything handled: back to the session this window started on
                (argv, cur_id), trail = trail[0], []
                os.write(sys.stdout.fileno(), b"\x1b[2J\x1b[H  nothing else needs you: back where you were\r\n")
                continue
            os.write(sys.stdout.fileno(), b"\x1b[2J\x1b[H  nothing else needs you right now: back to this one\r\n")
            time.sleep(0.8)
            continue
        if act == "prev":
            if trail:
                argv, cur_id = trail.pop()
            continue
        return status


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(standalone(sys.argv[1:]))

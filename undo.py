"""Take back an agent's last turn with the agent's own way of doing it: Claude's /rewind and OpenCode's /undo.

Two steps. `look` opens Claude's menu, reads what would be undone and closes it again. `do` goes there once more and only agrees if it still says
the same. Every key is typed after reading the screen, and anything unexpected ends in Escape. Afterwards the agent's input line is empty again:
both agents put the old message back there, where the next one would be joined to it. Standard library only."""
import hashlib
import re
import time

RULE = re.compile(r"^\s*─{10,}")
OPTION = re.compile(r"^\s*(❯)?\s*(\d)\.\s+(.+?)\s*$")
LIST, DETAIL = "Restore the code and/or", "Restore to the point"          # short: a narrow terminal breaks its lines anywhere after that
NOT_FREE = "something is typed in its input line, so nothing was done: look at its terminal"
CODEX = "Codex can take back its conversation, but not what it changed in files"


class Trouble(Exception):
    pass


def claude_input(screen):
    """What is in Claude's input line, "" when empty, None when it isn't on the screen."""
    rows = screen.splitlines()
    for i in range(len(rows) - 1, 0, -1):
        if rows[i].lstrip().startswith("❯") and RULE.match(rows[i - 1]):
            out = [rows[i].lstrip()[1:]]
            for r in rows[i + 1:]:
                if RULE.match(r):
                    return " ".join(" ".join(out).split())
                out.append(r)
            return None
    return None


def opencode_input(screen):
    rows = [r.strip() for r in screen.splitlines()]
    end = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].startswith("╹")), None)
    if end is None:
        return None
    start = end - 1                                      # the last row names the mode and model
    while start and rows[start - 1] == "┃":
        start -= 1
    last = start
    while start and rows[start - 1].startswith("┃") and rows[start - 1] != "┃":      # up to an empty row: its list of commands is right above that
        start -= 1
    text = " ".join(" ".join(r[1:] for r in rows[start:last]).split())
    return "" if text.startswith("Ask anything…") else text


def claude_detail(screen):
    """{"message", "effect", "warning", "options": [(label, is it chosen)]} from the second page of Claude's menu, or None."""
    if DETAIL not in screen or "enter to confirm" not in screen:
        return None
    message, effect, warning, options = [], [], [], []
    for r in screen[screen.rindex(DETAIL) + len(DETAIL):].splitlines():
        s, o = r.strip(), OPTION.match(r)
        if not s or re.match(r"^\(.* ago\)$", s.lstrip("│ ")):
            continue
        if s.startswith("enter to confirm"):
            break
        if o:
            options.append((o.group(3), bool(o.group(1))))
        elif s.startswith("│") and not options:
            message.append(s.lstrip("│ "))
        elif s.startswith("⚠") or warning:
            warning.append(s.lstrip("⚠ "))
        elif message and not options:                    # before it: the rest of the heading
            effect.append(s)
    return {"message": " ".join(message), "effect": " ".join(effect), "warning": " ".join(warning), "options": options} if message and options else None


def _sign(d):
    return hashlib.sha256(repr((d["message"], d["effect"], [o for o, _ in d["options"]])).encode()).hexdigest()[:20]


class Undo:
    """`screen()` gives the terminal's text, `keys(*names)` and `text(str)` type into it."""

    def __init__(self, tool, screen, keys, text, sleep=time.sleep):
        self.tool, self.screen, self.keys, self.text, self.sleep = tool, screen, keys, text, sleep
        self.input = claude_input if tool == "claude" else opencode_input

    def until(self, test, secs=5.0):
        for _ in range(max(1, int(secs / 0.25))):
            got = test(self.screen() or "")
            if got is not None and got is not False:
                return got
            self.sleep(0.25)
        return None

    def command(self, name):
        if self.input(self.screen() or "") is None:
            raise Trouble("its input line can't be seen, so nothing was done: look at its terminal")
        self.text(name)
        if self.until(lambda s: self.input(s) == name, 3) is None:      # an input that only suggests something is replaced, one with text is not
            for _ in name:
                self.keys("backspace")
            raise Trouble(NOT_FREE)
        self.keys("enter")

    def out(self):
        """Close whatever of Claude's menu is open."""
        for _ in range(4):
            s = self.screen() or ""
            if LIST not in s and DETAIL not in s:
                return
            self.keys("esc")
            self.sleep(0.6)

    def open(self):
        self.command("/rewind")
        s = self.until(lambda s: s if LIST in s and "enter to continue" in s else None)
        if not s:
            self.out()
            raise Trouble("its menu for going back did not open")
        rows = [r for r in s[s.rindex(LIST):].splitlines()[1:] if r.strip()]
        if not any("❯ (current)" in r for r in rows) or rows[0].strip().startswith("❯"):
            self.out()
            raise Trouble("there is nothing to undo")
        self.keys("up")
        self.sleep(0.3)
        self.keys("enter")
        d = self.until(claude_detail)
        if not d:
            self.out()
            raise Trouble("its menu for going back can't be read")
        return d

    def look(self):
        if self.tool == "opencode":
            if self.input(self.screen() or "") != "":
                raise Trouble(NOT_FREE)
            return {"message": "", "effect": "The files it changed since then go back too, if the project uses git.", "warning": "", "code": True, "sign": "opencode"}
        d = self.open()
        self.out()
        return {"message": d["message"], "effect": d["effect"], "warning": d["warning"], "code": any(o == "Restore code and conversation" for o, _ in d["options"]), "sign": _sign(d)}

    def empty(self):
        """It went back, and the old message is in the input line: take it out. Raises Trouble if that can't be seen to have worked."""
        self.until(lambda s: bool(self.input(s)), 3)
        for _ in range(3 if self.tool == "claude" else 40):
            now = self.until(lambda s: self.input(s), 2)           # a screen being redrawn has no input line for a moment
            if now == "":
                return True
            if now is None:
                raise Trouble("it went back, but its input line can't be seen: look at its terminal")
            if self.tool == "claude":
                self.keys("esc", "esc")
                self.sleep(0.6)
                if LIST in (self.screen() or ""):                      # it was only a suggestion
                    self.out()
            else:
                self.keys("ctrl+u")
                self.keys("backspace")
                self.sleep(0.1)
        if self.input(self.screen() or "") == "":
            return True
        raise Trouble("it went back, but the old message is still in its input line: look at its terminal")

    def do(self, sign, code=True):
        if self.tool == "opencode":
            if sign != "opencode" or self.input(self.screen() or "") != "":
                raise Trouble(NOT_FREE)
            self.command("/undo")
            if self.until(lambda s: self.input(s) not in ("/undo", "", None), 6) is None:
                raise Trouble("OpenCode did not undo anything")
            return self.empty()
        d = self.open()
        want = "Restore code and conversation" if code and any(o == "Restore code and conversation" for o, _ in d["options"]) else "Restore conversation"
        at = next((i for i, (o, _) in enumerate(d["options"]) if o == want), None)
        if _sign(d) != sign or at is None:
            self.out()
            raise Trouble("it changed since you looked: check it again")
        for _ in range(at):
            self.keys("down")
            self.sleep(0.2)
        if self.until(lambda s: (want, True) in ((claude_detail(s) or {}).get("options") or []), 2) is None:
            self.out()
            raise Trouble("its menu did not follow, so nothing was done")
        self.keys("enter")
        if self.until(lambda s: LIST not in s and DETAIL not in s, 15) is None:
            raise Trouble("Claude did not finish going back: look at its terminal")
        return self.empty()


def run(tool, status, args, screen, keys, text, sleep=time.sleep):
    """(ok, dict or words) for a pane that shows `tool`."""
    if tool not in ("claude", "opencode"):
        return False, CODEX if tool == "codex" else "this agent can't undo"
    if status is None:
        return False, "its pane isn't there right now: look at its terminal"
    if status not in ("idle", "done"):
        return False, "it is busy: stop it first"
    u = Undo(tool, screen, keys, text, sleep)
    try:
        if args.get("sign"):
            if not u.do(str(args["sign"]), args.get("code") is not False):
                return False, "it did not finish going back: look at its terminal"
            return True, {"ok": True}
        return True, u.look()
    except Trouble as e:
        return False, str(e)

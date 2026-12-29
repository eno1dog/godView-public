"""Permission-prompt detection for OpenCode and Claude Code panes, plus the key presses that answer one.

Standard library only. Used by the hub (server.py) for panes on its own machine and by the beacon for panes on a
reporter's machine, so a prompt is always parsed where the screen is.
"""
import hashlib
import re

BORDER_RE = re.compile(r"[┃╹▀▄█│╭╮╰╯─━┏┓┗┛■⬝↳⠀-⣿]")
ANSI_RE = re.compile(r"\x1b\[([0-9;]*)m")

OPTION_NAMES = {"once": "Allow once", "always": "Allow always", "reject": "Reject"}
OPENCODE_NAMES = {"Allow once": "Allow once", "Always allow": "Allow always", "Allow always": "Allow always", "Reject": "Reject"}
OPENCODE_OPT_RE = re.compile(r"\b(Allow once|Always allow|Allow always|Reject)\b")


def _ansi_runs(line):
    """(text, fg, bg) pieces of one ANSI line, with SGR colours resolved (fg/bg are the SGR parameter strings)."""
    runs, fg, bg = [], None, None
    for m in re.finditer(r"\x1b\[([0-9;?]*)([A-Za-z])|([^\x1b]+)", line):
        if m.group(3) is not None:
            runs.append((m.group(3), fg, bg))
            continue
        if m.group(2) != "m":
            continue
        parts = (m.group(1) or "0").split(";")
        i = 0
        while i < len(parts):
            p = parts[i] or "0"
            if p == "0":
                fg = bg = None
            elif p == "39":
                fg = None
            elif p == "49":
                bg = None
            elif p in ("38", "48") and i + 1 < len(parts):
                if parts[i + 1] == "2" and i + 4 < len(parts):
                    val = f"{p};2;" + ";".join(parts[i + 2:i + 5])
                    if p == "38":
                        fg = val
                    else:
                        bg = val
                    i += 4
                elif parts[i + 1] == "5" and i + 2 < len(parts):
                    val = f"{p};5;" + parts[i + 2]
                    if p == "38":
                        fg = val
                    else:
                        bg = val
                    i += 2
            elif p == "7":
                fg, bg = bg, fg
            i += 1
    return runs


def _run_chars(runs):
    return [(ch, fg, bg) for text, fg, bg in runs for ch in text]


def _pick_selected(option_bgs, option_fgs, panel_bg=None, text_fg=None):
    """Which option row stands out: its background differs from the rest (or the panel's), or its label colour does."""
    n = len(option_bgs)
    if n >= 2 and all(b is not None for b in option_bgs):
        if panel_bg is not None:
            odd = [i for i, b in enumerate(option_bgs) if b != panel_bg]
            if len(odd) == 1 and all(b == panel_bg for i, b in enumerate(option_bgs) if i != odd[0]):
                return odd[0]
        counts = {b: option_bgs.count(b) for b in set(option_bgs)}
        ones = [b for b, c in counts.items() if c == 1]
        if len(counts) == 2 and len(ones) == 1:
            return option_bgs.index(ones[0])
    if n >= 2 and all(f is not None for f in option_fgs):
        if text_fg is not None:
            odd = [i for i, f in enumerate(option_fgs) if f != text_fg]
            if len(odd) == 1 and all(f == text_fg for i, f in enumerate(option_fgs) if i != odd[0]):
                return odd[0]
        counts = {f: option_fgs.count(f) for f in set(option_fgs)}
        ones = [f for f, c in counts.items() if c == 1]
        if len(counts) == 2 and len(ones) == 1:
            return option_fgs.index(ones[0])
    return None


def _panel_bg(ansi):
    """The background colour most of the screen is drawn in, so a highlighted row can be told from the rest."""
    counts = {}
    for raw in (ansi or "").splitlines():
        for ch, fg, bg in _run_chars(_ansi_runs(raw)):
            if bg is not None and ch not in "\r\n":
                counts[bg] = counts.get(bg, 0) + 1
    return max(counts, key=counts.get) if counts else None


def parse_opencode_prompt(plain, ansi):
    """Detect an OpenCode-style permission prompt. Returns None if the pane isn't showing one.

    summary: the lines describing what is requested; options: names in on-screen order;
    selected: index of the highlighted option (the one whose background differs), or None.
    """
    lines = plain.splitlines()
    start = next((i for i, l in enumerate(lines) if "Permission required" in l), None)
    opt_i = next((i for i, l in enumerate(lines) if "Allow once" in l and "Reject" in l), None)
    if start is None or opt_i is None or opt_i < start:
        return None
    summary = []
    for l in lines[start + 1:opt_i]:
        l = BORDER_RE.sub(" ", l).strip()
        if l and l != "Patterns":
            summary.append(l[:600])
    shown = [OPENCODE_NAMES[m.group(1)] for m in OPENCODE_OPT_RE.finditer(lines[opt_i])]
    shown = [n for n in shown if n in OPTION_NAMES.values()]
    options = [n for n in OPTION_NAMES.values() if n in shown]
    if "Allow once" not in options or "Reject" not in options:
        return None
    options.sort(key=shown.index)
    selected = None
    for raw in (ansi or "").splitlines():
        runs = _ansi_runs(raw)
        chars = _run_chars(runs)
        if any(c[0] for c in chars) and "Allow once" not in "".join(c[0] for c in chars):
            continue
        text = "".join(c[0] for c in chars)
        bgs, fgs = [], []
        for n in options:
            disp = next((d for d, c in OPENCODE_NAMES.items() if c == n and d in text), None)
            if disp is None:
                continue
            at = text.index(disp)
            seg = chars[at:at + len(disp)]
            bg = next((c[2] for c in seg if c[0].strip()), None)
            fg = next((c[1] for c in seg if c[0].strip()), None)
            bgs.append(bg)
            fgs.append(fg)
        if len(bgs) != len(options):
            continue
        selected = _pick_selected(bgs, fgs, _panel_bg(ansi))
        break
    sig = hashlib.sha1("\n".join(summary + options).encode()).hexdigest()[:12]
    return {"summary": summary, "options": options, "selected": selected, "sig": sig, "axis": "h", "agent": "opencode"}


OPENCODE_Q_HEAD_RE = re.compile(r"◆\s*Questions\b")
OPENCODE_Q_FOOT_RE = re.compile(r"(?:↑↓|↑/↓)\s*select.*(?:enter\s+(?:choose|select)|tab\s+next)|enter\s+(?:choose|submit).*esc\s+dismiss", re.I)
OPENCODE_Q_OPT_RE = re.compile(r"^\s*(\d+)\.\s+(\S.*?)\s*$")
OPENCODE_Q_FREE_RE = re.compile(r"^Type your (?:own )?answer\b", re.I)
OPENCODE_Q_DESC_FG = "38;2;109;109;109"


def parse_opencode_question(plain, ansi):
    """OpenCode's question dialog (the `question` tool): a numbered list, up/down, Enter to choose, and a free answer
    option. The highlight is a background colour on the row, not a marker, so without ANSI it is None (never guessed)."""
    lines = plain.splitlines()
    head = next((i for i, l in enumerate(lines) if OPENCODE_Q_HEAD_RE.search(l)), None)
    if head is None:
        return None
    foot = next((i for i in range(head + 1, len(lines)) if OPENCODE_Q_FOOT_RE.search(lines[i])), None)
    if foot is None:
        return None
    first = next((i for i in range(head + 1, foot) if re.match(r"^\s*1\.\s+\S", lines[i])), None)
    if first is None:
        return None
    raw_opts, i = [], first
    while i < foot:
        m = OPENCODE_Q_OPT_RE.match(lines[i])
        if not m:
            if raw_opts and lines[i].strip():
                break
            i += 1
            continue
        if int(m.group(1)) != len(raw_opts) + 1:
            return None
        raw_opts.append((len(raw_opts), lines[i], m.group(2)))
        i += 1
    if len(raw_opts) < 2:
        return None
    qlines = [re.sub(r"^[│┃]\s*", "", l).strip() for l in lines[head + 1:first]]
    qtext = " ".join(x for x in qlines if x)
    if not qtext or len(qtext) > 1000:
        return None
    styled = [_run_chars(_ansi_runs(raw)) for raw in (ansi or "").splitlines()]
    labels, descs, bgs, fgs = [], [], [], []
    for k, raw, plain_label in raw_opts:
        chars, label, desc, bg, fg = None, plain_label.strip(), "", None, None
        for cand in styled:
            txt = "".join(c[0] for c in cand)
            if txt.strip() == raw.strip():
                chars = cand
                break
        if chars is not None:
            txt = "".join(c[0] for c in chars)
            m = re.match(r"^\s*\d+\.\s+", txt)
            body = chars[m.end():]
            while body and not body[-1][0].strip():
                body = body[:-1]
            split = next((j for j, c in enumerate(body) if c[1] == OPENCODE_Q_DESC_FG), len(body))
            lab_chars, desc_chars = body[:split], body[split:]
            label = "".join(c[0] for c in lab_chars).strip()
            desc = "".join(c[0] for c in desc_chars).strip()[:LINE_MAX]
            first_ch = next((c for c in lab_chars if c[0].strip()), None)
            if first_ch:
                fg, bg = first_ch[1], first_ch[2]
        labels.append(label)
        descs.append(desc)
        bgs.append(bg)
        fgs.append(fg)
    text_fg = None
    for cand in styled:
        txt = "".join(c[0] for c in cand).strip()
        if txt and qtext.startswith(txt[: min(len(txt), 12)]) and len(txt) >= min(12, len(qtext)):
            text_fg = next((c[1] for c in cand if c[0].strip()), None)
            break
    selected = _pick_selected(bgs, fgs, _panel_bg(ansi), text_fg)
    free = next((k for k, lab in enumerate(labels) if OPENCODE_Q_FREE_RE.match(lab) or FREE_RE.match(lab)), None)
    summary = [qtext[:LINE_MAX]]
    sig = hashlib.sha1("\n".join(summary + labels + descs).encode()).hexdigest()[:12]
    return {"kind": "question", "summary": summary, "options": labels, "labels": labels, "descs": descs, "selected": selected,
            "free": free, "sig": sig, "axis": "v", "agent": "opencode"}


CLAUDE_Q_RE = re.compile(r"^\s*Do you want to\b.*\?\s*$")
CLAUDE_OPT_RE = re.compile(r"^\s*(❯)?\s*(\d+)\.\s+(.*\S)\s*$")
CLAUDE_RULE_RE = re.compile(r"^[\s─╌━-]{8,}$")


def classify_claude(label, taken):
    """Map a Claude Code option to one of our three buttons, or keep its own words (so no button is offered)."""
    l = label.lower()
    if l.startswith("no"):
        name = "Reject"
    elif l.startswith("yes"):
        if "auto mode" in l:
            return label                                    # switching modes is not an approval of this request
        always = any(w in l for w in ("don't ask", "do not ask", "always", "accept edits", "this session", "from this project", "allow all"))
        name = "Allow always" if always else "Allow once"
    else:
        return label
    return label if name in taken else name


CLAUDE_TRUST_RE = re.compile(r"Is this a project you created or one you trust|^\s*Trust this (?:folder|repository)\?")   # old and new (2026-12) wording; "repository" when opened from a git worktree
CLAUDE_TRUST_OPT_RE = re.compile(r"^\s*(❯)?\s*((?:Yes|No)\b.*\S)\s*$")


def parse_claude_trust(plain):
    """Claude Code's first-run question for a new folder ("Is this a project you created or one you trust?"): an unnumbered list, Enter to confirm."""
    lines = plain.splitlines()
    q = next((i for i, l in enumerate(lines) if CLAUDE_TRUST_RE.search(l)), None)
    if q is None:
        return None
    labels, selected = [], None
    for l in lines[q + 1:]:
        if re.search(r"enter to confirm|esc to cancel", l, re.I):
            break
        m = CLAUDE_TRUST_OPT_RE.match(l)
        if m:
            if m.group(1):
                selected = len(labels)
            labels.append(m.group(2).strip())
    if len(labels) < 2:
        return None
    folder = next((lines[i + 1].strip() for i, l in enumerate(lines) if ("Accessing workspace" in l or CLAUDE_TRUST_RE.search(l)) and i + 1 < len(lines)
                   and lines[i + 1].strip().startswith(("/", "~"))), "")
    taken, options = set(), []
    for lab in labels:
        name = classify_claude(lab, taken)
        taken.add(name)
        options.append(name)
    summary = ["Claude Code asks whether to trust this folder", folder[:200]] if folder else ["Claude Code asks whether to trust this folder"]
    sig = hashlib.sha1("\n".join(summary + labels).encode()).hexdigest()[:12]
    return {"summary": summary, "options": options, "selected": selected, "sig": sig, "axis": "v", "agent": "claude"}


def parse_claude_prompt(plain):
    trust = parse_claude_trust(plain)
    if trust:
        return trust
    return _parse_claude_numbered(plain)


def _parse_claude_numbered(plain):
    """Detect a Claude Code approval ("Do you want to ...?" followed by a numbered list with a ❯ marker).

    Navigation is up/down then Enter, so the count must be exact: wrapped option labels are joined, and
    anything that does not look like a clean 1..n list is refused (returns None) rather than guessed.
    """
    lines = plain.splitlines()
    q = max((i for i, l in enumerate(lines) if CLAUDE_Q_RE.match(l)), default=None)
    if q is None:
        return None
    labels, selected, i = [], None, q + 1
    while i < len(lines):
        m = CLAUDE_OPT_RE.match(lines[i])
        if m:
            if int(m.group(2)) != len(labels) + 1:
                return None                                 # not a clean 1..n list
            if m.group(1):
                selected = len(labels)
            labels.append(m.group(3).strip())
        elif labels and lines[i].strip() and re.match(r"^\s{3,}\S", lines[i]) and not re.match(r"^\s*Esc to", lines[i]):
            labels[-1] += " " + lines[i].strip()            # a long label wrapped onto the next line
        elif lines[i].strip() and labels:
            break
        elif labels and not lines[i].strip():
            break
        i += 1
    if len(labels) < 2:
        return None
    taken, options = set(), []
    for lab in labels:
        name = classify_claude(lab, taken)
        taken.add(name)
        options.append(name)
    start = max((j for j in range(q) if lines[j].lstrip().startswith("─") and CLAUDE_RULE_RE.match(lines[j])), default=-1)
    detail = []
    for l in lines[start + 1:q]:
        l = l.strip()
        if l and not CLAUDE_RULE_RE.match(l) and not l.startswith("Tip:"):
            detail.append(l[:600])
    summary = [lines[q].strip()[:600]] + detail[:11]
    sig = hashlib.sha1("\n".join(summary + labels).encode()).hexdigest()[:12]
    return {"summary": summary, "options": options, "selected": selected, "sig": sig, "axis": "v", "agent": "claude"}


LINE_MAX, SUMMARY_MAX = 600, 12                             # enough to read a long command whole before approving it

CODEX_Q_RE = re.compile(r"^\s*(Would you like to .*\?|Trust this folder\?.*)\s*$")
CODEX_OPT_RE = re.compile(r"^\s*(›)?\s*(\d+)\.\s+(.*\S)\s*$")
CODEX_KEY_RE = re.compile(r"\s+\((?:y|p|a|n|esc|enter)\)$")


def _paragraphs(lines):
    """Screen lines -> paragraphs: wrapped lines joined back together, blank lines separate."""
    out, cur = [], []
    for l in lines:
        t = l.strip()
        if not t:
            if cur:
                out.append(" ".join(cur))
                cur = []
            continue
        cur.append(t)
    if cur:
        out.append(" ".join(cur))
    return [p[:LINE_MAX] for p in out][:SUMMARY_MAX]


def _numbered(lines, start, marker):
    """A clean 1..n option list from `start`: (labels, selected, index after the list) or None. Wrapped labels are joined."""
    labels, selected, i = [], None, start
    while i < len(lines) and not lines[i].strip():
        i += 1
    while i < len(lines):
        m = CODEX_OPT_RE.match(lines[i].replace("❯", "›"))
        if m and int(m.group(2)) == len(labels) + 1:
            if m.group(1):
                selected = len(labels)
            labels.append(m.group(3).strip())
        elif m:
            return None
        elif labels and re.match(r"^\s{4,}\S", lines[i]) and not re.search(r"to (confirm|cancel|navigate|submit|select)", lines[i]):
            labels[-1] += " " + lines[i].strip()
        else:
            break
        i += 1
    return (labels, selected, i) if len(labels) >= 2 else None


def parse_codex_prompt(plain):
    """Codex approvals ("Would you like to run the following command?", edits, permissions) and its folder-trust question.
    The highlighted option is marked with ›. Options keep their words; the key hint in brackets is dropped."""
    lines = plain.splitlines()
    q = max((i for i, l in enumerate(lines) if CODEX_Q_RE.match(l)), default=None)
    if q is None:
        return None
    first = next((i for i in range(q + 1, len(lines)) if CODEX_OPT_RE.match(lines[i])), None)
    if first is None:
        return None
    got = _numbered(lines, first, "›")
    if not got:
        return None
    labels, selected, _ = got
    labels = [CODEX_KEY_RE.sub("", x) for x in labels]
    if CODEX_Q_RE.match(lines[q]).group(1).startswith("Trust"):          # the trust paragraph starts on the question line and wraps
        body = _paragraphs(lines[q:first])
        folder = next((lines[j + 1].strip() for j in range(max(0, q - 6), q) if "Folder access" in lines[j] and j + 1 < len(lines)), "")
        summary = ["Codex asks whether to trust this folder"] + ([folder] if folder else []) + body
        names = ["Allow once" if x.lower().startswith("trust") else "Reject" if x.lower().startswith("back") else x for x in labels]
    else:
        summary = [lines[q].strip()] + _paragraphs(lines[q + 1:first])
        taken, names = set(), []
        for lab in labels:
            n = classify_claude(lab, taken)
            taken.add(n)
            names.append(n)
    summary = summary[:SUMMARY_MAX]
    sig = hashlib.sha1("\n".join(summary + labels).encode()).hexdigest()[:12]
    return {"summary": summary, "options": names, "labels": labels, "selected": selected, "sig": sig, "axis": "v", "agent": "codex"}


FREE_RE = re.compile(r"^(Type something|None of the above|Other\b|Something else|Chat about this)", re.I)
QUESTION_FOOT_RE = re.compile(r"(↑/↓|to navigate).*(to select|to submit)|enter to (select|submit)", re.I)


def parse_question(plain):
    """A question with choices (Claude's AskUserQuestion, and the same shape from other agents): the question, its options
    with their descriptions, which is highlighted, and which option takes a typed answer. None if not showing one."""
    lines = plain.splitlines()
    foot = max((i for i, l in enumerate(lines) if QUESTION_FOOT_RE.search(l)), default=None)
    if foot is None:
        return None
    first = None
    for i in range(foot - 1, max(-1, foot - 60), -1):
        m = CODEX_OPT_RE.match(lines[i].replace("❯", "›"))
        if m and m.group(2) == "1":
            first = i
            break
    if first is None:
        return None
    labels, descs, selected, i = [], [], None, first
    while i < foot:
        l = lines[i]
        m = CODEX_OPT_RE.match(l.replace("❯", "›"))
        if m and int(m.group(2)) == len(labels) + 1:
            if m.group(1):
                selected = len(labels)
            labels.append(m.group(3).strip())
            descs.append("")
        elif m:
            return None
        elif labels and l.strip():
            descs[-1] = (descs[-1] + " " + l.strip()).strip()[:LINE_MAX]
        i += 1
    if len(labels) < 2 or selected is None:
        return None
    above = [l.strip() for l in lines[max(0, first - 12):first] if l.strip() and not CLAUDE_RULE_RE.match(l)]
    header = next((re.sub(r"^Ask\s*·\s*", "", a) for a in reversed(above) if a.startswith("Ask")), "")
    qtext = next((a for a in reversed(above) if not a.startswith("Ask") and not a.startswith("☐") and not a.startswith("☒")), "")
    free = next((k for k, lab in enumerate(labels) if FREE_RE.match(lab)), None)
    summary = [x for x in (qtext[:LINE_MAX], header[:200]) if x]
    sig = hashlib.sha1("\n".join(summary + labels + descs).encode()).hexdigest()[:12]
    return {"kind": "question", "summary": summary, "options": labels, "labels": labels, "descs": descs, "selected": selected,
            "free": free, "sig": sig, "axis": "v", "agent": "question"}


# Codex can ask while it goes on working. The question then waits folded up under this line, and shift+left opens it.
CODEX_WAITS_RE = re.compile(r"^\s*• Queued follow-up inputs\s*$")
CODEX_FOLDED_RE = re.compile(r"^\s*\? (\d+) questions?\b")
CODEX_OPEN_FOOT_RE = re.compile(r"enter submit\b.*\bskip\b")
CODEX_UNFOLD, CODEX_BACK = ["shift+left"], ["shift+right"]


def _bare(s):
    """Words without any spaces, so a wrapped line on a screen equals the same line in a record."""
    return re.sub(r"\s+", "", s or "")


def codex_ask(title, options):
    """One of those questions as a prompt. Codex always takes a typed answer too, as its last option."""
    labels = [str(o)[:300] for o in options][:8] + ["Other"]
    title = str(title).strip()
    sig = hashlib.sha1("\n".join(_bare(x) for x in [title] + labels).encode()).hexdigest()[:12]
    return {"kind": "question", "summary": [title[:LINE_MAX]], "options": labels, "labels": list(labels), "descs": [""] * len(labels),
            "selected": 0, "free": len(labels) - 1, "sig": sig, "axis": "v", "agent": "codex", "folded": True}


def codex_asking(plain):
    """What of such questions is on screen: how many wait folded up, the opened one as a prompt, or None if there are none."""
    lines = plain.splitlines()
    top = max((i for i, l in enumerate(lines) if CODEX_WAITS_RE.match(l)), default=None)
    if top is None:
        return None
    foot = next((i for i in range(top + 1, len(lines)) if CODEX_OPEN_FOOT_RE.search(lines[i])), None)
    if foot is None:
        return next((int(m[1]) for m in map(CODEX_FOLDED_RE.match, lines[top + 1:]) if m), None)
    body = [l for l in lines[top + 1:foot] if not re.match(r"^\s*\d+ of \d+\s*$", l)]
    first = next((i for i, l in enumerate(body) if CODEX_OPT_RE.match(l)), None)
    if first is None:                                           # only a typed answer: the last line is where it goes
        words = [l.strip() for l in body if l.strip()]
        return codex_ask(" ".join(words[:-1]), []) if len(words) >= 2 else None
    got = _numbered(body, first, "›")
    title = " ".join(l.strip() for l in body[:first] if l.strip())
    if not got or got[1] is None or not title:
        return None
    return dict(codex_ask(title, got[0][:-1]), selected=got[1])


def codex_prompt(plain, waiting):
    """The question Codex is waiting on, or None. `waiting` gives the unanswered ones from its own record, oldest first:
    folded up, the screen only says how many there are."""
    seen = codex_asking(plain)
    if not isinstance(seen, int):
        return seen
    asked = waiting()[-seen:]                                   # one that was skipped stays in the record, but the screen doesn't count it
    return codex_ask(asked[0]["title"], asked[0]["options"]) if asked else None


def answer_codex(pr, choice, index, text, press, look):
    """Open the question, make sure it is the one that was answered, answer it, and go back to the message box.
    press(steps) -> (ok, said); look() -> the screen. Returns (ok, said)."""
    if keys_for_answer(pr, choice, index, text)[0] is None:
        return False, keys_for_answer(pr, choice, index, text)[1]
    now, ours = codex_asking(look()), False
    for _ in range(6):                                          # several can wait: go on to the right one
        if isinstance(now, dict) and now["sig"] == pr["sig"]:
            break
        ok, said = press([("keys", CODEX_UNFOLD)])
        if not ok:
            return ok, said
        ours, now = True, codex_asking(look())
        if now is None:
            break
    if not isinstance(now, dict) or now["sig"] != pr["sig"]:
        if ours and isinstance(now, dict):
            press([("keys", CODEX_BACK)])
        return False, "Couldn't open that question on its screen. Answer it in the pane."
    ok, said = press(keys_for_answer(now, choice, index, text)[0])
    if ok and isinstance(codex_asking(look()), dict):           # the next question opened: a message must not end up in it
        press([("keys", CODEX_BACK)])
    return ok, said


def parse_prompt(plain, ansi, waiting=None):
    """Detect a permission prompt or a question from any supported agent. None if the pane isn't showing one."""
    return (parse_opencode_question(plain, ansi) or parse_opencode_prompt(plain, ansi) or parse_claude_prompt(plain)
            or parse_codex_prompt(plain) or codex_prompt(plain, waiting or (lambda: [])) or parse_question(plain))


TEXT_MAX = 500


def keys_for_answer(pr, choice, index=None, text=None):
    """Steps that answer a question: [("keys", [...]) | ("text", "...")]. choice "option" picks option `index`;
    choice "text" moves to the type-your-own option, types `text` and submits. Returns (steps, None) or (None, why)."""
    if pr.get("kind") != "question":
        return None, "that is a permission prompt, not a question: answer it with once or reject"
    if pr.get("selected") is None:
        return None, "Could not tell which option is highlighted; answer it in the pane."
    if choice == "option":
        if not isinstance(index, int) or not 0 <= index < len(pr["options"]):
            return None, "no such option"
        if pr.get("free") == index:
            return None, "that option takes a typed answer: send the text instead"
        target, tail = index, []
    elif choice == "text":
        if pr.get("free") is None:
            return None, "this question has no option for a typed answer"
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX or any(ord(c) < 32 for c in text):
            return None, "the answer must be one line of text"
        target, tail = pr["free"], [("text", text.strip())]
    else:
        return None, "bad choice"
    delta = target - pr["selected"]
    moves = ["down"] * delta if delta > 0 else ["up"] * -delta
    steps = ([("keys", moves)] if moves else []) + tail + [("keys", ["enter"])]
    return steps, None


def keys_for_choice(pr, choice):
    """Key presses that answer prompt `pr` with `choice` ("once" or "reject"; "always" too if offered). Returns (keys, None) or (None, why)."""
    want = OPTION_NAMES.get(choice)
    if not want:
        return None, "bad choice"
    if pr.get("kind") == "question":
        return None, "that is a question: pick one of its options or type an answer"
    if want not in pr["options"] or pr["selected"] is None:
        return None, "Could not tell which option is highlighted; answer it in the pane."
    delta = pr["options"].index(want) - pr["selected"]
    fwd, back = ("down", "up") if pr.get("axis") == "v" else ("right", "left")        # Claude Code's list is vertical, OpenCode's is a row
    return ([fwd] * delta if delta > 0 else [back] * -delta) + ["enter"], None

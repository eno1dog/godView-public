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


OPENCODE_ROW_RE = re.compile(r"^(\d+)\.\s+(?:\[(.)\]\s+)?(\S.*)$")
OPENCODE_FOOT_RE = re.compile(r"\benter (?:submit|confirm|toggle)\b.*\besc dismiss\b")


def parse_opencode_dialog(plain, ansi):
    """OpenCode 2.5's question dialog as it is drawn beside a ┃: "Questions", tabs if there are several, the question, numbered
    options with their descriptions on the lines below, [ ] in front where several may be picked, and a last page that submits.
    The highlighted one is only told by its colour, so without colours `selected` is None (never guessed)."""
    rows = []                                                   # (text, colour of its first letter, colours by column)
    for raw in ((ansi or "") if "Questions" in (ansi or "") else plain).splitlines():
        chars = _run_chars(_ansi_runs(raw))
        text = "".join(c[0] for c in chars)
        if text.lstrip()[:1] not in ("┃", "│"):
            rows.append(None)
            continue
        at = text.index(text.lstrip()[0]) + 1
        rows.append((text[at:].rstrip().rstrip("█").rstrip(), chars[at:]))
    foot = max((i for i, r in enumerate(rows) if r and OPENCODE_FOOT_RE.search(r[0])), default=None)
    head = max((i for i, r in enumerate(rows[:foot or 0]) if r and r[0].strip() == "Questions"), default=None)
    if foot is None or head is None or any(r is None for r in rows[head:foot]):
        return None
    body = [r for r in rows[head + 1:foot] if r[0].strip()]
    tabs = bool(re.search(r"⇆ tab|\btab\b", rows[foot][0]))
    if tabs:
        body = body[1:]                                         # the row of tabs
    first = next((i for i, r in enumerate(body) if re.match(r"1\.\s", r[0].strip())), None)
    if first is None:
        if not tabs or not body or "select" in rows[foot][0]:
            return None
        said = [r[0].strip()[:LINE_MAX] for r in body][:SUMMARY_MAX - 1]     # the last page: what was answered
        return _question(["Send these answers?"] + said, ["Submit answers"], [""], 0, None, "opencode", tabs=True, review=True,
                         done=not any(x.endswith("(not answered)") for x in said))
    title = " ".join(r[0].strip() for r in body[:first])
    if not title:
        return None
    ink = next((c[1] for c in body[0][1] if c[0].strip()), None)
    labels, descs, fgs, checked, multi = [], [], [], [], False
    for text, chars in body[first:]:
        m = OPENCODE_ROW_RE.match(text.strip())
        if m and int(m[1]) == len(labels) + 1:
            multi = multi or m[2] is not None
            if (m[2] or " ") != " ":
                checked.append(len(labels))
            labels.append(m[3].strip())
            descs.append("")
            fgs.append(next((c[1] for c in chars if c[0].strip()), None))       # the number: a ticked box has its own colour
        elif labels:
            descs[-1] = (descs[-1] + " " + text.strip()).strip()[:LINE_MAX]
    if len(labels) < 2:
        return None
    # two of them look alike whichever is chosen, so compare with the plain numbers' colour: every row but one has it, and it is a grey
    selected = _pick_selected([None] * len(fgs), fgs)
    if selected is None and len(fgs) == 2 and None not in fgs and fgs[0] != fgs[1]:
        words = [next((c[1] for c in chars[text.index(".") + 1:] if c[0].isalnum()), None) for text, chars in body[first:] if OPENCODE_ROW_RE.match(text.strip())]
        odd = [i for i, w in enumerate(words) if w != ink]
        selected = odd[0] if len(odd) == 1 else None
    free = next((k for k, lab in enumerate(labels) if OPENCODE_Q_FREE_RE.match(lab)), None)
    return _question([title[:LINE_MAX]], labels, descs, selected, free, "opencode", tabs=tabs, multi=multi, checked=checked)


def _question(summary, labels, descs, selected, free, agent, tabs=False, multi=False, checked=(), review=False, done=True):
    """A question as the hub passes it on. `multi`: several may be picked, `checked` are now. `tabs`: it is one of several, and a
    last page sends them all; `review` is that page, `done` whether everything on it is answered."""
    sig = hashlib.sha1("\n".join([*summary, *labels, *descs]).encode()).hexdigest()[:12]
    out = {"kind": "question", "summary": summary, "options": list(labels), "labels": list(labels), "descs": list(descs), "selected": selected,
           "free": free, "sig": sig, "axis": "v", "agent": agent}
    if multi:
        out.update(multi=True, checked=list(checked))
    if tabs:
        out["tabs"] = True
    if review:
        out.update(review=True, done=done)
    return out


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
    below = [(l, next((x.strip() for x in lines[i + 1:] if x.strip()), "")) for i, l in enumerate(lines)]      # the next line that says something
    folder = next((x for l, x in below if ("Accessing workspace" in l or CLAUDE_TRUST_RE.search(l)) and x.startswith(("/", "~"))), "")
    taken, options = set(), []
    for lab in labels:
        name = classify_claude(lab, taken)
        taken.add(name)
        options.append(name)
    summary = ["Claude Code asks whether to trust this folder", folder[:200]] if folder else ["Claude Code asks whether to trust this folder"]
    sig = hashlib.sha1("\n".join(summary + labels).encode()).hexdigest()[:12]
    return {"summary": summary, "options": options, "selected": selected, "sig": sig, "axis": "v", "agent": "claude"}


def parse_claude_prompt(plain):
    first = parse_claude_trust(plain) or parse_claude_blocked(plain)
    if first:
        return first
    return parse_claude_plan(plain) or _parse_claude_numbered(plain)


RISKS = [(re.compile(p, re.I), why) for p, why in (
    (r"\brm\s+(?:-\S+\s+)*-(?:[a-z]*[rf]|-recursive|-force)", "deletes files for good"),
    (r"\bfind\b.*\s-delete\b|\bshred\b|\bgit\s+clean\s+-\w*f", "deletes files for good"),
    (r"\bgit\b.*\bpush\b.*(?:\s--force|\s--mirror|\s--delete|\s-\w*[fd]\b|\s\+\S)", "overwrites or deletes what is on the server"),
    (r"\bgit\b.*\breset\b.*--hard|\bgit\b.*\bbranch\b.*\s(?-i:-D)\b|\bgit\s+stash\s+(?:clear|drop)", "throws away work"),
    (r"\b(?:curl|wget)\b.*\|\s*(?:sudo\s+)?(?:\S*/)?(?:(?:ba|z|da)?sh|python\d?|node|perl|ruby)\b|\b(?:ba|z)?sh\b\s+(?:-c\s+)?.?(?:<\(|\$\()\s*(?:curl|wget)", "runs a script straight from the internet"),
    (r"\b(?:sudo|doas)\b", "runs as the computer's administrator"),
    (r"\bmkfs|\bdd\b.*\bof=|\bdiskutil\s+(?:erase|partition)|>\s*/dev/(?:sd|disk|nvme)", "can wipe a disk"),
    (r"\b(?:drop\s+(?:table|database|schema)|truncate\s+table)\b", "deletes data from a database"),
    (r"\bterraform\b.*\bdestroy\b|\bkubectl\b.*\bdelete\b|\bgh\s+repo\s+delete\b", "takes down something that runs"))]


def risk(pr):
    """Why allowing this needs a second yes, or None. A few things that can't be undone, not everything that changes something."""
    if not pr or "Allow once" not in (pr.get("options") or []):
        return None
    text = " ".join(str(x) for x in pr.get("summary") or [])            # a long command is cut into lines there
    return next((why for r, why in RISKS if r.search(text)), None)


def second_yes(pr, args):
    """The reason to ask again, when who answers can ask (it sends "sure") and hasn't. Older pages and apps don't send it: as before."""
    if "sure" not in args or args.get("sure") is True or args.get("choice") == "reject":
        return None
    options, i = (pr or {}).get("options") or [], args.get("index")
    if args.get("choice") == "option" and isinstance(i, int) and 0 <= i < len(options) and options[i] == "Reject":
        return None
    return risk(pr)


BLOCKED = "Auto mode blocked this. Run it anyway?"                 # first line of the summary; rules.py never answers one that starts so
CARD_KEY_RE = re.compile(r"((?:ctrl|alt)\+\w(?: \w)?) (always|once|deny)\b")
CARD_NAMES = {"once": "Allow once", "always": "Allow always", "deny": "Reject"}
BLOCKED_LIST_RE = re.compile(r"^\s*Permissions\s+Recently blocked\b")
BLOCKED_ROW_RE = re.compile(r"^\s*❯\s*\d+\.\s*[✘✔]\s*(\S.*?)(?:\s{2,}(\S.*))?$")


def is_block(pr):
    """Claude Code's own check said no to this one: only the person may say yes."""
    return bool(pr) and (pr.get("summary") or [""])[0] == BLOCKED


def _blocked(detail, chords):
    summary = [BLOCKED] + [d[:LINE_MAX] for d in detail if d][:SUMMARY_MAX - 1]
    options = [n for n in ("Allow once", "Allow always", "Reject") if n in chords]
    sig = hashlib.sha1("\n".join(summary + options).encode()).hexdigest()[:12]
    return {"summary": summary, "options": options, "selected": options.index("Reject"), "chords": chords, "sig": sig, "axis": "v", "agent": "claude"}


def parse_claude_blocked(plain):
    """What auto mode blocked and Claude can't do without: a card right above the message box, answered with a chord (ctrl+x o) and not with
    arrows. The agent counts as finished in its terminal while this is there, so it is easy to miss. Also /permissions, Recently blocked."""
    lines = [l.rstrip() for l in (plain or "").splitlines() if l.strip()]
    top = max((i for i, l in enumerate(lines) if l.startswith("╭ Run anyway?")), default=None)
    if top is not None:
        foot = next((i for i in range(top + 1, len(lines)) if lines[i].startswith("╰")), None)
        box = next((i for i in range(foot or len(lines), len(lines)) if CLAUDE_RULE_RE.match(lines[i])), None)
        if box is None or any(not re.match(r"\s{2,}\S", l) for l in lines[foot + 1:box]) or not lines[box + 1:] or not lines[box + 1].startswith("❯"):
            return None                                         # only the one above the message box is alive; in the text it is a quote
        chords = {CARD_NAMES[what]: keys.split() for keys, what in CARD_KEY_RE.findall(" ".join(l.strip("╰│ ") for l in lines[foot:box]))}
        if not {"Allow once", "Reject"} <= set(chords):
            return None
        why = re.sub(r"^╭ Run anyway\?\s*(?:Auto mode blocked it:?\s*)?", "", lines[top])
        body = [l.lstrip("│").strip() for l in lines[top + 1:foot]]
        said = next((i for i, l in enumerate(body) if l.startswith("Claude says:")), 0)
        why, body = " ".join([why, *body[:said]]).strip(), body[said:]                 # a narrow terminal breaks the reason over two lines
        return _blocked(([f"Why: {why}"] if why else []) + body, chords)
    head = max((i for i, l in enumerate(lines) if BLOCKED_LIST_RE.match(l)), default=None)
    if head is None or "r to retry" not in lines[-1] or "esc to close" not in lines[-1]:
        return None                                             # one is already marked there: that is for whoever marked it to finish
    row = next((BLOCKED_ROW_RE.match(l) for l in lines[head:] if BLOCKED_ROW_RE.match(l)), None)
    marks = [i for i in range(head, len(lines)) if CLAUDE_RULE_RE.match(lines[i])]
    if not row or len(marks) < 2:
        return None
    command = [l.strip() for l in lines[marks[-2] + 1:marks[-1]]]
    return _blocked([row.group(1)] + command, {"Allow once": ["r", "esc"], "Reject": ["esc"]}) if command else None


CLAUDE_PLAN_RE = re.compile(r"^\s*Would you like to proceed\?\s*$")


def parse_claude_plan(plain):
    """Claude Code shows a plan and asks whether to go ahead. More than a yes or no (in which mode, or what to change), so it is
    a question: its options by their own words, the last one typed."""
    lines = plain.splitlines()
    q = max((i for i, l in enumerate(lines) if CLAUDE_PLAN_RE.match(l)), default=None)
    if q is None or not any("esc to cancel" in l for l in lines[q:]):
        return None
    got = _numbered([l for l in lines[q + 1:] if "to approve with this feedback" not in l], 0, "›")
    if not got or got[1] is None:
        return None
    top = max((i for i in range(q) if "Here is Claude's plan" in lines[i]), default=-1)
    body = [l.strip() for l in lines[top + 1:q] if l.strip() and not CLAUDE_RULE_RE.match(l)]
    packed = []
    for l in body if top >= 0 else body[-20:]:                  # few entries reach the phone, so short lines share one
        if packed and len(packed[-1]) + len(l) < LINE_MAX - 1:
            packed[-1] += "\n" + l
        else:
            packed.append(l[:LINE_MAX])
    labels = got[0]
    free = next((k for k, lab in enumerate(labels) if re.match(r"Tell Claude|No, keep planning", lab)), None)
    return _question((["Claude has a plan. Go ahead with it?"] + packed)[:SUMMARY_MAX], labels, [""] * len(labels), got[1], free, "question")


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
    return {"summary": summary, "options": options, "labels": labels, "selected": selected, "sig": sig, "axis": "v", "agent": "claude"}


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
QUESTION_FOOT_RE = re.compile(r"(↑/↓|to navigate).*(to select|to submit|to toggle|to confirm)|enter to (select|submit)", re.I)
QUESTION_TOP_RE = re.compile(r"^\s*(?:Ask\b|[☐☒])")
QUESTION_BOX_RE = re.compile(r"^\[(.)\]\s+")
QUESTION_NEXT_RE = re.compile(r"^\s*(❯)?\s*(Next|Submit)\s*$")


def parse_question(plain):
    """A question with choices (Claude's AskUserQuestion, and the same shape from other agents): the question, its options
    with their descriptions, which is highlighted, and which option takes a typed answer. Several can be asked at once (tabs, and
    a last page that sends them), and several may be picked ([ ] in front, and a Next or Submit below, which counts as the row
    after the last option). None if not showing one."""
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
    labels, descs, selected, checked, multi, i = [], [], None, [], False, first
    while i < foot:
        l = lines[i]
        m, go = CODEX_OPT_RE.match(l.replace("❯", "›")), QUESTION_NEXT_RE.match(l) if multi else None
        if go:
            if go[1]:
                selected = len(labels)
            break
        if m and int(m.group(2)) == len(labels) + 1:
            if m.group(1):
                selected = len(labels)
            label = m.group(3).strip()
            box = QUESTION_BOX_RE.match(label)
            if box:
                multi, label = True, label[box.end():]
                if box[1] != " ":
                    checked.append(len(labels))
            labels.append(label)
            descs.append("")
        elif m:
            return None
        elif labels and l.strip():
            descs[-1] = (descs[-1] + " " + l.strip()).strip()[:LINE_MAX]
        i += 1
    if len(labels) < 2 or selected is None:
        return None
    top = max((k for k in range(max(0, first - 40), first) if QUESTION_TOP_RE.match(lines[k]) or CLAUDE_RULE_RE.match(lines[k])), default=None)
    head = lines[top].strip() if top is not None and QUESTION_TOP_RE.match(lines[top]) else ""
    tabs = bool(re.match(r"Ask\s{2,}", head))
    said = _paragraphs(lines[(top + 1 if top is not None else max(0, first - 12)):first])
    if labels[0] == "Submit answers":                           # the last page: what was answered, a line each
        said = [l.strip()[:LINE_MAX] for l in lines[(top or 0) + 1:first] if l.strip()][:SUMMARY_MAX - 1]
        return _question(["Send these answers?"] + said, labels, descs, selected, None, "question", tabs=True, review=True,
                         done=not any(x.endswith("Not answered") for x in said))
    if top is None:
        said = said[-1:]                                        # no heading to start from: only what is right above the options
    header = "" if tabs else re.sub(r"^(?:Ask\s*·|[☐☒])\s*", "", head)
    free = next((k for k, lab in enumerate(labels) if FREE_RE.match(lab)), None)
    return _question([x for x in (*said, header[:200]) if x][:SUMMARY_MAX], labels, descs, selected, free, "question", tabs=tabs, multi=multi, checked=checked)


CODEX_NOTICE_RE = re.compile(r"^\W*Update available\b\W*(.*?)\s*$")


def parse_codex_notice(plain):
    """Codex starts with "Update available" when it is behind, and waits there before it takes a message."""
    lines = plain.splitlines()
    q = max((i for i, l in enumerate(lines) if CODEX_NOTICE_RE.match(l)), default=None)
    foot = next((i for i in range((q or 0) + 1, len(lines)) if re.search(r"\benter continue\b.*\besc skip\b", lines[i])), None)
    first = next((i for i in range((q or 0) + 1, foot or 0) if CODEX_OPT_RE.match(lines[i])), None)
    got = _numbered(lines[:foot], first, "›") if q is not None and first is not None else None
    if not got or got[1] is None:
        return None
    return _question([("Codex has an update: " + CODEX_NOTICE_RE.match(lines[q])[1]).rstrip(": ")], got[0], [""] * len(got[0]), got[1], None, "codex")


# Codex can ask while it goes on working. The question then waits folded up under this line, and shift+left opens it.
CODEX_WAITS_RE = re.compile(r"^\s*• Queued follow-up inputs\s*$")
CODEX_FOLDED_RE = re.compile(r"^\s*\? (\d+) questions?\b")
CODEX_OPEN_FOOT_RE = re.compile(r"enter submit\b.*\bskip\b")
CODEX_UNFOLD, CODEX_BACK = ["shift+left"], ["shift+right"]


def _bare(s):
    """Words without any spaces, so a wrapped line on a screen equals the same line in a record."""
    return re.sub(r"\s+", "", s or "")


def codex_ask(title, options):
    """One of those questions as a prompt. Codex always takes a typed answer too, as its last option. An option's first line is its
    name and the rest describes it."""
    full = [str(o)[:LINE_MAX] for o in options][:8] + ["Other"]
    title = str(title).strip()
    sig = hashlib.sha1("\n".join(_bare(x) for x in [title] + full).encode()).hexdigest()[:12]
    parts = [re.split(r"\s*\n\s*| — ", x.strip(), maxsplit=1) for x in full]
    labels = [p[0][:300] for p in parts]
    return {"kind": "question", "summary": [title[:LINE_MAX]], "options": labels, "labels": list(labels), "descs": [" ".join(p[1].split()) if len(p) > 1 else "" for p in parts],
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
    if isinstance(seen, dict):                                  # opened: its record still tells a name from its description
        kept = next((k for k in (codex_ask(q["title"], q["options"]) for q in waiting()) if k["sig"] == seen["sig"]), None)
        return dict(kept, selected=seen["selected"]) if kept else seen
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
    return (parse_opencode_dialog(plain, ansi) or parse_opencode_question(plain, ansi) or parse_opencode_prompt(plain, ansi) or parse_claude_prompt(plain)
            or parse_codex_prompt(plain) or codex_prompt(plain, waiting or (lambda: [])) or parse_codex_notice(plain) or parse_question(plain))


def waits(plain):
    """Whether a screen that its terminal calls idle is really a question: herdr doesn't know every form of them."""
    last = next((l for l in reversed((plain or "").splitlines()) if l.strip() and not l.startswith("─")), "")     # a named chat has its name in a line below
    return ("esc to cancel" in last and parse_question(plain) is not None) or parse_claude_blocked(plain) is not None or unknown_menu(plain)


def unknown_menu(plain):
    """Claude shows a numbered choice this file doesn't know (its first start, or a newer version): one marked "❯ 1.", others around it, and no
    message box below. What is typed in the message box, or sent earlier, can look like it: there a line is right above, or a later ❯ follows."""
    lines = [l for l in (plain or "").splitlines() if l.strip()][-30:]
    at = max((i for i, l in enumerate(lines) if l.lstrip().startswith("❯")), default=None)
    if not at or not CLAUDE_OPT_RE.match(lines[at]) or CLAUDE_RULE_RE.match(lines[at - 1]):
        return False
    near = [CLAUDE_OPT_RE.match(l) for l in lines[max(0, at - 9):at + 10]]
    n = [int(m.group(2)) for m in near if m]
    return len(n) >= 2 and n == list(range(n[0], n[0] + len(n)))


TEXT_MAX = 500


def keys_for_answer(pr, choice, index=None, text=None, indexes=None):
    """Steps that answer a question: [("keys", [...]) | ("text", "...")]. choice "option" picks option `index`; "options" picks all
    of `indexes` (where several may be picked), and `text` with it if given; "text" moves to the type-your-own option, types
    `text` and submits. Returns (steps, None) or (None, why)."""
    if pr.get("kind") != "question":
        return None, "that is a permission prompt, not a question: answer it with once or reject"
    if pr.get("selected") is None:
        return None, "Could not tell which option is highlighted; answer it in the pane."
    free, multi = pr.get("free"), bool(pr.get("multi"))
    if choice == "option":
        indexes = [index]
    elif choice == "text":
        indexes = pr.get("checked") or [] if multi else []
    elif choice != "options" or not isinstance(indexes, list):
        return None, "bad choice"
    if any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(pr["options"]) for i in indexes):
        return None, "no such option"
    if choice != "text" and free in indexes:
        return None, "that option takes a typed answer: send the text instead"
    if len(set(indexes)) > 1 and not multi:
        return None, "this question takes one answer"
    if choice == "option":
        text = None
    if choice == "text" or text is not None:
        if free is None:
            return None, "this question has no option for a typed answer"
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX or any(ord(c) < 32 for c in text):
            return None, "the answer must be one line of text"
    if not indexes and text is None:
        return None, "pick at least one"
    steps, at, opencode = [], pr["selected"], pr.get("agent") == "opencode"

    def go(to):
        nonlocal at
        if to != at:
            steps.append(("keys", ["down" if to > at else "up"] * abs(to - at)))
        at = to
    if multi:
        for i in range(len(pr["options"])):
            if i != free and (i in indexes) != (i in (pr.get("checked") or [])):
                go(i)
                steps.append(("keys", ["enter" if opencode else "space"]))
    elif text is None:
        go(indexes[0])
    if text is not None:
        go(free)
        steps += ([("keys", ["enter"])] if opencode else []) + [("text", text.strip())] + ([("keys", ["enter"])] if opencode or not multi else [])
    if multi and opencode:
        steps.append(("keys", ["tab"]))
    elif multi:
        go(len(pr["options"]))                                  # Next or Submit
        steps.append(("keys", ["enter"]))
    elif text is None:
        steps.append(("keys", ["enter"]))
    return steps, None


def _same_question(a, b, free):
    """Still that question: what was typed takes the place of the option for it."""
    cut = lambda x: [lab for i, lab in enumerate(x.get("labels") or x["options"]) if i != free]       # noqa: E731
    return bool(b) and a["summary"] == b["summary"] and cut(a) == cut(b)


def answer_checked(pr, steps, press, read):
    """Press the steps of an answer, but look at the screen before the one that confirms it: a program that is busy can miss a key,
    and then something else would be picked. read() -> the prompt on screen now. Returns (ok, said)."""
    if pr.get("chords"):                                        # its own keys for each answer: no highlight to follow
        return press(steps)
    if len(steps) == 1 and len(steps[0][1]) > 1:                # arrows and Enter in one go
        steps = [("keys", steps[0][1][:-1]), ("keys", steps[0][1][-1:])]
    if len(steps) == 1:
        return press(steps)
    free, typed = pr.get("free"), any(kind == "text" for kind, _ in steps)
    if pr.get("multi") or typed:                                # these know more than where the highlight is: see answer_several
        return press(steps)
    want = pr["selected"] + sum({"down": 1, "right": 1, "up": -1, "left": -1}[k] for k in steps[0][1])
    ok, said = press(steps[:-1])
    for _ in range(3):
        now = read() if ok else None
        if not ok or not _same_question(pr, now, free) or now.get("selected") is None:
            break
        if now["selected"] == want:
            return press(steps[-1:])
        by, (fwd, back) = want - now["selected"], ("down", "up") if pr.get("axis") == "v" else ("right", "left")
        ok, said = press([("keys", [fwd if by > 0 else back] * abs(by))])
    return (False, said) if not ok else (False, "Its screen didn't follow the keys, so nothing was confirmed. Look again.")


def answer_several(pr, indexes, text, press, read):
    """Tick exactly `indexes` (and type `text` with them), and go on only once the screen shows just that. Returns (ok, said)."""
    free, opencode, now, last = pr.get("free"), pr.get("agent") == "opencode", pr, "Its screen didn't follow the keys, so nothing was sent. Look again."
    want = sorted({*indexes, *([free] if text is not None else [])})
    for _ in range(4):
        have, at = now.get("checked") or [], now["selected"]
        wrote = text is None or (now["labels"][free] == text.strip() and free in have)
        if sorted(have) == want and wrote:
            break
        steps = []

        def go(to):
            nonlocal at
            if to != at:
                steps.append(("keys", ["down" if to > at else "up"] * abs(to - at)))
            at = to
        for i in range(len(pr["options"])):
            if (i in indexes) != (i in have) and i != free:
                go(i)
                steps.append(("keys", ["enter" if opencode else "space"]))
        if not wrote:
            if now["labels"][free] != pr["labels"][free]:
                return False, "Your own words didn't arrive whole, so nothing was sent. Answer it in the pane."
            go(free)
            steps += ([("keys", ["enter"])] if opencode else []) + [("text", text.strip())] + ([("keys", ["enter"])] if opencode else [])
        if not steps:
            return False, last
        ok, said = press(steps)
        if not ok:
            return ok, said
        now = read()
        if not _same_question(pr, now, free) or now.get("selected") is None:
            return False, last
    else:
        return False, last
    for _ in range(3):                                          # all set: on to the next question, or send
        by = len(pr["options"]) - now["selected"]
        ok, said = press([("keys", ["tab"])] if opencode else [("keys", ["down"] * by)] if by else [("keys", ["enter"])])
        if not ok:
            return ok, said
        now = read()
        if not _same_question(pr, now, free):
            return True, said
        if now.get("selected") is None or sorted(now.get("checked") or []) != want:
            return False, last
        if not opencode and by and now["selected"] == len(pr["options"]):
            press([("keys", ["enter"])])
            now = read()
            if not _same_question(pr, now, free):
                return True, said
    return False, last


def finish_answer(pr, press, look):
    """The last of several questions leads to a page that sends them all: send them, unless one there has no answer yet."""
    if not pr.get("tabs") or pr.get("review"):
        return
    now = parse_prompt(look(), "")
    if now and now.get("review") and now.get("done") and now.get("selected") == 0:
        press([("keys", ["enter"])])


def keys_for_choice(pr, choice):
    """Key presses that answer prompt `pr` with `choice` ("once" or "reject"; "always" too if offered). Returns (keys, None) or (None, why)."""
    want = OPTION_NAMES.get(choice)
    if not want:
        return None, "bad choice"
    if pr.get("kind") == "question":
        return None, "that is a question: pick one of its options or type an answer"
    if want in (pr.get("chords") or {}):
        return list(pr["chords"][want]), None
    if want not in pr["options"] or pr["selected"] is None:
        return None, "Could not tell which option is highlighted; answer it in the pane."
    delta = pr["options"].index(want) - pr["selected"]
    fwd, back = ("down", "up") if pr.get("axis") == "v" else ("right", "left")        # Claude Code's list is vertical, OpenCode's is a row
    return ([fwd] * delta if delta > 0 else [back] * -delta) + ["enter"], None

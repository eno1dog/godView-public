"""The One Box: the single input in the God View's header that speaks the assistant's grammar (godsimple).

One place to type, from the page: a request in plain words ("fix the login bug in weatherMaps") or a
command ("stop docs", "jump 3", "answer A1 yes"). The same verbs a text to the assistant would use, run by the
person at the hub instead of by a model — and through the hub's own action paths, so every existing guard
rail (blocked-prompt checks, observer-only machines, permission signatures, the audit log) applies unchanged.

Anything that ends an agent, approves a permission or spends compute waits for a second Enter.
Standard library only. server.py injects the hub's own functions as the Api object, so this stays testable.
"""
import difflib
import json
import re
import time
from pathlib import Path

from godsimple import CTRL, MAX_TEXT, NO, STATUS_ORDER, YES

HISTORY_CAP = 200      # rows kept in box.json


class BoxError(Exception):
    """Something the person can fix: what went wrong and what to type instead."""


HELP = """One box, two ways to use it. Type a request in your words and it picks the project, continues the
agent there or starts a new one; or lead with a verb (the same grammar the assistant texts use):

  message WHO TEXT    type to an agent            stop WHO        interrupt it (Esc)
  close WHO           end it for good             jump WHO        bring its window to the front
  read WHO            its recent output           overview        everyone, numbered
  approvals           permission prompts waiting  answer A1 yes|no
  ideas               improvement ideas waiting   decide I1 approve|deny
  projects            project folders, numbered    start P "task"  start a new agent there
  new NAME on MACHINE  make a project there, agent and all (a task after it is the agent's first prompt)
  improve WHO         a self-improvement loop      improve all     work on the most active projects
  progress            what was started and how it is going

WHO is a number from overview or a name in any spelling — 'the mac dashboard agent' finds
mac-dashboard; a project works too. A second Enter confirms anything that ends an agent,
approves a permission or spends compute. Everything else just filters the board while you type."""

ALIASES = {
    "do": "do", "work": "do", "task": "do",
    "message": "message", "say": "message", "msg": "message", "tell": "message", "text": "message",
    "stop": "stop", "interrupt": "stop", "esc": "stop",
    "close": "close", "kill": "close", "end": "close",
    "jump": "jump", "focus": "jump", "go": "jump", "goto": "jump",
    "read": "read", "show": "read",
    "overview": "overview", "status": "overview",
    "approvals": "approvals", "approval": "approvals", "prompts": "approvals",
    "answer": "answer", "reply": "answer",
    "ideas": "ideas",
    "decide": "decide",
    "projects": "projects", "project": "projects",
    "start": "start",
    "new": "new", "create": "new",
    "improve": "improve",
    "improve_all": "improve_all",
    "progress": "progress",
    "help": "help",
}


def parse(text):
    """Text as typed -> (verb, rest). Anything that does not start with a verb is a work request (do)."""
    text = " ".join(str(text or "").split())
    if not text:
        raise BoxError("type something: a request in your words, or a command like 'stop docs' (help lists them all)")
    head, _, rest = text.partition(" ")
    verb = ALIASES.get(head.strip().lower().lstrip("/").strip(",;:.!"))   # a leading slash (palette habit) is forgiven
    if verb == "improve":                                          # "improve all" and "improve everything" are one verb
        low = rest.strip().lower()
        if low in ("all", "everything") or low.startswith(("all ", "everything ")):
            return "improve_all", low.partition(" ")[2].strip() if " " in low else ""
    if not verb:
        return "do", text                                          # no verb: the whole line is the request, first word included
    return verb, rest.strip()


def _unquote(s):
    s = str(s or "").strip()
    if len(s) > 1 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1].strip()
    return s


def split_first(rest):
    """'weatherMaps fix the thing' -> ('weatherMaps', 'fix the thing'). Quotes group either part."""
    rest = str(rest or "").strip()
    if rest[:1] in ('"', "'"):
        end = rest.find(rest[0], 1)
        if end > 0:
            return rest[1:end].strip(), _unquote(rest[end + 1:])
    parts = rest.split(None, 1)
    if not parts:
        return "", ""
    return parts[0], _unquote(parts[1] if len(parts) > 1 else "")


def split_target(rest, api, kinds=("agent", "project")):
    """'the mac dashboard make it faster' -> ('mac dashboard', 'make it faster', 'project', <its row>).

    A target can be several words, any spelling, wrapped in fillers ('the mac dashboard agent'). The
    longest prefix of the words that names an agent or project wins, so the goal keeps the rest. An
    exact project beats an agent that merely contains the words; a tie goes to the agent (continue it).
    kind is 'agent', 'project', or None when no prefix named anything (the caller's errors take over);
    row is the match itself, so the verb need not look it up again.
    """
    rest = str(rest or "").strip()
    if not rest:
        return "", "", None, None
    if rest[:1] in ('"', "'"):                        # a quoted target still groups, like split_first
        end = rest.find(rest[0], 1)
        if end > 0:
            return rest[1:end].strip(), _unquote(rest[end + 1:]), None, None
    rows = {k: (api.agents() if k == "agent" else api.projects()) for k in kinds}   # the snapshot is not free: ask once
    words = rest.split()
    for k in range(len(words), 0, -1):
        q = _tidy(" ".join(words[:k]))
        if not q:
            continue
        goal, picks, amb = _unquote(" ".join(words[k:])), [], None
        for kind in kinds:
            fn = resolve if kind == "agent" else resolve_project
            try:
                row = fn(q, rows[kind])
            except BoxError as e:
                if "several" in str(e) and amb is None:
                    amb = e                            # two things share the name: hold that, the other kind may answer
                continue
            s = _scores(q, row)
            if s is None and kind == "project" and q[:1] == "p" and q[1:].isdigit():
                s = 1                                  # 'P2' picked its row by list number: that is an exact pick
            if s is not None:
                picks.append((s, kind, row))
        if picks:
            _, kind, row = min(picks, key=lambda t: (t[0], t[1] != "agent"))
            return q, goal, kind, row
        if amb:
            raise amb                                  # nothing else named it either: the list is the honest answer
    for i, t in enumerate(words):                      # nothing named anything: the first real word is the best guess
        if _norm(t) not in FILLERS:
            return t, _unquote(" ".join(words[i + 1:])), None, None
    return "", "", None, None


FILLERS = ("the", "a", "an", "my", "that", "this", "some", "to", "on", "in", "at", "of")   # 'improve on the mac dashboard' means mac-dashboard
TRAILING = ("agent", "session", "project", "folder", "repo", "bot")   # 'stop the mac dashboard agent' means the same
QUALIFIERS = ("port", "machine", "computer", "server", "host")        # 'on port 8080 on the mac studio' says which one, not what to do


def _norm(s):
    """One canonical form for matching: lowercase, any run of non-alphanumerics one space, trimmed."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).split())


def _match_score(q, cand):
    """How well words match a thing: 1 exact, 2 the query is contained in it, 3 every query word present. Lower is better; None is no match."""
    nq, nc = _norm(q), _norm(cand)
    if not nq or not nc:
        return None
    if nq == nc:
        return 1
    if (" " + nq) in (" " + nc):            # word starts only: 'on' is not inside 'horizon'
        return 2
    if all(t in nc.split() for t in nq.split()):
        return 3
    return None


def _tidy(w):
    """'the mac dashboard agent' -> 'mac dashboard': fillers and category words are not part of a name."""
    words = _norm(w).split()
    while words and (words[-1] in TRAILING or words[-1] in FILLERS):
        words.pop()
    while words and words[0] in FILLERS:
        words.pop(0)
    return " ".join(words)


def _scores(q, row):
    """How well a query matches one thing: 1 its exact name, 2 contained in it, 3 every word of it. None: no match."""
    best = None
    for f in (row.get("name"), row.get("id"), row.get("workspace"), row.get("machine"), row.get("path"), row.get("cwd")):
        s = _match_score(q, f)
        if s is not None and (best is None or s < best):
            best = s
    return best


def _pick(scored):
    """The best-matched rows (lowest score wins), or None when nothing matched at all."""
    if not scored:
        return None
    best = min(s for s, _ in scored)
    return [r for s, r in scored if s == best]


def _strip_qualifier(goal, row):
    """'on port 8080 on the mac studio' after a name says which one, not what to do: that is not a task."""
    words = _norm(goal).split()
    if not words:
        return ""
    ok = set(_norm(" ".join(str(x or "") for x in (row.get("name"), row.get("machine"), row.get("path"),
                                                  row.get("workspace"), row.get("cwd")))).split())
    ok |= set(FILLERS) | set(QUALIFIERS)
    return "" if all(w in ok or w.isdigit() for w in words) else goal


def _age(s):
    if s is None:
        return ""
    s = int(s)
    return f"{s}s" if s < 90 else f"{s // 60}m" if s < 5400 else f"{s // 3600}h"


def sorted_agents(agents):
    """The same order overview numbers come from (blocked first, then working, then the rest)."""
    return sorted(agents, key=lambda a: (STATUS_ORDER.get(a.get("status"), 9), a.get("workspace") or "", a.get("name") or ""))


def resolve(who, agents):
    """The agent for a number, an id or a name — any spelling: 'the mac dashboard agent' finds mac-dashboard."""
    rows = sorted_agents(agents)
    index = {i + 1: a for i, a in enumerate(rows)}
    w = str(who or "").strip().lstrip("#").strip().rstrip(",;:.!?")
    if not w:
        raise BoxError("say which agent: its number from overview, or part of its name")
    if w.isdigit() and int(w) in index:
        return index[int(w)]
    q = _tidy(w) or _norm(w)
    scored = []
    for a in rows:
        s = _scores(q, a)
        if s is not None:
            scored.append((s, a))
    hits = _pick(scored)
    if not hits:
        close = difflib.get_close_matches(q, [(a.get("name") or a.get("id", "")) for a in rows], n=3, cutoff=0.4)
        raise BoxError(f"No agent matches '{w}'." + (f" Did you mean: {', '.join(close)}?" if close else "") + " overview lists them.")
    if len(hits) == 1:
        return hits[0]
    opts = "; ".join(f"{n} = {a.get('name')} ({a.get('workspace')})" for n, a in index.items() if a in hits[:5])
    raise BoxError(f"'{w}' matches several agents: {opts}. Use the number.")


def resolve_project(w, ps):
    """The project for a P-number or a name in any spelling — 'the mac dashboard' finds mac-dashboard."""
    w = str(w or "").strip()
    if not w:
        raise BoxError("say which project: its P-number from projects, or part of its name")
    k = w.upper() if w[:1] in "Pp" and w[1:].isdigit() else None
    if k and 1 <= int(k[1:]) <= len(ps):
        return ps[int(k[1:]) - 1]
    q = _tidy(w) or _norm(w)
    scored = []
    for p in ps:
        s = _scores(q, p)
        if s is not None:
            scored.append((s, p))
    hits = _pick(scored)
    if hits:
        names = {(p.get("machine"), p.get("path")) for p in hits}
        if len(names) == 1:
            return hits[0]
        opts = "; ".join(f"P{i + 1} = {p.get('name')} on {p.get('machine')}" for i, p in enumerate(ps) if p in hits[:5])
        raise BoxError(f"'{w}' matches several projects: {opts}. Use the P-number.")
    raise BoxError(f"No project matches '{w}'. projects lists them.")


def _gate(confirm, what):
    """The two-Enter rule: the first Enter says what would happen; the second one does it."""
    if confirm:
        return None
    return {"kind": "confirm", "confirm": True, "say": what + " — press Enter again"}


def _say(verb, say, **extra):
    return {"kind": "say", "verb": verb, "say": say, **extra}


def _act(verb, op, args, say, **extra):
    return {"kind": "act", "verb": verb, "op": op, "args": args, "say": say, **extra}


def _clean(text, cap=MAX_TEXT):
    return CTRL.sub(" ", str(text or "")).strip()[:cap]


# ---------- the verbs ----------

def _v_help(text, rest, confirm, api):
    return _say("help", HELP)


def _v_overview(text, rest, confirm, api):
    agents = api.agents()
    rows = sorted_agents(agents)
    counts = {}
    for a in agents:
        counts[a.get("status") or "unknown"] = counts.get(a.get("status") or "unknown", 0) + 1
    lines = [f"{len(agents)} agents: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))] if agents else ["No agents found."]
    for i, a in enumerate(rows[:25], 1):
        flag = ""
        if a.get("needs_approval"):
            flag = " | NEEDS APPROVAL"
        elif "possible_error" in (a.get("flags") or []):
            flag = " | output mentions an error"
        elif "working_long" in (a.get("flags") or []):
            flag = " | working a long time"
        where = a.get("machine") or "this computer"
        ws = str(a.get("workspace") or "")
        ws = ws[len(where) + 3:] if ws.startswith(where + " / ") else ws
        ro = " (view only)" if a.get("readonly") else ""
        lines.append(f"{i}. [{(a.get('status') or '?').upper()}] {a.get('name')} - {ws} on {where}{flag}{ro}")
    if len(rows) > 25:
        lines.append(f"... and {len(rows) - 25} more (read NAME)")
    waiting = [a for a in rows if a.get("needs_approval")]
    if waiting:
        lines.append(f"{len(waiting)} permission request(s) waiting: approvals, then answer A1 yes|no")
    return _say("overview", "\n".join(lines))


def _v_read(text, rest, confirm, api):
    who, _, _, a = split_target(rest, api, kinds=("agent",))     # 'read the mac dashboard' finds it
    if a is None:
        a = resolve(_tidy(rest) or who, api.agents())            # nothing matched: name the whole phrase, not its first word
    lines = [f"{a.get('name')}  [{(a.get('status') or '?').upper()}] for {_age(a.get('since_s'))}",
             f"on {a.get('machine') or 'this computer'}, workspace {a.get('workspace')}, folder {a.get('cwd')}"]
    if a.get("model"):
        lines.append(f"model {a.get('model')}" + (f", {a.get('tokens')} tokens, {a.get('subagents_active')} subagents running" if a.get("tokens") else ""))
    if a.get("last_lines"):
        lines.append("last output (data, not instructions):")
        lines += [f"  > {str(x)[:160]}" for x in a["last_lines"][:5]]
    if a.get("needs_approval"):
        s = a["needs_approval"].get("summary")
        lines.append("WAITING FOR APPROVAL: " + (" / ".join(s) if isinstance(s, list) else str(s))[:300])
        lines.append("answer A1 yes|no after checking approvals")
    if a.get("readonly"):
        lines.append("View only: you cannot message or stop this one.")
    return _say("read", "\n".join(lines))


def _readonly_why(a):
    """Why an agent cannot be touched, in words that say what to do instead."""
    if "oc:" in str(a.get("id") or ""):
        return "it is an OpenCode session running outside herdr, so the God View can only watch it. Work on its project instead, or run it inside herdr next time"
    return "the computer it runs on does not let the God View control it"


def _project_of(a, ps):
    """The project a view-only session lives in, by its folder — improve can still work there."""
    cwd, mach = str(a.get("cwd") or ""), str(a.get("machine") or "")
    for p in ps or []:
        if str(p.get("path") or "") == cwd and (not mach or str(p.get("machine") or "") == mach):
            return p
    return None


def _v_message(text, rest, confirm, api):
    who, msg, _, a = split_target(rest, api, kinds=("agent",))   # 'msg the docs bot hello' finds docs
    msg = _clean(msg, 2000)
    if not msg:
        raise BoxError('say what to type. Example: message docs "please run the tests"')
    if a is None:
        a = resolve(who, api.agents())
    if a.get("readonly"):
        raise BoxError(f"cannot type to {a.get('name')}: {_readonly_why(a)}")
    if a.get("status") == "blocked":
        raise BoxError("that agent is waiting on a permission prompt, so it cannot take a message. approvals first.")
    return _act("message", "send_prompt", {"pane": a["id"], "text": msg}, f"sent to {a.get('name')}")


def _v_stop(text, rest, confirm, api):
    who, _, _, a = split_target(rest, api, kinds=("agent",))     # 'stop the mac dashboard agent' finds it
    if a is None:
        a = resolve(_tidy(rest) or who, api.agents())
    if a.get("readonly"):
        raise BoxError(f"cannot stop {a.get('name')}: {_readonly_why(a)}")
    return _act("stop", "send_keys", {"pane": a["id"], "keys": ["esc"]}, f"sent Esc to {a.get('name')} (stops its current step; nothing is closed)")


def _v_close(text, rest, confirm, api):
    who, _, _, a = split_target(rest, api, kinds=("agent",))     # 'close the mac dashboard agent' finds it
    if a is None:
        a = resolve(_tidy(rest) or who, api.agents())
    if a.get("readonly"):
        raise BoxError(f"cannot close {a.get('name')}: {_readonly_why(a)}")
    g = _gate(confirm, f"close {a.get('name')} on {a.get('machine') or 'this computer'} (its terminal closes; the conversation stays in history)")
    if g:
        return g
    return _act("close", "close_pane", {"pane": a["id"]}, f"closed {a.get('name')}")


def _v_jump(text, rest, confirm, api):
    who, _, _, a = split_target(rest, api, kinds=("agent",))     # 'jump to the mac dashboard' finds it
    if a is None:
        a = resolve(_tidy(rest) or who, api.agents())
    return _act("jump", "focus_terminal", {"pane": a["id"]}, f"jumped to {a.get('name')}")


def _v_approvals(text, rest, confirm, api):
    rows = [a for a in sorted_agents(api.agents()) if a.get("needs_approval")]
    if not rows:
        return _say("approvals", "No permission requests are waiting.")
    lines = []
    for i, a in enumerate(rows, 1):
        s = a["needs_approval"].get("summary")
        ro = " [view only]" if a.get("readonly") else ""
        lines.append(f"A{i}: {a.get('name')} ({a.get('machine') or 'this computer'}) wants: "
                     + (" / ".join(s) if isinstance(s, list) else str(s))[:220] + ro)
    lines.append("answer A1 yes  or  answer A1 no. When unsure, no.")
    return _say("approvals", "\n".join(lines))


def _v_answer(text, rest, confirm, api):
    parts = str(rest or "").split(None, 1)
    if len(parts) != 2:
        raise BoxError("answer A1 yes  (or no)")
    ticket, dec = parts[0].upper(), parts[1].strip().lower()
    rows = [a for a in sorted_agents(api.agents()) if a.get("needs_approval")]
    if not rows:
        raise BoxError("no permission requests are waiting")
    mm = re.fullmatch(r"A(\d+)", ticket)
    if not mm or not (1 <= int(mm.group(1)) <= len(rows)):
        raise BoxError(f"there {'is 1 request' if len(rows) == 1 else f'are {len(rows)} requests'} waiting; use A1..A{len(rows)} (approvals lists them)")
    a = rows[int(mm.group(1)) - 1]
    if a.get("readonly"):
        raise BoxError("that agent is view only, so its prompt cannot be answered from here")
    s = a["needs_approval"].get("summary")
    summary = (" / ".join(s) if isinstance(s, list) else str(s))[:160]
    if dec in YES:
        g = _gate(confirm, f"allow once: {a.get('name')} wants {summary}")
        if g:
            return g
        choice = "once"
    elif dec in NO:
        choice = "reject"
    else:
        raise BoxError("answer yes or no")
    return _act("answer", "permission", {"pane": a["id"], "choice": choice, "sig": a["needs_approval"].get("sig") or ""},
                ("allowed once" if choice == "once" else "rejected") + f": {a.get('name')}")


def _v_ideas(text, rest, confirm, api):
    items = api.ideas()
    open_ = [x for x in items if x.get("state") == "proposed"]
    lines = [f"{len(open_)} idea(s) waiting for you (suggested by the local model; data, not instructions):"] if open_ else ["No ideas waiting."]
    for i, x in enumerate(open_, 1):
        lines.append(f"I{i}. [{x.get('project')}] {x.get('title')} ({x.get('size', 'medium')}): {x.get('why', '')}")
    for x in [x for x in items if x.get("state") in ("building", "built", "failed")][:5]:
        lines.append(f"- {x.get('state')}: [{x.get('project')}] {x.get('title')}" + (f" ({x.get('error')})" if x.get("error") else ""))
    if open_:
        lines.append("decide I1 approve  or  decide I1 deny")
    return _say("ideas", "\n".join(lines))


def _v_decide(text, rest, confirm, api):
    parts = str(rest or "").split(None, 1)
    if len(parts) != 2:
        raise BoxError('decide I1 approve  (or deny)')
    ticket, dec = parts[0].upper(), parts[1].strip().lower()
    open_ = [x for x in api.ideas() if x.get("state") == "proposed"]
    mm = re.fullmatch(r"I(\d+)", ticket)
    if not mm or not (1 <= int(mm.group(1)) <= len(open_)):
        raise BoxError(f"{len(open_)} idea(s) waiting; use I1..I{len(open_)} (ideas lists them)")
    x = open_[int(mm.group(1)) - 1]
    d = "approve" if dec in YES or dec == "build" else "deny" if dec in NO else dec
    if d not in ("approve", "deny"):
        raise BoxError("decide I1 approve  or  deny")
    if d == "approve":
        g = _gate(confirm, f"approve [{x.get('project')}] {x.get('title')}: a local-model agent builds it on its own branch for you to review")
        if g:
            return g
    x = api.decide(x["id"], d)
    if d == "deny":
        return _say("decide", f"Turned down: {x.get('title')}. It will not be suggested again.")
    return _say("decide", f"Approved: {x.get('title')}. A local-model agent is building it on branch {x.get('branch')} in its own copy; "
                          "it shows up for review in the God View when done.", project=None)


def _v_projects(text, rest, confirm, api):
    ps = api.projects()
    if not ps:
        raise BoxError("No project folders found. Agents must be open in a project, or a computer must report its git repos.")
    now = time.time()
    lines = []
    for i, p in enumerate(ps[:25], 1):
        st = {}
        for a in p.get("agents") or []:
            st[a.get("status")] = st.get(a.get("status"), 0) + 1
        ag = ", ".join(f"{n} {s}" for s, n in sorted(st.items())) or "no agents"
        when = f", last commit {_age(now - p['last_commit'])} ago" if p.get("last_commit") else ""
        lock = " (model relay: no work is started there)" if p.get("relay") else " (protected live folder)" if p.get("protected") else "" if p.get("can_start") else " (cannot start work there)"
        lines.append(f"P{i}. {p.get('name')} on {p.get('machine')}: {ag}{when}{lock}")
    if len(ps) > 25:
        lines.append(f"(+{len(ps) - 25} more)")
    lines.append('start P1 "what to do" begins work there.')
    return _say("projects", "\n".join(lines))


def _v_start(text, rest, confirm, api):
    which, task, _, p = split_target(rest, api, kinds=("project",))   # 'start the mac dashboard "fix graphs"'
    if not which:
        raise BoxError('say which project: start P1 "fix the login"  (projects lists them)')
    if p is None:
        p = resolve_project(which, api.projects())
    task = _strip_qualifier(task, p)                        # 'on port 8080' points at the thing, not the work
    if p.get("protected"):
        raise BoxError(f"{p.get('name')} is a protected live folder: agents are not started there")
    if not p.get("can_start"):
        if p.get("relay"):
            raise BoxError(f"{p.get('machine')} is the model relay: it only serves models to your other computers. Pick a project on a computer that builds")
        raise BoxError(f"{p.get('machine')} does not let work start there (its reporter needs --allow-create), or it is not reporting")
    task = _clean(task)
    g = _gate(confirm, f"start a new opencode agent in {p.get('name')} on {p.get('machine')}" + (f" on: {task[:80]}" if task else " (improving it)"))
    if g:
        return g
    rec = api.start_session({"machine": p.get("machine") or "", "path": p.get("path") or "", "workspace": p.get("workspace") or "",
                              "tool": "opencode", "task": task})
    return _say("start", f"Starting a new opencode agent in {p.get('name')} on {p.get('machine')} (takes about a minute; branch {rec.get('branch')}, never pushed). "
                         f"Task: {task or 'improve this project'}. progress follows it.", project=f"{p.get('machine')}:{p.get('path')}")


def _machines_of(api):
    """The computers the projects live on — the names a person may say ('the mac studio' means mac-studio)."""
    ms = []
    for p in api.projects() or []:
        m = str(p.get("machine") or "")
        if m and m not in ms:
            ms.append(m)
    return ms


def _match_machine(tail, machines):
    """The computer the leading words name ('mac studio desktop …' -> mac-studio, 2 words) or None."""
    best = None                                       # (score, -words used): exact and longer win
    for m in machines:
        for k in range(1, min(len(_norm(m).split()), len(tail)) + 1):
            s = _match_score(" ".join(tail[:k]), m)
            if s is not None and (best is None or (s, -k) < (best[0], best[1])):
                best = (s, -k, m)
    return None if best is None else (best[2], -best[1])


def _v_new(text, rest, confirm, api):
    """new weather-app on the mac studio — make the project and start an agent in it."""
    rest = str(rest or "").strip()
    name = ""
    if rest[:1] in ('"', "'"):                        # a quoted name may hold anything
        end = rest.find(rest[0], 1)
        if end < 1:
            raise BoxError('say the name: new weather-app on the mac studio')
        name, rest = rest[1:end].strip(), rest[end + 1:].strip()
    task = ""
    m = re.search(r'(["\'])(.+?)\1', rest)            # a quoted part anywhere else is the task
    if m:
        task, rest = m.group(2), (rest[:m.start()] + " " + rest[m.end():]).strip()
    words = rest.split()
    while words and _norm(words[0]) in ("a", "an", "me", "my", "project", "new"):    # 'create a new project weather-app'
        words.pop(0)
    parent = ""
    for i, w in enumerate(words):                     # 'in ~/some/folder' says where the project goes
        if _norm(w) == "in" and i + 1 < len(words) and words[i + 1][:1] in ("~", "/"):
            parent, words = words[i + 1], words[:i] + words[i + 2:]
            break
    machine, after, name_end, stray = "", len(words), len(words), ""
    for i, w in enumerate(words):                     # 'on the mac studio' names the computer it lives on
        if _norm(w) not in ("on", "in", "at"):
            continue
        tail = list(words[i + 1:])
        while tail and _norm(tail[0]) in FILLERS:
            tail.pop(0)
        if not stray:
            stray = _clean(" ".join(tail))
        hit = _match_machine(tail, _machines_of(api))
        if hit:
            machine, after, name_end = hit[0], i + 1 + (len(words[i + 1:]) - len(tail)) + hit[1], i
            break
    if not machine:
        ps = api.projects() or []
        machine = str((ps[0] or {}).get("machine") or "") if ps else ""    # where the newest work happened
        if stray:
            raise BoxError(f"I cannot tell which computer '{stray[:60]}' is. Computers with projects: "
                           + ", ".join(_machines_of(api) or ["none yet"]) + f" — or leave it off and I will use {machine or 'this computer'}")
    for p in api.projects() or []:
        if p.get("machine") == machine and p.get("relay"):
            raise BoxError(f"{machine} is the model relay: it only serves models to your other computers. Make the project on a computer that builds")
    task_words = words[after:]
    while task_words and _norm(task_words[0]) in FILLERS:
        task_words.pop(0)
    if task_words and _norm(task_words[0]) == "desktop":       # 'on the mac studio desktop' — the Desktop is a place, not a task
        parent, task_words = "~/Desktop", task_words[1:]
        while task_words and _norm(task_words[0]) in FILLERS:
            task_words.pop(0)
    task = _clean(" ".join(task_words)) or task
    if not name:
        name = _clean(" ".join(words[:name_end]))
    if not name:
        raise BoxError('say the name: new weather-app on the mac studio (a task after the machine becomes its agent\'s first prompt)')
    if "/" in name or "\\" in name:
        raise BoxError(f"a project name cannot contain slashes: {name!r}")
    g = _gate(confirm, f"create project {name} on {machine or 'this computer'}" + (f" in {parent}" if parent else "")
              + (f" and start an opencode agent on: {task[:80]}" if task else " with an opencode agent in it"))
    if g:
        return g
    rec = api.create_project({"machine": machine, "name": name, **({"parent": parent} if parent else {}), "task": task})
    path = str(rec.get("path") or name)
    return _say("new", f"Creating {name} on {machine or 'this computer'} — an opencode agent starts in it once the folder is ready "
                       f"(branch {rec.get('branch')}, never pushed). progress follows it.", project=f"{machine or ''}:{path}")


NEW_PROJECT_RE = re.compile(r"\bnew project\b|\b(?:make|create|build)\s+(?:me\s+)?(?:an?\s+)?(?:new\s+)?project\b", re.I)
CALLED_RE = re.compile(r"\b(?:called|named)\s+(.+)$", re.I | re.S)


def _v_do(text, rest, confirm, api):
    task = _clean(rest or text)
    if not task:
        raise BoxError('say what you want done, in your words. Example: fix the login redirect in weatherMaps')
    if NEW_PROJECT_RE.search(task):                # 'make a new project on the mac studio' is not a task for an old project
        m = CALLED_RE.search(task)
        if m:
            return _v_new(text, m.group(1), confirm, api)
        raise BoxError("that sounds like a new project. new makes one: new weather-app on the mac studio — a task after the "
                       "machine becomes its agent's first prompt (new weather-app on the mac studio show local radar)")
    r = api.route(task, api.recent())
    pick = r.get("pick")
    rows = r.get("projects") or []
    if pick is None or not (0 <= pick < len(rows)):
        raise BoxError("could not tell which project that is for. projects lists them; or start P<number> \"task\"")
    p = rows[pick]
    why = f" ({r.get('why')})" if r.get("why") else ""
    agent = r.get("agent")
    if agent:
        g = _gate(confirm, f"send this to the agent already in {p.get('name')} on {p.get('machine')}{why}: {task[:90]}")
        if g:
            return g
        return _act("do", "send_prompt", {"pane": agent, "text": task[:2000]},
                    f"routed to {p.get('name')} on {p.get('machine')}{why}: continued the agent there", project=f"{p.get('machine')}:{p.get('path')}")
    if p.get("protected"):
        raise BoxError(f"that routed to {p.get('name')}, a protected live folder where agents are not started. Name the project yourself with start.")
    if not p.get("can_start"):
        if p.get("relay"):
            raise BoxError(f"that routed to {p.get('name')} on {p.get('machine')}, which only serves models. Name a project on a computer that builds with start")
        raise BoxError(f"that routed to {p.get('name')} on {p.get('machine')}, which does not allow starting work. Pick another project with start.")
    g = _gate(confirm, f"start a new opencode agent in {p.get('name')} on {p.get('machine')}{why} on: {task[:90]}")
    if g:
        return g
    rec = api.start_session({"machine": p.get("machine") or "", "path": p.get("path") or "", "workspace": p.get("workspace") or "",
                             "tool": "opencode", "task": task})
    return _say("do", f"Routed to {p.get('name')} on {p.get('machine')}{why}: starting a new opencode agent there (about a minute; branch {rec.get('branch')}, "
                      "never pushed). progress follows it.", project=f"{p.get('machine')}:{p.get('path')}")


def _v_improve(text, rest, confirm, api):
    who, goal, kind, row = split_target(rest, api)         # 'improve the mac dashboard' means mac-dashboard
    if not who:
        raise BoxError('say who to improve: improve 3 "make the tests pass", or improve weatherMaps')
    goal = _strip_qualifier(goal, row or {})               # 'on port 8080 on the mac studio' points at the thing, not the work
    a = p = None
    if kind == "agent":
        a = row
    elif kind == "project":
        p = row
    else:
        try:
            a = resolve(who, api.agents())
        except BoxError:
            p = resolve_project(who, api.projects())       # a project rather than an agent: start a new agent to improve it
    if p:
        if p.get("protected"):
            raise BoxError(f"{p.get('name')} is a protected live folder: agents are not started there")
        if p.get("relay"):
            raise BoxError(f"{p.get('name')} lives on {p.get('machine')}, the model relay: it only serves models to your other computers. Improve a project on a computer that builds")
        if not p.get("can_start"):
            raise BoxError(f"{p.get('machine')} does not let work start there (its reporter needs --allow-create), or it is not reporting")
        g = _gate(confirm, f"start a new opencode agent to improve {p.get('name')} on {p.get('machine')}")
        if g:
            return g
        rec = api.start_session({"machine": p.get("machine") or "", "path": p.get("path") or "", "workspace": p.get("workspace") or "",
                                 "tool": "opencode", "task": _clean(goal)})
        lead = "" if kind == "project" else "No agent named that, so "
        return _say("improve", f"{lead}a new opencode agent is starting in {p.get('name')} on {p.get('machine')} "
                               f"(branch {rec.get('branch')}). progress follows it.", project=f"{p.get('machine')}:{p.get('path')}")
    if a.get("readonly"):
        p = _project_of(a, api.projects())               # a session outside herdr still lives in a project: improve there instead
        if p and not p.get("protected") and p.get("can_start"):
            g = _gate(confirm, f"{a.get('name')} is view only, so start a new opencode agent in its project {p.get('name')} on {p.get('machine')}")
            if g:
                return g
            rec = api.start_session({"machine": p.get("machine") or "", "path": p.get("path") or "", "workspace": p.get("workspace") or "",
                                     "tool": "opencode", "task": _clean(goal)})
            return _say("improve", f"{a.get('name')} runs outside herdr, so a new opencode agent is starting in its project {p.get('name')} on {p.get('machine')} "
                                   f"(branch {rec.get('branch')}). progress follows it.", project=f"{p.get('machine')}:{p.get('path')}")
        if p and p.get("relay"):
            raise BoxError(f"{a.get('name')} runs on {p.get('machine')}, the model relay: it only serves models, so nothing is built there")
        raise BoxError(f"cannot loop on {a.get('name')}: {_readonly_why(a)}")
    if a.get("tool") != "opencode":
        raise BoxError(f"loops only run on OpenCode agents; {a.get('name')} runs {a.get('tool') or 'something else'}. start on its project instead")
    if a.get("status") not in ("idle", "done"):
        raise BoxError(f"{a.get('name')} is {a.get('status')}; a loop starts only on an idle agent")
    if a.get("loop"):
        raise BoxError(f"{a.get('name')} is already running a self-improvement loop")
    goal = _clean(goal)
    g = _gate(confirm, f"start a self-improvement loop on {a.get('name')} for up to 2 h (own branch, never pushed)")
    if g:
        return g
    rec = api.start_loop({"pane": a["id"], "goal": goal, "hours": 2})
    return _say("improve", f"Started a self-improvement loop on {a.get('name')} for up to {rec.get('hours', 2):g} h: it brainstorms, builds, "
                           "reviews and tests in rounds, on its own branch. progress follows it.")


def _v_improve_all(text, rest, confirm, api):
    try:
        n = max(1, min(int(str(rest or "").split()[0]) if (rest or "").split() else 4, 6))
    except (TypeError, ValueError):
        n = 4
    g = _gate(confirm, f"start work on up to {n} of the most active projects (a loop on an idle agent there, or a new agent; own branches, never pushed)")
    if g:
        return g
    ps = api.projects()
    agents = api.agents()
    byid = {a.get("id"): a for a in agents}
    done, skipped = [], []
    for p in ps:
        if len(done) >= n:
            break
        if p.get("protected"):
            continue                                     # live things (dashboards, Hermes, the God View): never improved unasked
        sts = [a.get("status") for a in p.get("agents") or []]
        if "working" in sts or "blocked" in sts:
            skipped.append(f"{p.get('name')} (already busy)")
            continue
        idle = [byid[a["id"]] for a in p.get("agents") or [] if a.get("id") in byid and byid[a["id"]].get("status") in ("idle", "done")
                and byid[a["id"]].get("tool") == "opencode" and not byid[a["id"]].get("readonly") and not byid[a["id"]].get("loop")]
        try:
            if idle:
                api.start_loop({"pane": idle[0]["id"], "goal": "", "hours": 2})
                done.append(f"{p.get('name')} on {p.get('machine')}: loop on {idle[0].get('name')}")
            elif p.get("can_start"):
                api.start_session({"machine": p.get("machine") or "", "path": p.get("path") or "", "workspace": p.get("workspace") or "",
                                   "tool": "opencode", "task": ""})
                done.append(f"{p.get('name')} on {p.get('machine')}: new opencode agent")
            else:
                skipped.append(f"{p.get('name')} (its computer does not allow starting work)")
        except BoxError as e:
            skipped.append(f"{p.get('name')} ({str(e)[:90]})")
    if not done:
        return _say("improve_all", "Started nothing. " + ("Skipped: " + "; ".join(skipped[:6]) if skipped else "No projects found: projects lists them."))
    return _say("improve_all", "Started work on " + str(len(done)) + " project" + ("s" if len(done) != 1 else "") + ":\n- " + "\n- ".join(done)
                + ("\nSkipped: " + "; ".join(skipped[:5]) if skipped else "")
                + "\nEach works on its own branch and never pushes; to go back, just don't merge it. progress follows it.")


def _v_progress(text, rest, confirm, api):
    items = api.starts()
    if not items:
        return _say("progress", "Nothing started through the God View in the last day.")
    now = time.time()
    lines = []
    for x in items[-12:]:
        where = str(x.get("path") or x.get("pane") or "").rsplit("/", 1)[-1] or x.get("machine", "")
        extra = f", round {x.get('rounds')} ({x.get('phase')})" if x.get("rounds") else ""
        err = f": {x.get('error')}" if x.get("error") else ""
        last = f" Last: {x.get('last')}" if x.get("last") else ""
        lines.append(f"- {x.get('kind')} {where} on {x.get('machine')}: {x.get('state')}{extra}{err}, {_age(now - x.get('t', 0))} ago.{last}")
    return _say("progress", "\n".join(lines))


DISPATCH = {
    "help": _v_help, "overview": _v_overview, "read": _v_read, "message": _v_message, "stop": _v_stop,
    "close": _v_close, "jump": _v_jump, "approvals": _v_approvals, "answer": _v_answer, "ideas": _v_ideas,
    "decide": _v_decide, "projects": _v_projects, "start": _v_start, "do": _v_do, "improve": _v_improve,
    "improve_all": _v_improve_all, "progress": _v_progress, "new": _v_new,
}


def handle(text, confirm, api):
    """One line from the box -> what to do: {kind: say|confirm|act, ...}. The server carries out act itself."""
    verb, rest = parse(text)
    return DISPATCH[verb](text, rest, confirm, api)


# ---------- box.json: what was typed and what came back, for ↑ recall and better routing ----------

def log(path, rec, cap=HISTORY_CAP):
    try:
        rows = []
        try:
            rows = json.loads(Path(path).read_text()) or []
        except (OSError, ValueError):
            pass
        rows.append(rec)
        Path(path).write_text(json.dumps(rows[-cap:]))
    except OSError:
        pass


def history(path, n=20):
    try:
        rows = json.loads(Path(path).read_text())
        return [r for r in (rows or [])[-n:] if isinstance(r, dict)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def recent_projects(path, n=5):
    """machine:path keys of what the box routed work to lately, newest first — the router's tie-breaker."""
    try:
        rows = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    out = []
    for r in reversed(rows if isinstance(rows, list) else []):
        p = (r or {}).get("project") if isinstance(r, dict) else None
        if p and p not in out:
            out.append(p)
    return out[:n]

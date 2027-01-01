"""Standing approvals: per-project rules the hub applies to routine permission prompts. Standard library only.

A rule says: in this project, answer "Allow once" to a prompt whose exact request text is this. The person creates
each rule explicitly (gv `/rules`, the God View or the pocket page); the hub is the only thing that checks and
applies them. Matching is exact against the request text the prompt parser found on screen, never a substring or a
guess, and only for approval prompts that offer "Allow once". Questions, folder-trust prompts and prompts whose
highlight cannot be read are never auto-answered, and the answer is always "once", never "Allow always".
"""
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

import prompts

PROJECT_MAX, REQUEST_MAX, RULES_MAX = 80, 300, 100
TRUST_RE = re.compile(r"trust this folder|asks whether to trust|folder access", re.I)
ARROW_RE = re.compile(r"^(?:[→▶•➜]\s*|->\s*)")
CMD_PREFIX_RE = re.compile(r"^(?:run|cmd|command|bash|shell|exec)\s*[:\-]\s*(.+)$", re.I)
CMD_SPACE_RE = re.compile(r"^(?:bash|shell|exec)\s+(.+)$", re.I)
PATH_RE = re.compile(r"^Path\s*:\s*(.+)$", re.I)


class RuleError(ValueError):
    """A rule the person typed cannot be stored as-is; the message says why."""


def project_parts(cwd):
    """Folder components under the account's home (or all components outside /Users/x, /home/x), for matching."""
    p = str(cwd or "").replace("\\", "/").strip()
    if not p or p.startswith("~"):
        p = p.lstrip("~")
    p = p.rstrip("/")
    if not p:
        return []
    parts = [x for x in p.split("/") if x]
    if p.startswith("/Users/") or p.startswith("/home/"):
        parts = parts[2:]                      # drop Users + the account name: "/Users/me" itself is not a project
    elif p.startswith("/root"):
        parts = parts[1:]
    return parts


def project_from_cwd(cwd):
    """The project a session in `cwd` belongs to (its folder name), or '' for a home folder or root."""
    parts = project_parts(cwd)
    return parts[-1][:PROJECT_MAX] if parts else ""


def project_matches(cwd, project):
    """True when `cwd` is inside a folder named `project` (case-insensitive; subfolders of the project count)."""
    want = str(project or "").strip().casefold()
    if not want:
        return False
    return any(x.casefold() == want for x in project_parts(cwd)[:PROJECT_MAX])


def clean_project(s):
    if not isinstance(s, str):
        raise RuleError("project is required")
    s = s.strip()
    if not s or len(s) > PROJECT_MAX or any(ord(c) < 32 or ord(c) == 127 for c in s) or "/" in s or "\\" in s:
        raise RuleError("project must be one folder name (1-80 printable characters, no slashes)")
    if s in (".", "..", "~"):
        raise RuleError("that is not a project folder")
    return s


def clean_request(s):
    if not isinstance(s, str):
        raise RuleError("request is required")
    s = s.strip()
    if not s or len(s) > REQUEST_MAX or "\n" in s or "\r" in s or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise RuleError("request must be one line of text (1-300 printable characters)")
    return s


def requests_of(pr):
    """Exact request strings a rule may name for this prompt. Empty for questions, folder-trust prompts, or
    approvals that do not offer Allow once: those are never eligible for standing approval."""
    if not isinstance(pr, dict) or pr.get("kind") == "question":
        return []
    opts = [str(x) for x in (pr.get("options") or [])]
    if "Allow once" not in opts or "Reject" not in opts:
        return []
    summary = [str(x).strip() for x in (pr.get("summary") or []) if str(x).strip()]
    if any("auto mode blocked" in x.lower() for x in summary[:1]):          # Claude Code's own check said no: only the person may say yes to that
        return []
    labels = [str(x) for x in (pr.get("labels") or [])]
    if any(TRUST_RE.search(x) for x in summary + labels) or any("trust" in x.lower() for x in labels):
        return []
    out = []

    def add(s):
        s = str(s or "").strip()
        if s and len(s) <= REQUEST_MAX and "\n" not in s and "\r" not in s and not any(ord(c) < 32 or ord(c) == 127 for c in s):
            if s not in out:
                out.append(s)

    for raw in summary:
        if raw in ("Bash command", "Shell command"):
            continue                           # the type label above the command, never a rule of its own
        c = ARROW_RE.sub("", raw).strip()
        if raw.startswith("$ "):
            add(raw)
            add(raw[2:])
        if c != raw:
            add(raw)                           # the line as shown: "→ Read rag/.env", ...
            add(c)                             # and without the arrow: "Read rag/.env"
        if c.startswith("$ "):
            add(c)
            add(c[2:])
        m = CMD_PREFIX_RE.match(c)
        if m:
            add(c)                             # "run: rm -rf build"
            add(m.group(1))                    # and "rm -rf build"
        m = CMD_SPACE_RE.match(c)
        if m:
            add(c)
            add(m.group(1))
        m = PATH_RE.match(c)
        if m:
            add(c)                             # "Path: rag/.env"
            add(m.group(1))                    # and "rag/.env"
    if "Bash command" in summary:
        tail = next((x for x in reversed(summary) if x != "Bash command"), "")
        if tail and tail not in ("Bash command", "Shell command") and not tail.endswith("?") and not tail.startswith("Do you want"):
            add(tail)                          # Claude Code: the line under "Bash command" is the exact command
    return out


def is_eligible(pr):
    """True when the prompt could be answered by a rule at all (approval with Allow once, readable highlight, no trust,
    and nothing the second-yes check says can't be undone)."""
    return bool(requests_of(pr)) and pr.get("selected") is not None and not prompts.risk(pr)


def match(rules, cwd, pr):
    """The rule (dict) that applies to `pr` for a session working in `cwd`, or None. Exact on the request text."""
    reqs = requests_of(pr)
    if not reqs or not isinstance(pr, dict) or pr.get("selected") is None or prompts.risk(pr):
        return None
    for r in rules or []:
        if project_matches(cwd, r.get("project")) and r.get("request") in reqs:
            return r
    return None


def clean(items):
    out = []
    for x in items if isinstance(items, list) else []:
        if not isinstance(x, dict):
            continue
        try:
            project, request = clean_project(x.get("project")), clean_request(x.get("request"))
        except RuleError:
            continue
        rid = str(x.get("id") or "")
        if not re.match(r"^[0-9a-f]{8}$", rid):
            continue
        rec = {"id": rid, "project": project, "request": request,
               "created": int(x.get("created") or 0), "hits": max(0, int(x.get("hits") or 0))}
        if isinstance(x.get("last"), (int, float)) and x["last"] > 0:
            rec["last"] = round(float(x["last"]), 2)
        out.append(rec)
    return out[:RULES_MAX]


def load(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    return clean(d.get("rules", d) if isinstance(d, dict) else d)


def save(path, rules):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"rules": rules[:RULES_MAX]}, f, indent=1)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add(rules, project, request, now=None):
    """Return (new_rules, rule); raises RuleError when the rule is invalid, a duplicate, or the list is full."""
    project, request = clean_project(project), clean_request(request)
    rules = clean(rules)
    for r in rules:
        if r["project"].casefold() == project.casefold() and r["request"] == request:
            raise RuleError(f"already a rule: always allow “{request}” in {r['project']}")
    if len(rules) >= RULES_MAX:
        raise RuleError(f"at most {RULES_MAX} standing rules; remove one first")
    rule = {"id": secrets.token_hex(4), "project": project, "request": request,
            "created": int(time.time() if now is None else now), "hits": 0}
    return rules + [rule], rule


def remove(rules, rid=None, project=None, request=None):
    """Return (new_rules, removed_rule or None). Matches by id, or by exact project + request."""
    rules = clean(rules)
    hit = None
    if rid:
        hit = next((r for r in rules if r["id"] == str(rid)), None)
    elif project and request is not None:
        p, q = str(project).strip().casefold(), str(request).strip()
        hit = next((r for r in rules if r["project"].casefold() == p and r["request"] == q), None)
    if not hit:
        return rules, None
    return [r for r in rules if r["id"] != hit["id"]], hit


def bump(rules, rid, now=None):
    """Count one firing on a rule; returns the updated list (or the same list when the rule is gone)."""
    rules = clean(rules)
    for r in rules:
        if r["id"] == rid:
            r["hits"] = r.get("hits", 0) + 1
            r["last"] = round(float(time.time() if now is None else now), 2)
            return rules
    return rules

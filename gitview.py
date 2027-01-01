"""Read-only git history collection and ASCII tree layout. Standard library only; copy to any machine.

collect_repo() reads a repository with `git log`/`git status` (never writes, never fetches).
layout() turns commits into rows of box-drawing cells that grow upward from the root: the trunk is
lane 0, branches fork into side lanes, merges rejoin, and an open branch head is a bud (*).
"""
import os
import re
import subprocess
import threading
import time
from pathlib import Path

FIELD, REC = "\x1f", "\x1e"
HEX = re.compile(r"^[0-9a-f]{7,40}$")
NODE, HEAD, BUD = "●", "◉", "*"


def _git(path, *args, timeout=8):
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-C", str(path), *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def machine_name():
    """A readable, API-safe name for this computer (macOS: the name in System Settings)."""
    import functools
    import platform
    import socket
    return _machine_name(functools.partial(platform.system), socket.gethostname)


def _machine_name(system, hostname):
    name = ""
    if system() == "Darwin":
        for scutil in ("scutil", "/usr/sbin/scutil"):          # a launchd service may not have /usr/sbin on PATH
            try:
                name = subprocess.run([scutil, "--get", "ComputerName"], capture_output=True, text=True, timeout=3).stdout.strip()
                break
            except (OSError, subprocess.TimeoutExpired):
                continue
    name = name or hostname().split(".")[0]
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-")[:40] or "machine"


def toplevel(path):
    out = _git(path, "rev-parse", "--show-toplevel")
    return out.strip() if out and out.strip() else None


SKIP_DIRS = {"node_modules", "venv", ".venv", "__pycache__", "dist", "build", "data", "site-packages", ".cache"}
# Folders whose repositories are tool scratch, caches or vendored code, not projects somebody works on. Matched anywhere in a path.
NOISE_PARTS = ("/.hermes/", "/.config/", "/.cache/", "/.local/", "/.npm/", "/.cargo/", "/.opencode/", "/vendor/", "/node_modules/", "/site-packages/",
               "/scratch/", "/scratchpad/", "/.Trash/", "/Library/",
               "/idea-builds/")      # copies an idea is built in: their branch already shows under Needs you as [REVIEW]


def is_noise(path):
    """True for a repository inside a tool's cache or scratch folder or vendored code (such folders are not projects)."""
    p = str(path).replace("\\", "/").rstrip("/") + "/"
    return any(part in p for part in NOISE_PARTS)


def norm_remote(url):
    """One comparable key for a remote URL, so the same repository cloned on two computers matches: 'host/owner/name', lower case, no .git or credentials."""
    u = str(url or "").strip()
    if not u:
        return ""
    u = re.sub(r"^[a-z+]+://", "", u, flags=re.I)
    u = re.sub(r"^[^@/]*@", "", u)                          # user@ or token@
    m = re.match(r"^([^/:]+):(?!\d+/)(.*)$", u)            # scp style host:owner/name (a numeric port is kept as part of the host)
    if m:
        u = m.group(1) + "/" + m.group(2)
    u = re.sub(r"\.git$", "", u.rstrip("/"))
    return u.lower()[:200]


def find_repos(path, depth=2, budget=300, limit=6):
    """Repositories for a project folder: the repo containing it, or else repos nested up to `depth` levels below it."""
    top = toplevel(path)
    if top:
        return [top]
    found, queue, seen = [], [(str(path), 0)], 0
    while queue and seen < budget:
        d, level = queue.pop(0)
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        seen += 1
        if any(e.name == ".git" for e in entries):
            found.append(d)
            continue
        if level < depth:
            queue += [(e.path, level + 1) for e in sorted(entries, key=lambda e: e.name)
                      if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in SKIP_DIRS]
    return found[:limit]


SCAN_AT = {"dir": ""}          # the folder a scan is opening right now, so a blocked one can be named


def scan_repos(root, depth=4, budget=3000):
    """Every repository under `root` (a development folder such as ~/Projects), not descending into a repo once found."""
    root = os.path.expanduser(str(root))
    found, queue, seen = [], [(root, 0)], 0
    while queue and seen < budget:
        d, level = queue.pop(0)
        SCAN_AT["dir"] = d
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        seen += 1
        if any(e.name == ".git" for e in entries):
            if not is_noise(d):
                found.append(d)
            continue
        if level < depth:
            queue += [(e.path, level + 1) for e in sorted(entries, key=lambda e: e.name)
                      if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in SKIP_DIRS
                      and e.name not in ("Library", "Applications")]
    SCAN_AT["dir"] = ""
    return found


def last_commit_time(top):
    try:
        return int((_git(top, "log", "-1", "--format=%ct") or "0").strip() or 0)
    except ValueError:
        return 0


def pick_repos(items, scan=(), max_repos=14, known=()):
    """{repo folder: project label}. Repos found from agent folders (`items`) come first, then repos in folders the coding tools have been used in
    (`known`, newest first: no configured folder needed), then repos found by scanning the `scan` folders, most recently committed first, up to `max_repos`."""
    tops = {}
    for it in items:
        p, project = it if isinstance(it, tuple) else (it, None)
        for t in (find_repos(p) if os.path.isdir(p) else []):
            if "/idea-builds/" not in str(t).replace("\\", "/") + "/":      # an idea's build copy, even with its agent still open: the branch shows under Needs you
                tops.setdefault(t, project)
    too_wide = {os.path.realpath(str(Path.home())), "/"}          # a session started in the home folder must not make us search all of it
    for p in known:
        if len(tops) >= max_repos:
            break
        if os.path.realpath(p) in too_wide or is_noise(p):
            continue
        for t in (find_repos(p) if os.path.isdir(p) else []):
            if not is_noise(t):
                tops.setdefault(t, None)
    extra = {}
    for root in scan:
        label = os.path.basename(os.path.expanduser(str(root)).rstrip("/"))
        for t in scan_repos(root):
            if t not in tops:
                extra.setdefault(t, label)
    ranked = sorted(extra, key=last_commit_time, reverse=True)
    for t in ranked[:max(0, max_repos - len(tops))]:
        tops[t] = extra[t]
    return dict(list(tops.items())[:max_repos])


def collect_repo(path, n=60):
    top = toplevel(path)
    if not top:
        return None
    n = max(5, min(int(n), 200))
    fmt = FIELD.join(["%H", "%P", "%ct", "%an", "%D", "%s"]) + REC
    out = _git(top, "log", "--branches", "--remotes", "--topo-order", f"-n{n}", f"--format={fmt}")
    commits = []
    for rec in (out or "").split(REC):
        f = rec.strip("\n").split(FIELD)
        if len(f) < 6 or not f[0]:
            continue
        commits.append({"h": f[0], "p": f[1].split(), "t": int(f[2] or 0), "a": f[3][:40],
                        "r": [x.strip() for x in f[4].split(",") if x.strip()], "s": f[5][:140]})
    branch = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    dirty = len([ln for ln in (_git(top, "status", "--porcelain") or "").splitlines() if ln.strip()])
    behind, ahead = 0, (0 if not commits else -1)                  # ahead -1: the branch has no upstream yet (a push would publish it)
    lr = (_git(top, "rev-list", "--left-right", "--count", "@{u}...HEAD") or "").split()
    if len(lr) == 2 and all(x.isdigit() for x in lr):
        behind, ahead = int(lr[0]), int(lr[1])
    remote = norm_remote(_git(top, "config", "--get", "remote.origin.url") or "")
    return {"name": Path(top).name, "path": top, "branch": branch, "dirty": dirty, "ahead": ahead, "behind": behind, "remote": remote, "commits": commits,
            "review": agent_branches(top)}


def clean_repo(d, max_commits=200):
    """Validate a repo snapshot pushed by another machine. Returns a cleaned dict or None."""
    try:
        commits = []
        for c in d["commits"][:max_commits]:
            h = str(c["h"])
            ps = [str(x) for x in c["p"][:8]]
            if not HEX.match(h) or not all(HEX.match(x) for x in ps):
                return None
            commits.append({"h": h, "p": ps, "t": int(c["t"]), "a": str(c.get("a", ""))[:40],
                            "r": [str(x)[:60] for x in c.get("r", [])[:10]], "s": str(c.get("s", ""))[:140]})
        return {"name": str(d["name"])[:60], "path": str(d.get("path", ""))[:200], "branch": str(d.get("branch", ""))[:80],
                "project": str(d.get("project") or "")[:60], "remote": norm_remote(d.get("remote")), "ahead": max(-1, min(int(d.get("ahead", 0)), 100000)), "behind": max(0, min(int(d.get("behind", 0)), 100000)), "dirty": max(0, int(d.get("dirty", 0))), "commits": commits,
                "review": clean_branches(d.get("review"))}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def layout(commits):
    """Rows newest-first. Each row: {"c": [[char, lane], ...], h, t, a, s, r, tip, head, merge, root}."""
    lanes, rows = [], []
    for c in commits:
        waiting = [k for k, x in enumerate(lanes) if x == c["h"]]
        tip = not waiting
        if tip:
            free = [k for k, x in enumerate(lanes) if x is None]
            i = free[0] if free else len(lanes)
            if i == len(lanes):
                lanes.append(None)
            lanes[i] = c["h"]
            waiting = [i]
        else:
            i = waiting[0]
        before = list(lanes)
        for k in waiting[1:]:
            lanes[k] = None
        ps = c["p"]
        lanes[i] = ps[0] if ps else None
        joins = []
        for p in ps[1:]:
            if p in lanes:
                joins.append(lanes.index(p))
            else:
                free = [k for k, x in enumerate(lanes) if x is None]
                j = free[0] if free else len(lanes)
                if j == len(lanes):
                    lanes.append(None)
                lanes[j] = p
                joins.append(j)
        cells = [[" ", None] for _ in range(2 * len(lanes))]
        for k, x in enumerate(before):
            if x is not None and k not in waiting:
                cells[2 * k] = ["│", k]
        head = any(r.startswith("HEAD") for r in c["r"])
        refs = [r.replace("HEAD -> ", "") for r in c["r"] if not r.endswith("/HEAD") and r != "HEAD"]
        cells[2 * i] = [HEAD if head else (BUD if tip and refs else NODE), i]

        def link(a, b, end):
            lo, hi = sorted((a, b))
            for x in range(2 * lo + 1, 2 * hi):
                if cells[x][0] == " ":
                    cells[x] = ["─", b]
            cells[2 * b] = [end, b]

        for k in waiting[1:]:
            link(i, k, "╯")
        for j in joins:
            link(i, j, "┤" if j < len(before) and before[j] is not None else "╮")
        rows.append({"c": cells, "h": c["h"][:8], "t": c["t"], "a": c["a"], "s": c["s"], "r": refs,
                     "tip": tip and bool(refs), "head": head, "merge": len(ps) > 1, "root": not ps})
    width = max((len(r["c"]) for r in rows), default=0)
    for r in rows:
        r["c"] += [[" ", None]] * (width - len(r["c"]))
    return rows


def render_text(repo, color=False, n=30):
    """Plain (or ANSI green) ASCII tree for a terminal. Newest commit on top, the root at the bottom."""
    g = (lambda s, lane: f"\x1b[{92 if lane == 0 else 32}m{s}\x1b[0m") if color else (lambda s, lane: s)
    head = f"{repo['name']}  {repo['branch']}" + (f"  *{repo['dirty']} uncommitted" if repo["dirty"] else "")
    lines = [head, "-" * len(head)]
    for r in layout(repo["commits"][:n]):
        tree = "".join(g(ch, ln) if ln is not None else ch for ch, ln in r["c"])
        refs = f"  ({', '.join(r['r'])})" if r["r"] else ""
        lines.append(f"{tree} {r['h']} {r['s']}{refs}")
    return "\n".join(lines)


# ---------- looking at changes, and the two writes the God View offers (commit everything, fast-forward pull) ----------
def _run(path, *args, timeout=20, env=None):
    """(returncode, stdout, stderr) of a git command, or (None, '', reason) if git could not run."""
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-C", str(path), *args], capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, **env} if env else None)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "", str(e)[:120]
    return p.returncode, p.stdout, p.stderr


def _cap(text, n):
    return text if len(text) <= n else text[:n] + f"\n… cut: {len(text) - n} more characters not shown"


def show_commit(top, rev, max_chars=60000):
    """One commit as text: header, changed files and patch. `rev` must be a hex commit id."""
    if not HEX.match(str(rev or "")):
        return None
    rc, out, _ = _run(top, "show", "--no-color", "--stat", "--patch", "--format=commit %H%nAuthor: %an%nDate:   %ad%n%n    %s%n%b", rev)
    return _cap(out, max_chars) if rc == 0 else None


def worktree_diff(top, max_chars=60000):
    """What is uncommitted: `git status --short` and the patch against HEAD (or the staged patch in a repo with no commits yet)."""
    _, status, _ = _run(top, "status", "--short")
    rc, patch, _ = _run(top, "diff", "--no-color", "--stat", "--patch", "HEAD")
    if rc != 0:
        rc, patch, _ = _run(top, "diff", "--no-color", "--stat", "--patch", "--cached")
    _, names, _ = _run(top, "ls-files", "--others", "--exclude-standard", "-z", "--full-name")
    new, listed = "", []
    for u in [x for x in names.split("\0") if x]:
        part = new_file_patch(top, u) if len(new) < max_chars else None
        if part:
            new += part
        else:
            listed.append(u)
    text = (status.strip() or "nothing uncommitted") + "\n\n" + fair_cut((patch or "") + new, max_chars - min(len(status), 4000) - 3000)
    if listed:
        text += "\nUntracked files (not shown in the patch until they are added):\n" + "\n".join("  " + u for u in listed[:40])
    return _cap(text, max_chars)


NEW_FILE_MAX = 200_000
PRIVATE_FILE = re.compile(r"(^|/)(\.env[^/]*|\.netrc|\.npmrc|\.pypirc|id_[a-z0-9]+|[^/]*\.(pem|key|p8|p12|pfx|keystore|jks)|[^/]*(secret|credential|password|token)[^/]*)$", re.I)


def new_file_patch(top, name):
    """A file git doesn't know yet, as a patch that adds it. None if it is not text, too big, or likely to hold keys: then only its name is shown."""
    p = os.path.join(top, name)
    try:
        if PRIVATE_FILE.search(name) or os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > NEW_FILE_MAX:
            return None
        with open(p, "rb") as f:
            raw = f.read()
        if b"\0" in raw:
            return None
        lines = raw.decode("utf-8").split("\n")
    except (OSError, UnicodeDecodeError):
        return None
    if lines[-1] == "":
        lines.pop()
    head = f"diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n"
    return head + (f"@@ -0,0 +1,{len(lines)} @@\n" + "".join("+" + ln.rstrip("\r") + "\n" for ln in lines) if lines else "")


def fair_cut(patch, room):
    """A patch that fits in `room`: small files stay whole, and only the long ones lose their end, so one big file never hides the others."""
    if len(patch) <= room:
        return patch
    at = [m.start() for m in re.finditer(r"^diff --git ", patch, re.M)]
    if not at:
        return _cap(patch, max(0, room))
    parts = [patch[a:b] for a, b in zip(at, at[1:] + [len(patch)])]
    left, share = max(0, room - at[0]), 0
    for i, n in enumerate(sorted(len(x) for x in parts)):       # the largest size every file may have
        share = left // (len(parts) - i)
        if n > share:
            break
        left -= n
    out = patch[:at[0]]
    for x in parts:
        if len(x) > share:
            keep = x[:max(0, share - 80)].rsplit("\n", 1)[0]
            gone = x[len(keep):].strip("\n").split("\n")
            x = keep + f"\n… cut: {len(gone)} more lines (+{sum(g.startswith('+') for g in gone)} -{sum(g.startswith('-') for g in gone)})\n"
        out += x
    return out


# ---------- where a session really works ----------
EDIT_TOOLS = {"edit", "write", "multiedit", "notebookedit", "apply_patch", "patch", "create_file", "str_replace_editor"}
SHELL_TOOLS = {"exec", "bash", "shell", "exec_command", "local_shell", "local_shell_call", "container.exec", "terminal"}
FILE_TOOLS = {"read", "grep", "glob", "list", "ls", "view_image"}
CD = re.compile(r"""(?:^|[;&|(\s])cd\s+(?:"([^"]+)"|'([^']+)'|((?:\\.|[^\s;&|)])+))""")


def worked_in(paths, cwd, messages):
    """{repository: weight} for the repositories a session worked in, from its chat's one-line tool labels. An edited file counts most, and what
    was done last counts more. A session often starts in one folder (or the home folder) and works in another."""
    m = re.match(r"^(/(?:Users|home)/[^/]+|/root)(?=/|$)", str(cwd or ""))
    home = m.group(1) if m else None

    def full(p, base):
        p = re.sub(r"\\(.)", r"\1", p)
        if home and (p == "~" or p.startswith("~/")):
            p = home + p[1:]
        return os.path.normpath(os.path.join(base or "/", p))

    def holds(top, p):
        return p == top or p.startswith(top.rstrip("/") + "/")

    def owner(p):
        return max((t for t in paths if holds(t, p)), key=len, default=None)

    items = [x for msg in messages or [] for x in msg.get("items") or [] if isinstance(x, dict) and x.get("t") == "tool"]
    found, age = {}, 1.0
    for x in reversed(items[-400:]):
        tool, said = str(x.get("name") or "").lower(), str(x.get("summary") or "")
        if tool not in EDIT_TOOLS | SHELL_TOOLS | FILE_TOOLS or not said:
            continue
        base = full(str(x["dir"]), cwd) if x.get("dir") else cwd
        hits = set()
        if tool in SHELL_TOOLS:
            for c in CD.finditer(said):
                base = full(c.group(1) or c.group(2) or c.group(3), base)
            for t in paths:
                names = [t, t.replace(" ", "\\ ")]
                if home and holds(home, t):
                    names += ["~" + n[len(home):] for n in names]
                near = os.path.relpath(t, base) if base else "."
                if any(re.search(r"(?<![\w/.~-])" + re.escape(n) + r"(?![\w.-])", said) for n in names) \
                        or near != "." and not near.startswith("../../..") and re.search(r"(?<![\w/.~-])" + re.escape(near) + r"/", said):
                    hits.add(t)
            hits = {t for t in hits if not any(o != t and holds(t, o) for o in hits)} or {owner(base or "")}      # a repository inside another one is the one that is meant
        else:
            if tool in ("apply_patch", "patch"):
                f = re.search(r"\*\*\* (?:Update|Add|Delete) File: (.+?)(?= @@| \+| \*\*\*|$)", said)
                said = f.group(1) if f else "."
            hits = {owner(full(said, base))}
        for t in hits - {None}:
            found[t] = found.get(t, 0) + (5 if tool in EDIT_TOOLS else 1) * age
        age *= 0.98
    return found


def own_commits(commits):
    """The commits of the branch that is checked out, newest first: not the other branches' ones the tree shows."""
    by = {c["h"]: c for c in commits}
    todo = [c["h"] for c in commits if any(r == "HEAD" or r.startswith("HEAD ->") for r in c.get("r") or [])][:1]
    mine = set()
    while todo:
        h = todo.pop()
        if h in by and h not in mine:
            mine.add(h)
            todo += by[h]["p"]
    return [c for c in commits if c["h"] in mine]


def commit_all(top, message):
    """Add everything and commit with `message`. Returns (ok, text). Hooks run as usual; nothing is pushed."""
    msg = " ".join(str(message or "").split())
    if not 3 <= len(msg) <= 500:
        return False, "write a commit message of 3 to 500 characters"
    rc, status, _ = _run(top, "status", "--porcelain")
    if rc != 0:
        return False, "could not read the repository status"
    if not status.strip():
        return False, "nothing to commit"
    rc, _, err = _run(top, "add", "-A", timeout=60)
    if rc != 0:
        return False, "git add failed: " + err.strip()[:160]
    rc, out, err = _run(top, "commit", "-m", msg, timeout=120)
    return (True, (out.strip().splitlines() or ["committed"])[0]) if rc == 0 else (False, "git commit failed: " + (err or out).strip()[:200])


def pull_ff(top):
    """Fetch and fast-forward the current branch. Never merges, rebases or overwrites local changes. Returns (ok, text)."""
    rc, out, err = _run(top, "pull", "--ff-only", timeout=90, env={"GIT_TERMINAL_PROMPT": "0"})
    return (True, (out.strip().splitlines() or ["already up to date"])[-1]) if rc == 0 else (False, "git pull failed: " + (err or out).strip()[:200])


def push_current(top):
    """Push the current branch to origin (a branch with no upstream is published and tracked). Never forces. Returns (ok, text)."""
    rc, br, _ = _run(top, "rev-parse", "--abbrev-ref", "HEAD")
    br = br.strip()
    if rc != 0 or not br or br == "HEAD":
        return False, "not on a branch (detached HEAD)"
    rc, _, _ = _run(top, "remote", "get-url", "origin")
    if rc != 0:
        return False, "this repository has no origin remote"
    rc, _, _ = _run(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    new = rc != 0
    rc, out, err = _run(top, *(["push", "-u", "origin", br] if new else ["push"]), timeout=120, env={"GIT_TERMINAL_PROMPT": "0"})
    if rc == 0:
        return True, f"pushed {br}" + (" (new branch on origin)" if new else "")
    return False, "git push failed: " + " ".join((err or out).strip().split())[:200]


# ---------- branches agents made (assistant/..., self-improve/..., self-review/..., gv/... for an isolated session): review, merge or set aside ----------
PREFIX_FILE = os.path.expanduser("~/.config/godview/branch-prefixes")     # one more prefix per line, e.g. an assistant's own name
PREFIXES, AGENT_BRANCH = [], None
TOOLS_OWN = ("claude", "codex", "copilot", "cursor", "devin")           # what these tools call the branches they make themselves


def know_prefixes(*more):
    """Treat <prefix>/... as branches agents made, besides the usual ones and those in PREFIX_FILE."""
    global PREFIXES, AGENT_BRANCH
    try:
        with open(PREFIX_FILE) as f:
            saved = f.read().split()
    except (OSError, ValueError):
        saved = []
    PREFIXES = list(dict.fromkeys(p for p in ["assistant", "self-improve", "self-review", "gv", *TOOLS_OWN, *saved, *more] if re.match(r"^[a-z][a-z0-9-]{0,30}$", p)))
    AGENT_BRANCH = re.compile("^(" + "|".join(PREFIXES) + r")/[A-Za-z0-9._-]{1,60}$")


know_prefixes()
SET_ASIDE = "set-aside/"


def main_checkout(top):
    """The main working tree of a repository, also when TOP is a linked worktree (a branch is merged there, not in the worktree)."""
    common = (_git(top, "rev-parse", "--git-common-dir") or "").strip()
    if not common:
        return top
    common = os.path.normpath(os.path.join(top, common))
    return os.path.dirname(common) if os.path.basename(common) == ".git" else top


def branch_worktree(top, branch):
    """The linked worktree (not the main checkout) that has BRANCH checked out, or None."""
    main = os.path.realpath(main_checkout(top))
    path = None
    for ln in (_git(top, "worktree", "list", "--porcelain") or "").splitlines():
        if ln.startswith("worktree "):
            path = ln[9:].strip()
        elif ln.strip() == f"branch refs/heads/{branch}" and path and os.path.realpath(path) != main:
            return path
    return None


def _dirty(path):
    rc, status, _ = _run(path, "status", "--porcelain")
    return rc != 0 or bool(status.strip())


def base_branch(top):
    """The branch agent work goes back into: main, master, or what origin/HEAD points at."""
    for b in ("main", "master"):
        if _git(top, "rev-parse", "--verify", "-q", "refs/heads/" + b) is not None:
            return b
    ref = (_git(top, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD") or "").strip()
    if "/" in ref:
        return ref.split("/", 1)[1]
    cur = (_git(top, "symbolic-ref", "-q", "--short", "HEAD") or "").strip()      # no main at all (one feature branch): the branch in use
    return cur if cur and not AGENT_BRANCH.match(cur) and not cur.startswith(SET_ASIDE) else None


def agent_branches(top, limit=8):
    """Agent branches with work the base does not have yet, newest first: [{name, base, ahead, t, s}]. Read-only."""
    base = base_branch(top)
    if not base:
        return []
    out = _git(top, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)\x1f%(committerdate:unix)\x1f%(subject)",
               *("refs/heads/" + p for p in PREFIXES)) or ""
    rows = []
    for ln in out.splitlines():
        f = ln.split(FIELD)
        if len(f) < 3 or not AGENT_BRANCH.match(f[0]):
            continue
        n = (_git(top, "rev-list", "--count", f"{base}..{f[0]}") or "").strip()
        if n.isdigit() and int(n) > 0:
            rows.append({"name": f[0], "base": base, "ahead": int(n), "t": int(f[1] or 0), "s": f[2][:140]})
        if len(rows) >= limit:
            break
    return rows


def clean_branches(items):
    out = []
    for b in (items or [])[:8] if isinstance(items, list) else []:
        try:
            if AGENT_BRANCH.match(str(b["name"])) and re.match(r"^[A-Za-z0-9._/-]{1,80}$", str(b["base"])):
                out.append({"name": str(b["name"]), "base": str(b["base"]), "ahead": max(0, min(int(b["ahead"]), 100000)), "t": int(b["t"]), "s": str(b.get("s", ""))[:140]})
        except (KeyError, TypeError, ValueError):
            pass
    return out


def branch_diff(top, branch, max_chars=60000):
    """What merging the branch would bring in: its commits, then the patch against the base (three-dot, so base changes are left out)."""
    if not AGENT_BRANCH.match(str(branch or "")):
        return None
    base = base_branch(top)
    if not base or _git(top, "rev-parse", "--verify", "-q", "refs/heads/" + branch) is None:
        return None
    _, log, _ = _run(top, "log", "--no-color", "--format=%h %s (%cr)", f"{base}..{branch}")
    _, patch, _ = _run(top, "diff", "--no-color", "--stat", "--patch", f"{base}...{branch}")
    return _cap(f"{branch} → {base}\n\nCommits:\n{log.strip()}\n\n{patch}", max_chars)


def merge_branch(top, branch):
    """Merge an agent branch into the base with a merge commit. Refuses with uncommitted changes; on a conflict it aborts and
    leaves everything as it was. Never pushes, never deletes. Returns (ok, text)."""
    if not AGENT_BRANCH.match(str(branch or "")):
        return False, "only agent branches (" + ", ".join(p + "/" for p in PREFIXES) + ") can be merged here"
    top = main_checkout(top)
    base = base_branch(top)
    if not base:
        return False, "could not tell the main branch of this repository"
    if _git(top, "rev-parse", "--verify", "-q", "refs/heads/" + branch) is None:
        return False, "no such branch"
    wt = branch_worktree(top, branch)
    if wt and _dirty(wt):
        return False, f"its worktree ({wt}) has uncommitted changes: wrap the session up (W) or commit first"
    rc, status, _ = _run(top, "status", "--porcelain", "--untracked-files=no")
    if rc != 0 or status.strip():
        return False, "this repository has uncommitted changes: commit or discard them first (an agent may still be working)"
    cur = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if cur != base:
        rc, _, err = _run(top, "checkout", "-q", base)
        if rc != 0:
            return False, f"could not switch to {base}: " + err.strip()[:160]
    rc, out, err = _run(top, "merge", "--no-ff", "--no-edit", "-m", f"Merge {branch} (reviewed in the God View)", branch, timeout=60)
    if rc != 0:
        _run(top, "merge", "--abort")
        if cur and cur != base:
            _run(top, "checkout", "-q", cur)
        return False, "merge conflict: nothing was changed. Ask the agent to rebase its branch on " + base
    return True, f"merged {branch} into {base} (not pushed). The branch is kept; set it aside when you are done with it."


def set_aside(top, branch):
    """Rename an agent branch to set-aside/<name>: out of the review list, but nothing is lost. Returns (ok, text)."""
    if not AGENT_BRANCH.match(str(branch or "")):
        return False, "only agent branches can be set aside here"
    top = main_checkout(top)
    wt, note = branch_worktree(top, branch), ""
    if wt:                                                          # an isolated session's own checkout: gone, the branch kept
        if _dirty(wt):
            return False, f"its worktree ({wt}) has uncommitted changes: commit them or wrap the session up (W) first"
        if branch.split("/", 1)[0] in TOOLS_OWN:                    # the tool made that folder, and may still be at work in it
            return False, f"it is checked out in a folder God View didn't make ({wt}): remove that worktree first"
        rc, _, err = _run(top, "worktree", "remove", wt)            # never --force
        if rc != 0:
            return False, "could not remove its worktree: " + err.strip()[:160]
        note = f"; its worktree folder {wt} was removed"
    cur = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if cur == branch:
        base = base_branch(top)
        rc, status, _ = _run(top, "status", "--porcelain", "--untracked-files=no")
        if not base or rc != 0 or status.strip():
            return False, "that branch is checked out with uncommitted changes (an agent may still be working on it)"
        rc, _, err = _run(top, "checkout", "-q", base)
        if rc != 0:
            return False, f"could not switch to {base}: " + err.strip()[:160]
    rc, _, err = _run(top, "branch", "-m", branch, SET_ASIDE + branch)
    return (True, f"set aside as {SET_ASIDE}{branch} (restore with: git branch -m {SET_ASIDE}{branch} {branch}){note}") if rc == 0 else (False, "rename failed: " + err.strip()[:160])


# ---------- idea builds: a separate checkout on its own branch, so the folder the person works in is never touched ----------
WORKTREE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{2,60}$")


def add_worktree(top, branch, name, root="~/idea-builds"):
    """git worktree add -b BRANCH ~/idea-builds/NAME BASE. Returns (ok, path or reason). Never touches the main checkout."""
    if not AGENT_BRANCH.match(str(branch or "")) or not WORKTREE_NAME.match(str(name or "")):
        return False, "bad branch or folder name"
    base = base_branch(top)
    if not base:
        return False, "could not tell the main branch of this repository"
    dest = os.path.join(os.path.expanduser(root), name)
    if os.path.exists(dest):
        return False, f"{dest} already exists"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    rc, _, err = _run(top, "worktree", "add", "-q", "-b", branch, dest, base, timeout=60)
    return (True, dest) if rc == 0 else (False, "git worktree add failed: " + err.strip()[:160])


INCLUDE, INCLUDE_FILES, INCLUDE_BYTES = ".worktreeinclude", 200, 50_000_000


def copy_included(top, dest):
    """Copy what git ignores and the project's .worktreeinclude names (like .env) into a new worktree. It is the file Claude Code reads for
    its own worktrees, written like .gitignore. Never a tracked file, a link, anything outside the project or over a file that is there.
    Returns how many were copied."""
    import shutil
    if not os.path.isfile(os.path.join(top, INCLUDE)):
        return 0
    named = _git(top, "ls-files", "-z", "--others", "--ignored", f"--exclude-from={os.path.join(top, INCLUDE)}") or ""
    ignored = set((_git(top, "ls-files", "-z", "--others", "--ignored", "--exclude-standard") or "").split("\0"))
    done = size = 0
    real, into = os.path.realpath(top), os.path.realpath(dest)
    for rel in named.split("\0"):
        parts = [x for x in rel.split("/") if x not in ("", ".")]
        if not parts or any(x == ".." for x in parts) or os.path.isabs(rel):
            continue
        src = os.path.join(real, *parts)
        to = os.path.join(into, *parts)
        if rel not in ignored or os.path.realpath(src) != src or not os.path.isfile(src) or os.path.lexists(to):
            continue
        # refuse to make or copy through a link inside the new worktree (it could point anywhere)
        cur, ok = into, True
        for part in parts[:-1]:
            cur = os.path.join(cur, part)
            if os.path.lexists(cur):
                if os.path.islink(cur) or not os.path.isdir(cur) or os.path.realpath(cur) != cur:
                    ok = False
                    break
        if not ok:
            continue
        size += os.path.getsize(src)
        if done >= INCLUDE_FILES or size > INCLUDE_BYTES:
            break
        try:
            os.makedirs(os.path.dirname(to), exist_ok=True)
            if not (os.path.realpath(os.path.dirname(to)) + os.sep).startswith(into + os.sep):
                continue
            shutil.copy2(src, to)
            done += 1
        except OSError:
            continue
    return done


def session_worktree(top, tool, root="~/gv-worktrees", now=None):
    """An isolated session's own checkout: git worktree add -b gv/TOOL-MMDD-HHMMSS ~/gv-worktrees/REPO-TOOL-MMDD-HHMMSS from the main
    branch. The folder the person works in is never touched. Returns (ok, path or reason)."""
    tool = re.sub(r"[^a-z0-9]+", "", str(tool or "agent").lower())[:12] or "agent"
    stamp = time.strftime("%m%d-%H%M%S", time.localtime(now))
    repo = re.sub(r"[^a-z0-9]+", "-", os.path.basename(main_checkout(top).rstrip("/")).lower()).strip("-")[:24].strip("-") or "repo"
    ok, dest = add_worktree(main_checkout(top), f"gv/{tool}-{stamp}", f"{repo}-{tool}-{stamp}", root)
    if ok:
        copy_included(main_checkout(top), dest)
    return ok, dest


def project_brief(top, max_chars=9000):
    """What a model needs to suggest ideas: README start, the file list and recent commit subjects. Read-only."""
    parts = []
    for name in ("README.md", "README", "readme.md", "README.rst", "CLAUDE.md", "AGENTS.md"):
        f = os.path.join(top, name)
        if os.path.isfile(f):
            try:
                parts.append(f"{name}:\n" + open(f, encoding="utf-8", errors="replace").read(3500))
            except OSError:
                pass
            break
    files = (_git(top, "ls-files") or "").splitlines()
    heads = []                                                           # what it already does: headings of its docs
    docs = [f for f in files if re.search(r"(^|/)(docs?/|README|CHANGELOG|FEATURES|.*-docs?\.(html|md)$)", f, re.I) and f.lower().endswith((".md", ".html"))][:6]
    for f in docs:
        try:
            txt = open(os.path.join(top, f), encoding="utf-8", errors="replace").read(400000)
        except OSError:
            continue
        hs = re.findall(r"^#{1,3} +(.+)$", txt, re.M) + [re.sub(r"<[^>]+>", "", h) for h in re.findall(r"<h[23][^>]*>(.*?)</h[23]>", txt, re.S)]
        if hs:
            heads.append(f"{f}: " + " | ".join(" ".join(h.split())[:60] for h in hs[:60]))
    if heads:
        parts.append("Existing features (doc headings):\n" + "\n".join(heads)[:3000])
    parts.append(f"Files ({len(files)}):\n" + "\n".join(files[:150]))
    log = _git(top, "log", "--no-color", "-n25", "--format=%s") or ""
    parts.append("Recent commits:\n" + log)
    return "\n\n".join(parts)[:max_chars]


# ---------- what a session's folder has changed, as a small count (cheap, cached, never blocks the caller) ----------
SHORTSTAT = re.compile(r"(\d+) insertion|(\d+) deletion")
CHANGES_TTL = 45                  # seconds a folder's count is reused
_CHANGES = {}                     # path -> (time, value)
_CHANGES_BUSY = set()
_CHANGES_SEM = None
_CHANGES_LOCK = threading.Lock()
CHANGES_KEEP = 500                # folders remembered at most; the oldest stale ones are dropped


def change_stat(path, now=None):
    """{"files", "add", "del", "commits_today", "head", "sig"} for the repository holding `path`, or None (not a repo, or the home folder).
    files counts uncommitted paths (untracked included); add/del are the uncommitted line counts against HEAD; sig changes whenever any of it does."""
    import hashlib
    import time as _t
    if not path:
        return None
    top = toplevel(path)
    if not top or os.path.realpath(top) == os.path.realpath(os.path.expanduser("~")):
        return None
    status = _git(top, "status", "--porcelain", timeout=6)
    if status is None:
        return None
    short = _git(top, "diff", "--shortstat", "HEAD", timeout=6) or ""
    add = sum(int(a) for a, _ in SHORTSTAT.findall(short) if a)
    dele = sum(int(d) for _, d in SHORTSTAT.findall(short) if d)
    head = (_git(top, "rev-parse", "--short", "HEAD", timeout=4) or "").strip()
    now = now or _t.time()
    midnight = _t.mktime(_t.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    today = (_git(top, "rev-list", "--count", f"--since={int(midnight)}", "HEAD", timeout=4) or "0").strip()
    files = [ln for ln in status.splitlines() if ln.strip()]
    sig = hashlib.sha1((status + short + head).encode()).hexdigest()[:10]
    return {"files": len(files), "add": add, "del": dele, "commits_today": int(today) if today.isdigit() else 0, "head": head, "sig": sig,
            "top": top}


def changes_cached(path, now=None, compute=None, background=True):
    """The last count for `path` (None until one exists); a stale or missing count is recomputed in a background thread, two at a time at most."""
    import time as _t
    global _CHANGES_SEM
    if not path:
        return None
    now = now or _t.time()
    with _CHANGES_LOCK:
        hit = _CHANGES.get(path)
        if hit and now - hit[0] < CHANGES_TTL:
            return hit[1]
        fn = compute or change_stat
        if not background:
            v = fn(path)
            _store_change(path, now, v)
            return v
        if path not in _CHANGES_BUSY:
            _CHANGES_BUSY.add(path)
            if _CHANGES_SEM is None:
                _CHANGES_SEM = threading.Semaphore(2)
            sem = _CHANGES_SEM

            def work():
                try:
                    with sem:
                        v = fn(path)
                except Exception:
                    v = None
                with _CHANGES_LOCK:
                    _store_change(path, _t.time(), v)
                    _CHANGES_BUSY.discard(path)
            threading.Thread(target=work, daemon=True).start()
        return hit[1] if hit else None


def _store_change(path, now, value):
    _CHANGES[path] = (now, value)
    if len(_CHANGES) > CHANGES_KEEP:
        cutoff = now - CHANGES_TTL
        for k, (t, _) in list(_CHANGES.items()):
            if k != path and t < cutoff:
                _CHANGES.pop(k, None)
        while len(_CHANGES) > CHANGES_KEEP:
            _CHANGES.pop(next(iter(_CHANGES)))

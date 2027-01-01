"""From an agent's branch to a pull request, through git and the `gh` tool this computer is signed in with.

A pull request shows the branch to others, so nothing leaves this computer before a person has seen where it goes, what it is called and what it
says, and pressed the button. It is for the exact commit they saw. Never forced, never the main branch, and never merged from here.
Standard library only."""
import json
import re

import gitview
import pulls

REMOTE_RE = re.compile(r"^(?:https://(?:[^/@\s]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")
TITLE_MAX, TEXT_MAX = 200, 20_000


def repo_of(top, push=False):
    """owner/name of origin when that is on GitHub, else None."""
    _, out, _ = gitview._run(top, "remote", "get-url", *(["--push"] if push else []), "origin")
    m = REMOTE_RE.match(out.strip())
    return m.group(1) if m else None


def _last(out, otherwise):
    return (str(out).strip().splitlines() or [otherwise])[-1][:300]


def _json(run, *args):
    """(value, why). `why` in words a person can act on."""
    code, out = run(*args)
    if code is None:
        return None, "this computer has no gh (the GitHub command line tool)"
    if code:
        return None, "this computer is not signed in to GitHub: run gh auth login there" if "auth login" in out or "401" in out else _last(out, "GitHub did not answer")
    try:
        return json.loads(out), None
    except ValueError:
        return None, "GitHub's answer can't be read"


def _branch(top, branch):
    """What is checked every time, here and again when it is pressed: (facts, None) or (None, why)."""
    if not gitview.AGENT_BRANCH.match(str(branch or "")):
        return None, "only branches agents made can be sent from here"
    top = gitview.main_checkout(top)
    repo = repo_of(top)
    if not repo:
        return None, "this project's origin is not on GitHub"
    if repo_of(top, push=True) != repo:
        return None, "this project pushes to another place than it reads from: open the pull request by hand"
    base, head = gitview.base_branch(top), (gitview._git(top, "rev-parse", "--verify", "-q", "refs/heads/" + branch) or "").strip()
    if not head:
        return None, "no such branch"
    if not base or base == branch:
        return None, "could not tell the main branch of this repository"
    at = gitview.branch_worktree(top, branch) or (top if (gitview._git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() == branch else None)
    if at and gitview._dirty(at):
        return None, "the agent's folder has changes that are not committed: wrap the session up first"
    return {"top": top, "repo": repo, "branch": branch, "base": base, "head": head}, None


def plan(top, branch, run=pulls._run):
    """What a pull request for this branch would be. Changes nothing. Returns (ok, dict or why)."""
    b, why = _branch(top, branch)
    if why:
        return False, why
    top = b.pop("top")
    log = [x.split("\x1f") for x in (gitview._git(top, "log", "--reverse", "--format=%s\x1f%b\x1e", f"{b['base']}..{branch}") or "").split("\x1e") if x.strip()]
    log = [(x[0].strip(), x[1].strip() if len(x) > 1 else "") for x in log]
    if not log:
        return False, f"there is nothing in it that {b['base']} doesn't have"
    see, why = _json(run, "repo", "view", b["repo"], "--json", "visibility,viewerPermission")
    if why:
        return False, why
    there, why = _json(run, "pr", "list", "--repo", b["repo"], "--head", branch, "--state", "open", "--json", "url,number")
    if why:
        return False, why
    files = [f for f in (gitview._git(top, "diff", "--name-only", f"{b['base']}...{branch}") or "").splitlines() if f]
    text = log[0][1] if len(log) == 1 else "\n".join("- " + s for s, _ in log[:50])
    return True, {**b, "title": log[0][0][:TITLE_MAX], "text": text[:TEXT_MAX], "commits": [s[:200] for s, _ in log[:50]], "more": max(0, len(log) - 50), "files": len(files),
                  "public": str((see or {}).get("visibility") or "").upper() == "PUBLIC", "can_push": (see or {}).get("viewerPermission") in ("WRITE", "MAINTAIN", "ADMIN"),
                  "open": str(there[0].get("url") or "") if isinstance(there, list) and there and isinstance(there[0], dict) else ""}


def open_pull(top, branch, head, title, text, draft=False, run=pulls._run):
    """Push the branch as it was seen and open the pull request. Returns (ok, {"url"} or why)."""
    title, text = " ".join(str(title or "").split()), str(text or "").strip()
    if not 3 <= len(title) <= TITLE_MAX or len(text) > TEXT_MAX or "\0" in text + title:
        return False, f"a title has 3 to {TITLE_MAX} characters, and the text at most {TEXT_MAX}"
    ok, p = plan(top, branch, run)
    if not ok:
        return False, p
    if p["head"] != head:
        return False, "the agent added something since you looked: read it again"
    if p["open"]:
        return False, "there is already a pull request for it: " + p["open"]
    if not p["can_push"]:
        return False, f"your GitHub account can't push to {p['repo']}"
    top = gitview.main_checkout(top)
    # the commit itself, not the branch's name: what came after you looked stays here. No force, so what is there is never overwritten
    rc, out, err = gitview._run(top, "push", "origin", f"{head}:refs/heads/{branch}", timeout=120, env={"GIT_TERMINAL_PROMPT": "0"})
    if rc != 0:
        return False, "the branch could not be pushed: " + _last(err or out, "git gave no reason")
    code, out = run("pr", "create", "--repo", p["repo"], "--head=" + branch, "--base=" + p["base"], "--title=" + title, "--body-file=-", *(["--draft"] if draft else []), timeout=60, text=text)
    m = re.search(r"https://github\.com/\S+/pull/\d+", str(out)) if code == 0 else None
    return (True, {"url": m.group(0)}) if m else (False, "the branch is on GitHub now, but the pull request was not opened: " + _last(out, "GitHub gave no reason"))


def run(op, top, a):
    """One of the two, with what came over the network."""
    if op == "pull_plan":
        return plan(top, str(a.get("branch") or ""))
    return open_pull(top, str(a.get("branch") or ""), str(a.get("head") or ""), a.get("title"), a.get("text"), a.get("draft") is True)

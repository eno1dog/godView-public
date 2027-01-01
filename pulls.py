"""Your open pull requests on GitHub and how their checks stand, through the `gh` tool this computer is signed in with.

God View never sees the sign-in itself. Reading asks GitHub when you look; the only change it can make is merging one, for the exact commit you saw.
Standard library only."""
import json
import re
import subprocess

import homecheck

REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FIELDS = """number title url isDraft updatedAt additions deletions changedFiles headRefName headRefOid mergeable reviewDecision
author{login} repository{nameWithOwner viewerDefaultMergeMethod viewerPermission}
commits(last:1){nodes{commit{statusCheckRollup{state contexts(first:60){nodes{__typename ...on CheckRun{name status conclusion} ...on StatusContext{context state}}}}}}}"""
QUERY = "query{" + "".join(f'{k}:search(query:"is:pr is:open archived:false {who}:@me sort:updated-desc",type:ISSUE,first:25){{nodes{{...on PullRequest{{{FIELDS}}}}}}} '
                           for k, who in (("mine", "author"), ("yours", "user"))) + "}"
GOOD, WAIT = {"SUCCESS", "NEUTRAL", "SKIPPED"}, {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED", ""}


def _run(*args, timeout=25, text=None):
    exe = homecheck.find("gh")
    if not exe:
        return None, ""
    try:
        p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, **({"stdin": subprocess.DEVNULL} if text is None else {"input": text}))
    except (OSError, subprocess.TimeoutExpired):
        return 1, "GitHub did not answer in time"
    return p.returncode, p.stdout if p.returncode == 0 else (p.stderr or p.stdout)


def _check(c):
    """(name, "ok" | "bad" | "wait")"""
    name = str(c.get("name") or c.get("context") or "check")[:80]
    state = str(c.get("conclusion") or ("" if c.get("status") else c.get("state")) or "").upper()
    return name, "ok" if state in GOOD else "wait" if state in WAIT else "bad"


def clean(n):
    repo = n.get("repository") or {}
    roll = (((n.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}).get("statusCheckRollup") or {}
    checks = [_check(c) for c in (roll.get("contexts") or {}).get("nodes") or [] if c]
    states = {s for _, s in checks}
    return {"repo": repo.get("nameWithOwner") or "", "number": n.get("number") or 0, "title": str(n.get("title") or "")[:200], "url": n.get("url") or "", "draft": bool(n.get("isDraft")),
            "branch": str(n.get("headRefName") or "")[:120], "head": n.get("headRefOid") or "", "author": (n.get("author") or {}).get("login") or "", "updated": n.get("updatedAt") or "",
            "added": n.get("additions") or 0, "removed": n.get("deletions") or 0, "files": n.get("changedFiles") or 0,
            "checks": "bad" if "bad" in states else "wait" if "wait" in states else "ok" if states else "none",
            "failing": [x for x, s in checks if s == "bad"][:20], "waiting": sum(s == "wait" for _, s in checks), "passed": sum(s == "ok" for _, s in checks),
            "conflict": n.get("mergeable") == "CONFLICTING", "review": {"APPROVED": "approved", "CHANGES_REQUESTED": "changes", "REVIEW_REQUIRED": "needed"}.get(n.get("reviewDecision"), ""),
            "can_merge": n.get("mergeable") == "MERGEABLE" and not n.get("isDraft") and repo.get("viewerPermission") in ("WRITE", "MAINTAIN", "ADMIN"),
            "method": str(repo.get("viewerDefaultMergeMethod") or "MERGE").lower()}


def listing(run=_run):
    """{"pulls": [...]} or {"why": ...}; None when this computer has no gh."""
    code, out = run("api", "graphql", "-f", "query=" + QUERY)
    if code is None:
        return None
    if code:
        return {"why": "not signed in to GitHub (gh auth login)" if "auth login" in out or "401" in out else (out.strip().splitlines() or ["GitHub did not answer"])[-1][:200]}
    try:
        data = json.loads(out)["data"]
        mine = {n.get("url") for n in (data.get("mine") or {}).get("nodes") or []}
        found = {n["url"]: {**clean(n), "mine": n["url"] in mine} for k in ("mine", "yours") for n in (data.get(k) or {}).get("nodes") or [] if n.get("url")}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"why": "GitHub's answer can't be read"}
    return {"pulls": sorted(found.values(), key=lambda p: p["updated"], reverse=True)[:40]}


def merge(repo, number, head, run=_run):
    """Merge one, the way that repository does it by default, if it still is at `head`. Its branch stays. Returns (ok, words)."""
    if not (isinstance(repo, str) and REPO_RE.match(repo) and isinstance(number, int) and not isinstance(number, bool) and number > 0 and isinstance(head, str) and SHA_RE.match(head)):
        return False, "bad request"
    now = next((p for p in (listing(run) or {}).get("pulls") or [] if p["repo"].lower() == repo.lower() and p["number"] == number), None)
    if not now:
        return False, "that pull request is not open any more"
    if now["head"] != head:
        return False, "something was pushed to it since you looked: check it again"
    if not now["can_merge"]:
        return False, "it has conflicts" if now["conflict"] else "GitHub says it can't be merged now"
    code, out = run("pr", "merge", str(number), "--repo", repo, "--" + (now["method"] if now["method"] in ("merge", "squash", "rebase") else "merge"), "--match-head-commit", head, timeout=40)
    return (True, "merged") if code == 0 else (False, (out.strip().splitlines() or ["GitHub refused"])[-1][:300])

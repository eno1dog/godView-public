"""Open pull requests and their checks, through gh."""
import json
import time

import beacon
import pulls
import server
from test_app_auth import hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

HEAD = "a" * 40


def node(n=7, checks=(), **kw):
    return {"number": n, "title": "Add a basket", "url": f"https://github.com/sam/shop/pull/{n}", "isDraft": False, "updatedAt": f"2026-12-0{n}", "headRefName": "basket", "headRefOid": HEAD, "mergeable": "MERGEABLE",
            "repository": {"nameWithOwner": "sam/shop", "viewerDefaultMergeMethod": "SQUASH", "viewerPermission": "ADMIN"}, "author": None,
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": list(checks)}} if checks else None}}]}, **kw}


def gh(nodes, calls=None, merge=(0, "")):
    def run(*args, timeout=0):
        if calls is not None:
            calls.append(args)
        return (0, json.dumps({"data": {"mine": {"nodes": nodes}, "yours": {"nodes": nodes + [{}]}}})) if args[0] == "api" else merge
    return run


def test_checks_are_summed_up():
    run = lambda name, status, end=None: {"name": name, "status": status, "conclusion": end}
    ok, wait, bad, old = run("build", "COMPLETED", "SUCCESS"), run("lint", "IN_PROGRESS"), run("test", "COMPLETED", "FAILURE"), {"context": "ci/old", "state": "ERROR"}
    see = lambda *c: pulls.clean(node(checks=c))
    assert see()["checks"] == "none" and see(ok)["checks"] == "ok" and see(ok, wait)["checks"] == "wait" and see(ok, wait, bad)["checks"] == "bad"
    p = see(ok, wait, bad, old, {"context": "ci/new", "state": "PENDING"}, run("skip", "COMPLETED", "SKIPPED"))
    assert (p["failing"], p["waiting"], p["passed"]) == (["test", "ci/old"], 2, 2)


def test_who_may_merge():
    m = lambda **kw: pulls.clean(node(**kw))["can_merge"]
    assert m() and not m(isDraft=True) and not m(mergeable="CONFLICTING") and not m(mergeable="UNKNOWN")
    assert not m(repository={"nameWithOwner": "x/y", "viewerPermission": "READ"})


def test_the_list_and_its_troubles():
    assert [p["number"] for p in pulls.listing(gh([node(3), node(5)]))["pulls"]] == [5, 3]
    assert pulls.listing(lambda *a, **k: (None, "")) is None
    assert "gh auth login" in pulls.listing(lambda *a, **k: (4, "To get started, please run:  gh auth login"))["why"]
    assert pulls.listing(lambda *a, **k: (1, "x\nno network"))["why"] == "no network" and "read" in pulls.listing(lambda *a, **k: (0, "[]"))["why"]


def test_merging_only_what_you_saw():
    calls = []
    assert pulls.merge("sam/shop", 7, HEAD, gh([node()], calls)) == (True, "merged")
    assert calls[-1] == ("pr", "merge", "7", "--repo", "sam/shop", "--squash", "--match-head-commit", HEAD)
    assert "pushed" in pulls.merge("sam/shop", 7, "b" * 40, gh([node()]))[1] and "not open" in pulls.merge("sam/shop", 8, HEAD, gh([node()]))[1]
    assert "conflicts" in pulls.merge("sam/shop", 7, HEAD, gh([node(mergeable="CONFLICTING")]))[1]
    assert pulls.merge("sam/shop", 7, HEAD, gh([node()], merge=(1, "x\nreview required"))) == (False, "review required")
    for bad in (("--repo=x/y", 7, HEAD), ("sam/shop", "7", HEAD), ("sam/shop", True, HEAD), ("sam/shop", 7, "main"), (None, 7, HEAD)):
        assert pulls.merge(*bad, gh([node()])) == (False, "bad request")


def test_a_reporter_and_the_hub(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pulls, "listing", lambda: None)
    monkeypatch.setattr(pulls, "merge", lambda repo, number, head: (number == 7, "merged" if number == 7 else "no"))
    assert beacon.execute({"op": "list_pulls", "args": {"pane": "w0:p0"}}) == (True, '{"none": true}')
    assert beacon.execute({"op": "merge_pull", "args": {"pane": "w0:p0", "number": 7}}, allow_control=False)[0] is False
    monkeypatch.setattr(server, "MACHINES", {m: {"t": time.time(), "data": {"control": True}} for m in ("studio", "old", "away")})
    one = pulls.clean(node())
    says = {"studio": ({"pulls": [one, {"url": "javascript:x"}]}, None, 200), "old": (None, "is not allowed", 502), "away": ({"why": "not signed in"}, None, 200)}
    st, r = server.all_pulls(lambda m, op, a, w: says[m])
    assert st == 200 and [(p["number"], p["machine"]) for p in r["pulls"]] == [(7, "studio")] and r["why"] == {"away": "not signed in"} and r["silent"] == ["old"]
    token = sign_in(hub)[0]
    assert post(hub, "/api/app/merge", {"repo": "sam/shop", "number": 7, "head": HEAD})[0] in (401, 403)
    assert post(hub, "/api/app/merge", {"repo": "sam/shop", "number": 7, "head": HEAD}, token)[2] == {"ok": True, "message": "merged"}
    assert post(hub, "/api/app/merge", {"repo": "sam/shop", "number": 8, "head": HEAD}, token)[0] == 409

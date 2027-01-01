"""Regression tests: compute-spending easy verbs are throttled and per-project.
The public verbs must not bypass the small model's rate limits."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))
import godsimple  # noqa: E402
from test_godsimple import AGENTS, PROJ, RouteClient  # noqa: E402


def routing_client(route=None, agents=AGENTS):
    c = RouteClient(agents, route or {"pick": PROJ, "agent": None, "via": "match", "why": "", "alternatives": []})
    c.projects = lambda: {"projects": [PROJ]}
    c.start = lambda what, **kw: (c.calls.append(("start", what, kw)) or
                                   {"start": {"branch": "assistant/x", "hours": kw.get("hours", 2)}})
    return c


def test_start_and_do_only_start_a_project_agent_once_per_cooldown():
    c = routing_client()
    t = [1000.0]
    e = godsimple.Easy(c, clock=lambda: t[0])
    assert "Starting a new opencode agent" in e.start("weatherMaps", "fix it")
    starts = [x for x in c.calls if x[0] == "start"]
    assert len(starts) == 1
    out = godsimple.run(e, "start", {"project": "weatherMaps", "task": "again"})
    assert "just acted on that project" in out and len([x for x in c.calls if x[0] == "start"]) == 1
    t[0] += 25
    assert "Starting a new opencode agent" in godsimple.run(e, "start", {"project": "weatherMaps", "task": "again"})

    c2 = routing_client()
    t2 = [1000.0]
    e2 = godsimple.Easy(c2, clock=lambda: t2[0])
    assert "new opencode agent" in godsimple.run(e2, "do", {"text": "fix the login page"})
    before = len([x for x in c2.calls if x[0] == "start"])
    out = godsimple.run(e2, "do", {"text": "keep going"})
    assert "just acted on that project" in out and c2.routes[-1][1] == ["laptop:/u/weatherMaps"]
    assert len([x for x in c2.calls if x[0] == "start"]) == before == 1
    t2[0] += 25
    assert "new opencode agent" in godsimple.run(e2, "do", {"text": "later"})


def test_brainstorm_and_decide_are_throttled():
    c = routing_client()
    calls = []
    c.brainstorm = lambda project=None: (calls.append(("brainstorm", project)) or {"started": [{"project": "weatherMaps"}]})
    c.ideas = lambda: {"ideas": [{"id": "i1", "state": "proposed", "project": "weatherMaps", "title": "Add tests", "why": "safety"}]}
    c.decide_idea = lambda iid, d: (calls.append(("decide", iid, d)) or {"idea": {"title": "Add tests", "branch": "assistant/i"}})
    t = [1000.0]
    e = godsimple.Easy(c, clock=lambda: t[0])
    assert "local model is thinking" in e.brainstorm()
    with pytest.raises(godsimple.EasyError, match="Wait"):
        e.brainstorm()
    assert len([x for x in calls if x[0] == "brainstorm"]) == 1
    t[0] += 25
    assert "local model is thinking" in e.brainstorm()

    t[0] += 25                                                   # start a fresh minute for the global limit
    e.ideas()
    assert "Approved" in e.decide("I1", "approve")
    with pytest.raises(godsimple.EasyError, match="Wait"):
        e.decide("I1", "approve")
    assert len([x for x in calls if x[0] == "decide"]) == 1
    t[0] += 25
    assert "Turned down" in e.decide("I1", "deny")


def test_improve_and_improve_all_throttle_what_they_start():
    c = routing_client()
    t = [1000.0]
    e = godsimple.Easy(c, clock=lambda: t[0])
    assert "Started a self-improvement loop" in e.improve("docs")
    with pytest.raises(godsimple.EasyError, match="Wait"):
        e.improve("docs")
    assert len([x for x in c.calls if x[0] == "start" and x[1] == "loop"]) == 1
    t[0] += 25
    assert "Started a self-improvement loop" in e.improve("docs")

    p = {"name": "weatherMaps", "machine": "laptop", "path": "/u/weatherMaps", "workspace": "w4",
         "agents": [], "can_start": True, "protected": False}
    c2 = routing_client(agents=[])
    c2.projects = lambda: {"projects": [p]}
    t2 = [1000.0]
    e2 = godsimple.Easy(c2, clock=lambda: t2[0])
    assert "Started work on 1 project" in e2.improve_all(1)
    assert len([x for x in c2.calls if x[0] == "start"]) == 1
    out = e2.improve_all(1)
    assert "Started nothing" in out and "just acted on that project" in out
    assert len([x for x in c2.calls if x[0] == "start"]) == 1


def test_improve_falling_back_to_a_project_is_also_throttled():
    c = routing_client()
    t = [1000.0]
    e = godsimple.Easy(c, clock=lambda: t[0])
    e.projects()
    assert "started a new OpenCode agent" in e.improve("weatherMaps")
    with pytest.raises(godsimple.EasyError, match="just acted on that project"):
        e.improve("weatherMaps")
    assert len([x for x in c.calls if x[0] == "start"]) == 1

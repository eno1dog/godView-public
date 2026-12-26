"""The One Box: the header input that speaks the assistant's grammar, run by the person at the hub."""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import box  # noqa: E402
import manager  # noqa: E402
import server  # noqa: E402

T = 1_000_000

AGENTS = [
    {"id": "box/w1:p1", "name": "docs", "workspace": "box / manual", "cwd": "/srv/manual", "machine": "box", "tool": "opencode",
     "status": "idle", "since_s": 60, "needs_approval": None, "readonly": False, "flags": [], "last_lines": ["all good"], "model": "m1", "tokens": 10, "subagents_active": 0},
    {"id": "box/w1:p2", "name": "weathermaps", "workspace": "box / weatherMaps", "cwd": "/srv/weatherMaps", "machine": "box", "tool": "opencode",
     "status": "blocked", "since_s": 500, "needs_approval": {"summary": ["run rm -rf /tmp/x"], "sig": "SIG1"}, "readonly": False, "flags": [], "last_lines": [], "model": None, "tokens": 0, "subagents_active": 0},
    {"id": "box/w2:p1", "name": "helper", "workspace": "box / manual", "cwd": "/srv/manual", "machine": "box", "tool": "claude",
     "status": "working", "since_s": 30, "needs_approval": None, "readonly": True, "flags": ["working_long"], "last_lines": ["..."], "model": "m2", "tokens": 5, "subagents_active": 1},
]
PROJECTS = [
    {"name": "weatherMaps", "machine": "box", "path": "/srv/weatherMaps", "workspace": "", "agents": [{"id": "box/w1:p2", "status": "blocked"}], "can_start": True, "protected": False, "last_commit": T - 600},
    {"name": "manual", "machine": "box", "path": "/srv/manual", "workspace": "", "agents": [{"id": "box/w1:p1", "status": "idle"}], "can_start": True, "protected": False, "last_commit": T - 60},
    {"name": "dashboard", "machine": "box", "path": "/srv/dash", "workspace": "", "agents": [], "can_start": False, "protected": True, "last_commit": None},
    {"name": "watcher", "machine": "box", "path": "/srv/watcher", "workspace": "", "agents": [], "can_start": False, "protected": False, "last_commit": None},
]
IDEAS = [
    {"id": "i1", "project": "weatherMaps", "title": "Faster cache", "why": "it is slow", "size": "small", "state": "proposed"},
    {"id": "i2", "project": "manual", "title": "Add a TOC", "why": "hard to navigate", "size": "small", "state": "proposed"},
    {"id": "i3", "project": "manual", "title": "Old one", "why": "", "size": "medium", "state": "built"},
]
STARTS = [
    {"id": "s1", "kind": "session", "path": "/srv/manual", "machine": "box", "state": "started", "t": T - 300, "rounds": 0, "error": "", "last": ""},
    {"id": "l1", "kind": "loop", "path": "", "pane": "box/w1:p1", "machine": "box", "state": "running", "t": T - 4000, "rounds": 2, "phase": "build", "error": "", "last": "tests pass"},
]


class Api:
    """The hub's functions, faked: whatever the box asks for, this can answer."""
    def __init__(self):
        self.routed, self.started, self.looped, self.decided = [], [], [], []
        self.created = []
        self.agents_list = AGENTS
        self.route_result = {"pick": 0, "projects": PROJECTS, "agent": None, "why": "name match", "alternatives": []}

    def agents(self):
        return self.agents_list

    def route(self, text, recent):
        self.routed.append((text, recent))
        return self.route_result

    def projects(self):
        return PROJECTS

    def start_session(self, body):
        self.started.append(body)
        return {"branch": "assistant/abc", "hours": 0}

    def create_project(self, body):
        self.created.append(body)
        return {"id": "n1", "state": "starting", "branch": "assistant/new1", "machine": body.get("machine") or "",
                "path": os.path.join(str(body.get("parent") or "~/Projects"), str(body.get("name") or ""))}

    def start_loop(self, body):
        self.looped.append(body)
        return {"branch": "self-improve/x1", "hours": 2}

    def ideas(self):
        return IDEAS

    def decide(self, iid, decision):
        self.decided.append((iid, decision))
        return {"id": iid, "title": "Faster cache" if iid == "i1" else "Add a TOC", "branch": "assistant/i1"}

    def starts(self):
        return STARTS

    def recent(self):
        return ["box:/srv/manual"]


# ---------------------------------------------------------------- parsing

def test_plain_words_become_a_work_request_and_verbs_map_to_assistants():
    assert box.parse("fix the login bug in weatherMaps") == ("do", "fix the login bug in weatherMaps")
    assert box.parse("stop docs") == ("stop", "docs")
    assert box.parse("MSG docs hi") == ("message", "docs hi")
    assert box.parse("  jump   3 ") == ("jump", "3")
    assert box.parse("Kill docs!") == ("close", "docs!")                    # resolve tolerates the bang
    assert box.parse("improve all 3") == ("improve_all", "3")
    assert box.parse("improve everything") == ("improve_all", "")
    assert box.parse("help") == ("help", "")
    assert box.parse("/stop docs") == ("stop", "docs")                    # palette habits: a leading slash is forgiven
    assert box.parse("/msg docs hi") == ("message", "docs hi")


def test_empty_text_is_a_helpful_error():
    with pytest.raises(box.BoxError) as e:
        box.parse("   ")
    assert "type something" in str(e.value)


def test_split_first_understands_quotes():
    assert box.split_first('weatherMaps "fix the login"') == ("weatherMaps", "fix the login")
    assert box.split_first("a b c") == ("a", "b c")
    assert box.split_first("") == ("", "")


# ---------------------------------------------------------------- who and what the words mean

def test_resolve_by_number_name_part_and_disambiguation():
    assert box.resolve("1", AGENTS)["id"] == "box/w1:p2"                  # numbers follow overview's order: blocked, working, then the rest
    assert box.resolve("3", AGENTS)["id"] == "box/w1:p1"
    assert box.resolve("docs", AGENTS)["id"] == "box/w1:p1"
    assert box.resolve("docs!", AGENTS)["id"] == "box/w1:p1"              # a trailing period or bang cannot break the match
    assert box.resolve("WEATHER", AGENTS)["id"] == "box/w1:p2"
    assert box.resolve("box/w1:p2", AGENTS)["id"] == "box/w1:p2"
    with pytest.raises(box.BoxError) as e:                                # 'manual' matches two agents on that project
        box.resolve("manual", AGENTS)
    assert "matches several" in str(e.value) and "Use the number" in str(e.value)
    with pytest.raises(box.BoxError) as e:
        box.resolve("nothing", AGENTS)
    assert "No agent matches" in str(e.value)


def test_resolve_project_by_number_and_name():
    assert box.resolve_project("P2", PROJECTS)["name"] == "manual"
    assert box.resolve_project("weather", PROJECTS)["name"] == "weatherMaps"
    with pytest.raises(box.BoxError):
        box.resolve_project("nope", PROJECTS)


MACDASH_AGENT = {"id": "box/w3:p1", "name": "mac-dashboard", "workspace": "box / mac-dashboard", "cwd": "/srv/mac-dashboard",
                 "machine": "mac-studio", "tool": "opencode", "status": "idle", "since_s": 60, "needs_approval": None,
                 "readonly": False, "flags": [], "last_lines": [], "model": None, "tokens": 0, "subagents_active": 0}
MACDASH_PROJECT = {"name": "mac-dashboard", "machine": "mac-studio", "path": "/srv/mac-dashboard", "workspace": "",
                   "agents": [], "can_start": True, "protected": False, "last_commit": None}


def test_resolve_matches_names_in_any_spelling():
    rows = AGENTS + [MACDASH_AGENT]
    assert box.resolve("mac dashboard", rows)["id"] == "box/w3:p1"             # spaces and dashes are the same word
    assert box.resolve("the mac dashboard", rows)["id"] == "box/w3:p1"        # fillers are not part of a name
    assert box.resolve("the mac-dashboard agent!", rows)["id"] == "box/w3:p1" # neither is the word agent, nor a bang
    assert box.resolve_project("the mac dashboard", PROJECTS + [MACDASH_PROJECT])["path"] == "/srv/mac-dashboard"


def test_split_target_takes_the_longest_name_and_keeps_the_rest():
    api = Api()
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]
    assert box.split_target("the mac dashboard make it faster", api) == ("mac dashboard", "make it faster", "project", MACDASH_PROJECT)
    assert box.split_target('docs "make the tests pass"', api) == ("docs", "make the tests pass", "agent", AGENTS[0])
    assert box.split_target("docs hello", api) == ("docs", "hello", "agent", AGENTS[0])   # the name is not the whole sentence
    assert box.split_target("zzz nothing matches here", api) == ("zzz", "nothing matches here", None, None)


def test_improve_the_mac_dashboard_names_the_project_not_its_idea_copies():
    ideas = [dict(MACDASH_AGENT, id=f"box/w3:p{i}", name=f"mac-dashboard-idea-{i}") for i in (2, 3)]
    api = Api()
    api.agents_list = AGENTS + ideas
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]
    out = box.handle("improve the mac dashboard", False, api)
    assert out["kind"] == "confirm" and "mac-dashboard on mac-studio" in out["say"]     # not 'the', not the idea copies
    out = box.handle("improve the mac dashboard", True, api)
    assert api.started[-1]["path"] == "/srv/mac-dashboard" and not api.looped

    api2 = Api()                                                                        # an agent named exactly that: loop it instead
    api2.agents_list = AGENTS + [MACDASH_AGENT]
    api2.projects = lambda: PROJECTS + [MACDASH_PROJECT]
    box.handle("improve the mac dashboard", True, api2)
    assert api2.looped and not api2.started


def test_start_and_stop_take_multiword_names_in_any_spelling():
    api = Api()
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]
    box.handle('start the mac dashboard "fix the graphs"', True, api)
    assert api.started[0]["path"] == "/srv/mac-dashboard" and api.started[0]["task"] == "fix the graphs"
    api.agents_list = AGENTS + [MACDASH_AGENT]
    assert box.handle("stop the mac dashboard agent", False, api)["args"]["pane"] == "box/w3:p1"
    assert box.handle("message the docs bot run the tests", False, api)["args"] == {"pane": "box/w1:p1", "text": "run the tests"}


def test_unmatched_targets_error_with_the_whole_phrase_not_its_first_word():
    with pytest.raises(box.BoxError) as e:
        box.handle("read the purple elephant", False, Api())
    assert "No agent matches 'purple elephant'" in str(e.value)


def test_a_qualifier_sentence_names_the_thing_and_drops_the_pointing_words():
    ideas = [dict(MACDASH_AGENT, id=f"box/w3:p{i}", name=f"mac-dashboard-idea-{i}") for i in (2, 3)]
    api = Api()
    api.agents_list = AGENTS + ideas
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]
    out = box.handle("improve on the mac dashboard on port 8080 on the mac studio", False, api)
    assert out["kind"] == "confirm" and "mac-dashboard on mac-studio" in out["say"]
    box.handle("improve on the mac dashboard on port 8080 on the mac studio", True, api)
    assert api.started[-1]["path"] == "/srv/mac-dashboard" and api.started[-1]["task"] == ""   # pointing words are not a task
    box.handle("improve the mac dashboard fix the squished graphs", True, api)
    assert api.started[-1]["task"] == "fix the squished graphs"                               # a real task is kept


def test_matching_never_lands_inside_a_word():
    horizon = [dict(AGENTS[0], id="horizon-llm/w1:p1", name="helper", machine="horizon-llm",
                    cwd="/home/agent/work", workspace="horizon-llm / stuff")]
    with pytest.raises(box.BoxError) as e:
        box.resolve("on", horizon)
    assert "No agent matches" in str(e.value)                     # 'on' is not hiding inside 'horizon'


def test_the_model_relay_serves_models_and_never_builds():
    relay = {"name": "10_Gazette", "machine": "horizon-llm", "path": "/home/agent/10_Gazette", "workspace": "",
             "agents": [], "can_start": False, "relay": True, "protected": False, "last_commit": T - 60}
    api = Api()
    api.projects = lambda: PROJECTS + [relay]
    assert "model relay" in box.handle("projects", False, api)["say"]
    for phrase in ("improve 10_gazette", "start the gazette project", "improve on 10_gazette make it faster"):
        with pytest.raises(box.BoxError) as e:
            box.handle(phrase, False, api)
        assert "model relay" in str(e.value), phrase               # every door to starting work there is shut
    stray = dict(AGENTS[0], id="horizon-llm/w9:p1", name="stray", machine="horizon-llm", cwd="/home/agent/10_Gazette", readonly=True)
    api.agents_list = AGENTS + [stray]
    with pytest.raises(box.BoxError) as e:
        box.handle("improve the stray agent", False, api)
    assert "model relay" in str(e.value)                           # a view-only session there: still no work


def test_a_p_number_names_its_project_not_every_agent_in_a_p2_pane():
    api = Api()
    api.agents_list = AGENTS + [dict(AGENTS[0], id="box/w2:p2", name="second pane", pane="w2:p2")]
    api.projects = lambda: PROJECTS + [dict(PROJECTS[0], machine="horizon-llm", path="/home/agent/relay-only", can_start=False, relay=True)]
    who, goal, kind, row = box.split_target("P2 make it faster", api)
    assert (who, kind, row["name"]) == ("p2", "project", "manual")   # P2 is the second project, not a pane id
    with pytest.raises(box.BoxError) as e:                          # and P5, the relay project, refuses work
        box.handle("improve P5 fix the login", False, api)
    assert "model relay" in str(e.value)


def test_new_makes_a_project_where_you_say_and_starts_its_agent():
    api = Api()
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]          # mac-studio is a computer the box can name
    out = box.handle("new weather-app on the mac studio", False, api)
    assert out["kind"] == "confirm" and "create project weather-app on mac-studio" in out["say"]
    box.handle("new weather-app on the mac studio", True, api)
    assert api.created[-1] == {"machine": "mac-studio", "name": "weather-app", "task": ""}
    box.handle("new radar on the mac studio show local radar", True, api)
    assert api.created[-1] == {"machine": "mac-studio", "name": "radar", "task": "show local radar"}
    box.handle('new "weather app" on the mac studio desktop', True, api)
    assert api.created[-1] == {"machine": "mac-studio", "name": "weather app", "parent": "~/Desktop", "task": ""}
    box.handle("new thing", True, api)                            # no computer said: the newest one gets it
    assert api.created[-1]["machine"] == "box" and api.created[-1]["name"] == "thing"
    box.handle("create a project radar in ~/code on the mac studio", True, api)
    assert api.created[-1] == {"machine": "mac-studio", "name": "radar", "parent": "~/code", "task": ""}


def test_a_request_for_a_new_project_is_not_a_task_for_an_old_one():
    api = Api()
    api.projects = lambda: PROJECTS + [MACDASH_PROJECT]          # mac-studio is a computer it can name
    with pytest.raises(box.BoxError) as e:
        box.handle("make a new project on the mac studio", False, api)
    assert "sounds like a new project" in str(e.value) and "new weather-app" in str(e.value)
    assert not api.routed                                     # it never even asked the router for a project
    out = box.handle("make a new project called radar on the mac studio", False, api)
    assert out["kind"] == "confirm" and "create project radar on mac-studio" in out["say"]
    with pytest.raises(box.BoxError) as e:                     # a computer it cannot name is said, not guessed past
        box.handle("new radar on the basement server", False, api)
    assert "basement server" in str(e.value)


def test_new_refuses_the_model_relay():
    api = Api()
    api.projects = lambda: PROJECTS + [dict(MACDASH_PROJECT, machine="horizon-llm", relay=True, can_start=False)]
    with pytest.raises(box.BoxError) as e:
        box.handle("new thing on the horizon llm", False, api)
    assert "model relay" in str(e.value)


# ---------------------------------------------------------------- reading: overview, read, approvals, ideas, projects, progress

def test_overview_numbers_agents_and_flags_attention():
    out = box.handle("overview", False, Api())
    assert out["kind"] == "say"
    assert "3 agents" in out["say"] and "NEEDS APPROVAL" in out["say"] and "view only" in out["say"]
    assert "1. [BLOCKED] weathermaps" in out["say"] and "3. [IDLE] docs" in out["say"]   # blocked sorts first, like overview


def test_read_shows_the_screen_and_the_waiting_prompt():
    out = box.handle("read weathermaps", False, Api())
    assert "WAITING FOR APPROVAL" in out["say"] and "rm -rf" in out["say"] and "answer A1" in out["say"]


def test_approvals_lists_tickets_with_a_clear_next_step():
    out = box.handle("approvals", False, Api())
    assert "A1: weathermaps" in out["say"] and "answer A1 yes" in out["say"]


def test_ideas_and_progress_stay_one_screen():
    out = box.handle("ideas", False, Api())
    assert "I1. [weatherMaps] Faster cache" in out["say"] and "decide I1" in out["say"]
    out = box.handle("progress", False, Api())
    assert "session manual on box: started" in out["say"] and "round 2 (build)" in out["say"]


def test_projects_number_the_folders_and_warn_about_locks():
    out = box.handle("projects", False, Api())
    assert "P1. weatherMaps on box: 1 blocked" in out["say"] and "protected live folder" in out["say"] and "cannot start work there" in out["say"]


def test_help_is_the_grammar():
    out = box.handle("help", False, Api())
    assert "message WHO TEXT" in out["say"] and "second Enter" in out["say"]


# ---------------------------------------------------------------- acting: the same roads the buttons take

def test_message_jumps_and_stop_become_page_actions():
    api = Api()
    out = box.handle('message docs "run the tests"', False, api)
    assert out == {"kind": "act", "verb": "message", "op": "send_prompt", "args": {"pane": "box/w1:p1", "text": "run the tests"}, "say": "sent to docs"}
    assert box.handle("jump 1", False, api)["op"] == "focus_terminal"
    assert box.handle("stop docs", False, api)["args"] == {"pane": "box/w1:p1", "keys": ["esc"]}
    with pytest.raises(box.BoxError) as e:                                # cannot type into a blocked agent
        box.handle('message weathermaps "hi"', False, api)
    assert "permission prompt" in str(e.value)
    with pytest.raises(box.BoxError):                                     # view only
        box.handle("stop helper", False, api)


def test_close_waits_for_a_second_enter():
    api = Api()
    out = box.handle("close docs", False, api)
    assert out["kind"] == "confirm" and "press Enter again" in out["say"] and "conversation stays in history" in out["say"]
    assert api.started == [] and api.looped == []                         # nothing happened yet
    out = box.handle("close docs", True, api)
    assert out["op"] == "close_pane" and out["args"] == {"pane": "box/w1:p1"}


def test_answer_no_is_immediate_but_yes_needs_the_second_enter():
    api = Api()
    out = box.handle("answer A1 no", False, api)
    assert out["op"] == "permission" and out["args"]["choice"] == "reject" and out["args"]["sig"] == "SIG1"
    out = box.handle("answer A1 yes", False, api)
    assert out["kind"] == "confirm" and "run rm -rf" in out["say"]         # the confirm names what it is approving
    out = box.handle("answer A1 yes", True, api)
    assert out["args"]["choice"] == "once"
    with pytest.raises(box.BoxError):
        box.handle("answer A9 yes", False, api)                           # only one request is waiting


def test_decide_deny_is_immediate_but_approve_needs_the_second_enter():
    api = Api()
    out = box.handle("decide I1 deny", False, api)
    assert out["kind"] == "say" and api.decided == [("i1", "deny")]
    out = box.handle("decide I2 approve", False, api)
    assert out["kind"] == "confirm" and "own branch" in out["say"] and api.decided == [("i1", "deny")]
    box.handle("decide I2 approve", True, api)
    assert api.decided == [("i1", "deny"), ("i2", "approve")]


# ---------------------------------------------------------------- delegating: do, start, improve

def test_do_routes_and_continues_the_agent_there_after_confirm():
    api = Api()
    api.route_result = {"pick": 0, "projects": PROJECTS, "agent": "box/w1:p2", "why": "name match", "alternatives": []}
    out = box.handle("fix the login in weatherMaps", False, api)
    assert out["kind"] == "confirm" and "agent already in weatherMaps" in out["say"] and api.routed == [("fix the login in weatherMaps", ["box:/srv/manual"])]
    out = box.handle("fix the login in weatherMaps", True, api)
    assert out["op"] == "send_prompt" and out["args"]["pane"] == "box/w1:p2" and out["project"] == "box:/srv/weatherMaps"


def test_do_starts_a_new_agent_when_none_is_there():
    api = Api()
    out = box.handle("add a table of contents to the manual", True, api)
    assert out["kind"] == "say" and "Routed to weatherMaps" in out["say"] and "never pushed" in out["say"]
    assert api.started[0]["path"] == "/srv/weatherMaps" and api.started[0]["task"] == "add a table of contents to the manual"


def test_do_says_so_when_no_project_matches():
    api = Api()
    api.route_result = {"pick": None, "projects": PROJECTS, "agent": None, "why": "", "alternatives": []}
    with pytest.raises(box.BoxError) as e:
        box.handle("make the queen a sandwich", False, api)
    assert "which project" in str(e.value)


def test_start_resolves_the_project_and_confirms():
    api = Api()
    out = box.handle('start manual "clean up the intro"', False, api)
    assert out["kind"] == "confirm" and "manual on box" in out["say"]
    out = box.handle('start manual "clean up the intro"', True, api)
    assert api.started[0]["path"] == "/srv/manual" and api.started[0]["task"] == "clean up the intro"
    with pytest.raises(box.BoxError) as e:                                # protected folders refuse
        box.handle("start dashboard", True, api)
    assert "protected" in str(e.value)


def test_improve_loops_an_idle_agent_or_starts_one_in_a_project():
    api = Api()
    out = box.handle('improve docs "make the tests pass"', False, api)
    assert out["kind"] == "confirm" and "self-improvement loop" in out["say"]
    out = box.handle('improve docs "make the tests pass"', True, api)
    assert api.looped == [{"pane": "box/w1:p1", "goal": "make the tests pass", "hours": 2}]
    out = box.handle("improve manual", True, api)                          # a project with no idle opencode agent: start one
    assert api.started[-1]["path"] == "/srv/manual"
    with pytest.raises(box.BoxError) as e:                                # loops only start on idle agents
        box.handle("improve weathermaps", True, api)
    assert "idle" in str(e.value)


def test_improve_falls_back_to_the_project_of_a_session_running_outside_herdr():
    disc = {"id": "oc:xyz", "name": "Losing track of the plot", "workspace": "", "cwd": "/srv/weatherMaps", "machine": "box",
            "tool": "opencode", "status": "idle", "since_s": 60, "needs_approval": None, "readonly": True, "flags": [], "last_lines": []}
    api = Api()
    api.agents_list = [disc]
    out = box.handle("improve losing", False, api)
    assert out["kind"] == "confirm" and "view only" in out["say"] and "weatherMaps" in out["say"]   # names the project it will start in
    out = box.handle("improve losing", True, api)
    assert api.started[0]["path"] == "/srv/weatherMaps" and "outside herdr" in out["say"]


def test_acting_on_a_view_only_session_names_the_reason_and_the_way_out():
    disc = {"id": "oc:xyz", "name": "Losing track of the plot", "workspace": "", "cwd": "/srv/nowhere", "machine": "box",
            "tool": "opencode", "status": "idle", "since_s": 60, "needs_approval": None, "readonly": True, "flags": [], "last_lines": []}
    api = Api()
    api.agents_list = [disc]
    with pytest.raises(box.BoxError) as e:                                # no project matches its folder: the refusal says why and what to do
        box.handle("improve losing", False, api)
    assert "outside herdr" in str(e.value) and "Work on its project" in str(e.value)
    with pytest.raises(box.BoxError) as e:
        box.handle("stop losing", False, api)
    assert "outside herdr" in str(e.value)


def test_improve_all_spends_compute_only_after_confirm_and_skips_busy_and_protected():
    api = Api()
    out = box.handle("improve all", False, api)
    assert out["kind"] == "confirm" and "own branches" in out["say"] and api.looped == api.started == []
    out = box.handle("improve all", True, api)
    assert "Started work on 1 project" in out["say"] and api.looped == [{"pane": "box/w1:p1", "goal": "", "hours": 2}]
    assert "loop on docs" in out["say"]                                    # manual's idle agent takes the loop
    assert "already busy" in out["say"]                                    # weatherMaps is blocked, dashboard is protected


# ---------------------------------------------------------------- box.json: history and the router's memory

def test_log_history_and_recent_projects(tmp_path):
    p = tmp_path / "box.json"
    box.log(p, {"t": 1, "text": "stop docs", "ok": True, "say": "sent Esc"})
    box.log(p, {"t": 2, "text": "do fix weatherMaps", "ok": True, "say": "started", "project": "box:/srv/weatherMaps"})
    assert [r["text"] for r in box.history(p)] == ["stop docs", "do fix weatherMaps"]
    assert box.recent_projects(p) == ["box:/srv/weatherMaps"]              # newest first, for better routing next time
    assert box.recent_projects(tmp_path / "nope.json") == []
    box.log(p, {"t": 3, "text": "x"}, cap=2)
    assert len(box.history(p, 10)) == 2                                   # capped


def test_history_survives_a_broken_file(tmp_path):
    p = tmp_path / "box.json"
    p.write_text("{not json")
    assert box.history(p) == [] and box.recent_projects(p) == []
    box.log(p, {"t": 1, "text": "ok", "ok": True})                        # a broken file is replaced, not fatal
    assert box.history(p)[0]["text"] == "ok"


# ---------------------------------------------------------------- the endpoint: same guards as every button

def _post(base, path, body, token=True):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Herdr-Web"] = server.TOKEN
    req = urllib.request.Request(base + path, method="POST", headers=headers, data=json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return r.status, json.loads(r.read() or b"{}")


@pytest.fixture()
def boxhub(tmp_path, monkeypatch):
    """A live hub with one idle agent named docs, its box.json in a temp folder."""
    from http.server import ThreadingHTTPServer
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AGENT_KEY", "a" * 40)
    monkeypatch.setattr(server, "BEACON_KEY", "b" * 40)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "BOX_FILE", tmp_path / "box.json")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "GIT_REMOTE", {})
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [
        {"id": "w1:p1", "name": "docs", "workspace": "manual", "cwd": "/p/manual", "machine": "", "tool": "opencode",
         "status": "idle", "since_s": 60, "needs_approval": None, "readonly": False, "flags": [], "last_lines": []}], "counts": {"idle": 1}})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_box_endpoint_needs_the_page_token(boxhub):
    assert _post(boxhub, "/api/box", {"text": "help"}, token=False) [0] == 403   # like every button on the page


def test_box_endpoint_answers_reads_and_remember_them(boxhub):
    s, d = _post(boxhub, "/api/box", {"text": "help"})
    assert s == 200 and d["ok"] and "message WHO TEXT" in d["say"]
    s, d = _post(boxhub, "/api/box", {"text": "overview"})
    assert s == 200 and "1 agents" in d["say"] and "docs" in d["say"]
    s, d = _get(boxhub, "/api/box")
    assert s == 200 and [r["text"] for r in d["history"]] == ["help", "overview"] and "message WHO TEXT" in d["help"]
    s, d = _post(boxhub, "/api/box", {"text": "stop nobody"})
    assert s == 400 and "No agent matches" in d["error"]                        # a bad command is a 400 with the fix


def test_box_endpoint_confirms_before_it_closes(boxhub):
    s, d = _post(boxhub, "/api/box", {"text": "close docs"})
    assert s == 200 and d.get("confirm") is True and "press Enter again" in d["say"]
    s, d2 = _post(boxhub, "/api/box", {"text": "overview"})                     # something else typed: no confirm carried over
    assert d2.get("confirm") is not True
    s, d = _post(boxhub, "/api/box", {"text": "close docs", "confirm": True})
    assert s == 200 and d["ok"]                                                # the second Enter went through the same close_pane path the page's button uses
    s, d = _get(boxhub, "/api/box")
    assert [r["text"] for r in d["history"]].count("close docs") == 2          # both tries are in the history

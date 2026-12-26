import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import loops  # noqa: E402

OPTS = {"goal": "make the test suite faster and the code simpler", "hours": 2, "max_rounds": 3}


def mk(**kw):
    return loops.new_loop("w4:p1", "", dict(OPTS, **kw), now=1000.0)


def obs(status, tail=(), kind="opencode"):
    return {"status": status, "tail": list(tail), "kind": kind}


def run_phase(lp, t, tail=(), working_for=30):
    """Send the next phase, let the agent work, then go idle. Returns (prompt, time after)."""
    acts = loops.step(lp, obs("idle"), t)
    assert acts and acts[0]["type"] == "send", lp
    assert loops.step(lp, obs("working"), t + 5) == [] and lp["state"] == "running"
    assert loops.step(lp, obs("working"), t + working_for) == []
    assert loops.step(lp, obs("idle", tail), t + working_for + 5) == []
    return acts[0]["text"], t + working_for + 10


CHECK_TAIL = ["All 41 tests pass.", "ITERATION RESULT: improved", "NEXT: continue"]


def test_a_round_goes_brainstorm_build_review_check_then_starts_the_next_round():
    lp = mk()
    t, seen = 1000.0, []
    for _ in range(4):
        text, t = run_phase(lp, t, CHECK_TAIL)
        seen.append(text)
    assert [h["phase"] for h in lp["history"]] == ["brainstorm", "build", "review", "check"]
    assert "BRAINSTORM" in seen[0] and "BUILD" in seen[1] and "REVIEW" in seen[2] and "CHECK" in seen[3]
    assert "self-improve/" + lp["id"] in seen[0] and lp["goal"] in seen[0] and "ROUND 1" in seen[1]
    assert "task tool" in seen[0] and "task tool" in seen[2]                                    # the agent is told to spawn subagents
    assert lp["iter"] == 2 and lp["phase"] == "brainstorm" and lp["last_result"] == "improved" and lp["state"] == "ready"
    nxt, _ = run_phase(lp, t)
    assert "ROUND 2" in nxt and f"self-improve/{lp['id']}" not in nxt                                       # the rules are only sent once


def test_every_prompt_is_one_line_and_within_limits():
    lp = mk()
    for it in (1, 2, 7):
        lp["iter"] = it
        for ph in loops.PHASES:
            text = loops.prompt_for(ph, lp)
            assert "\n" not in text and "\r" not in text and 100 < len(text) < 3500, (it, ph)
    assert "NEXT: stop" in loops.prompt_for("check", lp) and "LAST two lines" in loops.prompt_for("check", lp)
    assert "git branch" not in loops.prompt_for("brainstorm", dict(lp, iter=1, branch=False))


def test_nothing_is_sent_while_the_agent_is_busy_blocked_or_unknown_and_nothing_twice():
    lp = mk()
    for st in ("working", "blocked", "unknown"):
        assert loops.step(lp, obs(st), 1010) == [] and lp["state"] == "ready"
    first = loops.step(lp, obs("idle"), 1020)
    assert len(first) == 1 and lp["state"] == "waiting_start"
    assert loops.step(lp, obs("idle"), 1030) == []                                               # already sent: waits for the agent to start


def test_a_prompt_that_does_not_take_pauses_the_loop_instead_of_repeating_it():
    lp = mk()
    assert loops.step(lp, obs("idle"), 1000)
    assert loops.step(lp, obs("idle"), 1000 + loops.START_WAIT_S - 1) == [] and not lp["paused"]
    assert loops.step(lp, obs("idle"), 1000 + loops.START_WAIT_S + 5) == []
    assert lp["paused"] and "did not start" in lp["pause_reason"]
    assert loops.step(lp, obs("idle"), 5000) == []                                               # paused: stays quiet
    loops.control(lp, "resume", 5000)
    assert loops.step(lp, obs("idle"), 5001)                                                     # resumed by a person: sends again


def test_a_blocked_agent_makes_the_loop_wait_and_it_carries_on_afterwards():
    lp = mk()
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)
    assert loops.step(lp, obs("blocked"), 1100) == [] and lp["state"] == "running"
    assert loops.step(lp, obs("working"), 1200) == []
    assert loops.step(lp, obs("idle", ["fine"]), 1300) == [] and lp["phase"] == "build" and lp["state"] == "ready"


def test_the_agent_saying_it_is_blocked_pauses_with_the_reason():
    lp = mk()
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)
    loops.step(lp, obs("idle", ["I am in plan mode", "LOOP BLOCKED: plan mode, I cannot edit files"]), 1100)
    assert lp["paused"] and "plan mode" in lp["pause_reason"] and lp["phase"] == "brainstorm"   # the phase is not counted as done


def test_time_running_out_lets_the_current_phase_finish_then_stops():
    lp = mk(hours=0.25)
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)
    late = 1000 + 0.25 * 3600 + 60
    assert loops.step(lp, obs("working"), late) == [] and lp["state"] == "running"                 # not interrupted mid-phase
    assert loops.step(lp, obs("idle", ["done"]), late + 10) == [] and lp["state"] == "ready"
    assert loops.step(lp, obs("idle"), late + 20) == [] and lp["state"] == "stopped" and lp["stop_reason"] == "time limit reached"
    assert loops.step(lp, obs("idle"), late + 30) == []                                            # stays stopped


def test_marking_it_stopped_sends_nothing_more_but_does_not_cut_the_agent_off():
    lp = mk()
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)
    assert "after the current phase" in loops.control(lp, "stop", 1020)
    assert loops.step(lp, obs("working"), 1030) == [] and lp["state"] == "running"
    loops.step(lp, obs("idle", ["x"]), 1100)
    assert loops.step(lp, obs("idle"), 1110) == [] and lp["state"] == "stopped" and lp["stop_reason"] == "stopped by you"
    assert "already stopped" in loops.control(lp, "stop", 1200)


def test_the_round_limit_and_the_agents_own_stop_are_honoured():
    lp = mk(max_rounds=1)
    t = 1000.0
    for _ in range(4):
        _, t = run_phase(lp, t, CHECK_TAIL)
    assert loops.step(lp, obs("idle"), t) == [] and lp["stop_reason"] == "round limit reached"
    lp = mk(max_rounds=9)
    t = 1000.0
    for _ in range(4):
        _, t = run_phase(lp, t, ["ITERATION RESULT: neutral", "NEXT: stop"])
    assert lp["state"] == "stopped" and "nothing more" in lp["stop_reason"]
    lp = mk(max_rounds=9, self_stop=False)
    t = 1000.0
    for _ in range(4):
        _, t = run_phase(lp, t, ["ITERATION RESULT: neutral", "NEXT: stop"])
    assert lp["state"] == "ready" and lp["iter"] == 2                                                # the agent may not end it unless you allowed it


def test_the_loop_stops_if_the_pane_goes_away_or_is_no_longer_opencode():
    lp = mk()
    assert loops.step(lp, obs(None), 1000) == [] and lp["state"] == "stopped" and "gone" in lp["stop_reason"]
    lp = mk()
    assert loops.step(lp, obs("idle", kind="claude"), 1000) == [] and lp["state"] == "stopped" and "OpenCode" in lp["stop_reason"]


def test_one_phase_running_over_an_hour_pauses_for_a_human_look():
    lp = mk(hours=24)
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)
    assert loops.step(lp, obs("working"), 1010 + loops.PHASE_MAX_S + 5) == [] and lp["paused"] and "over an hour" in lp["pause_reason"]


def test_a_failed_send_pauses_and_never_retries_by_itself():
    lp = mk()
    assert loops.step(lp, obs("idle"), 1000)
    loops.on_send_failed(lp, "machine is not reporting")
    assert lp["paused"] and lp["state"] == "ready" and "not reporting" in lp["pause_reason"] and loops.step(lp, obs("idle"), 1010) == []


def test_controls_and_the_view():
    lp = mk()
    assert loops.control(lp, "pause", 1000) and lp["paused"]
    assert loops.control(lp, "resume", 1000) == "resumed" and not lp["paused"]
    before = lp["deadline"]
    assert "2 hours" in loops.control(lp, "extend", 1000, 2) and lp["deadline"] == before + 7200
    assert "added 12 hours" == loops.control(lp, "extend", 1000, 99)                                 # bounded
    with pytest.raises(loops.LoopError):
        loops.control(lp, "explode", 1000)
    v = loops.view(lp, 1000)
    assert v["active"] and v["time_left"] > 7000 and "deadline" not in v and v["goal"] == lp["goal"]


def test_start_options_are_validated():
    for bad in ({"goal": ""}, {"goal": "short"}, {"goal": "x" * 2000}, dict(OPTS, hours=0), dict(OPTS, hours=99), dict(OPTS, hours="abc"), dict(OPTS, max_rounds=0), dict(OPTS, max_rounds=500)):
        with pytest.raises(loops.LoopError):
            loops.validate_start(bad)
    ok = loops.validate_start({"goal": "  improve    the   docs  here ", "hours": "1.5", "max_rounds": "4"})
    assert ok["goal"] == "improve the docs here" and ok["hours"] == 1.5 and ok["max_rounds"] == 4 and ok["self_stop"] and ok["branch"]


def test_markers_are_read_from_the_end_and_ignore_noise():
    assert loops.parse_markers(["NEXT: continue", "later text", "NEXT: stop", "ITERATION RESULT: Reverted"]) == ("stop", "reverted", None)
    assert loops.parse_markers(["nothing here"]) == (None, None, None)
    assert loops.parse_markers(["LOOP BLOCKED: tests need a database I cannot reach"])[2].startswith("tests need")
    assert loops.parse_markers(None) == (None, None, None)


# ---- the review and dream kinds ----
def run_round(lp, t0, tails):
    """Drive a loop through one full round, returning the prompts it typed."""
    sent, t = [], t0
    for tail in tails:
        acts = loops.step(lp, obs("idle"), t)
        assert acts and acts[0]["type"] == "send", (lp["phase"], acts)
        sent.append(acts[0]["text"])
        loops.step(lp, obs("working"), t + 5)
        loops.step(lp, obs("idle", tail), t + 60)
        t += 100
    return sent


def test_review_loop_runs_audit_tests_run_and_records_the_result():
    lp = mk(kind="review")
    assert lp["kind"] == "review" and lp["phase"] == "audit"
    sent = run_round(lp, 1000, [[], [], ["ITERATION RESULT: improved", "NEXT: continue"]])
    assert ["PHASE 1 of 3" in sent[0], "PHASE 2 of 3" in sent[1], "PHASE 3 of 3" in sent[2]] == [True] * 3 and "SELF-REVIEW LOOP" in sent[0] and "do NOT change application code" in sent[0]
    assert "AUDIT" in sent[0] and "TESTS" in sent[1] and "RUN" in sent[2] and "LAST two lines" in sent[2]
    assert lp["iter"] == 2 and lp["phase"] == "audit" and lp["last_result"] == "improved" and lp["history"][-1]["result"] == "improved"
    assert "SELF-REVIEW LOOP" not in loops.prompt_for("audit", lp)               # the rules are sent once, on round 1


def test_review_loop_stops_itself_when_the_agent_says_so():
    lp = mk(kind="review")
    run_round(lp, 1000, [[], [], ["ITERATION RESULT: neutral", "NEXT: stop"]])
    assert lp["state"] == "stopped" and "nothing more" in lp["stop_reason"]


def test_dream_loop_changes_nothing_and_rounds_are_dream_then_sift():
    lp = mk(kind="dream")
    assert lp["phase"] == "dream"
    sent = run_round(lp, 1000, [[], ["NEXT: continue"]])
    assert "DREAMING LOOP" in sent[0] and "Do NOT edit, create or delete any project file except .self-improve/dreams.md" in sent[0] and "SIFT" in sent[1]
    assert lp["iter"] == 2 and lp["phase"] == "dream" and "result" not in lp["history"][-1]        # no test result to record
    run_round(lp, 5000, [[], ["NEXT: stop"]])
    assert lp["state"] == "stopped"


def test_loop_kind_is_validated_and_old_loops_without_one_still_work():
    assert loops.validate_start(dict(OPTS))["kind"] == "improve"
    with pytest.raises(loops.LoopError):
        loops.validate_start(dict(OPTS, kind="rampage"))
    old = mk(); old.pop("kind")
    assert loops.view(old, 1000)["kind"] == "improve" and loops.view(mk(kind="dream"), 1000)["phases"] == ["dream", "sift"]
    assert loops.prompt_for("brainstorm", old)


def test_stop_now_ends_the_loop_at_once_while_stop_waits_for_the_phase():
    lp = mk()
    loops.step(lp, obs("idle"), 1000)
    loops.step(lp, obs("working"), 1010)                                           # a phase is in flight
    assert loops.control(lp, "stop", 1020) == "stopping after the current phase" and lp["state"] == "running"
    lp2 = mk()
    loops.step(lp2, obs("idle"), 1000)
    loops.step(lp2, obs("working"), 1010)
    assert loops.control(lp2, "stop_now", 1020) == "stopped immediately"
    assert lp2["state"] == "stopped" and lp2["stop_reason"] == "stopped immediately by you" and lp2["ended"] == 1020
    assert loops.step(lp2, obs("idle"), 1030) == []                                # nothing more is ever typed
    assert loops.control(lp2, "stop_now", 1040) == "that loop has already stopped"


def test_server_stop_now_interrupts_the_agent_and_says_so_when_it_cannot(monkeypatch):
    import server
    monkeypatch.setattr(server, "loops_save", lambda: None)
    monkeypatch.setattr(server, "audit_system", lambda *a, **k: None)
    lp = mk()
    server.LOOPS[lp["id"]] = lp
    msg = server.loop_control(lp["id"], "stop_now", interrupt=lambda l: (True, ""))
    assert lp["state"] == "stopped" and msg == "stopped immediately, and the agent was interrupted"
    lp2 = mk()
    server.LOOPS[lp2["id"]] = lp2
    msg = server.loop_control(lp2["id"], "stop_now", interrupt=lambda l: (False, "that computer is offline"))
    assert lp2["state"] == "stopped" and "could not be interrupted (that computer is offline)" in msg
    server.LOOPS.pop(lp["id"]); server.LOOPS.pop(lp2["id"])

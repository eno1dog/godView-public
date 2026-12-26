"""Loops for OpenCode agents, in three kinds. Improve: brainstorm, build, review, check. Review: audit, write tests, run them. Dream: dream up ideas, then sift them.
Each repeats round after round until you stop it or the time runs out.

Standard library only, and pure: nothing here touches herdr, files or the network. The hub's loop engine observes an agent, calls `step`, and does
what `step` asks (type a prompt into the pane). That keeps every rule below testable on its own.

How a round works. The loop types one prompt per phase into the agent's own chat, waits for the agent to start working and then go idle, and
moves on. The agent is told to spawn subagents with OpenCode's task tool inside each phase (several brainstormers in parallel, independent
reviewers in fresh context). The loop never approves a permission request and never presses keys: if the agent is blocked, the loop waits.

Stops: you mark it stopped, the hours run out (the phase in flight is allowed to finish), the round limit is reached, or, if allowed, the agent
reports there is nothing left worth improving. A loop that cannot make progress pauses itself and says why; it never spins.
"""
import re
import secrets
import time

PHASES = ("brainstorm", "build", "review", "check")             # the improve kind (kept under this name)
PHASE_SETS = {"improve": PHASES, "review": ("audit", "tests", "run"), "dream": ("dream", "sift")}
KINDS = tuple(PHASE_SETS)
KIND_NAMES = {"improve": "self-improvement", "review": "self-review", "dream": "dreaming"}


def phases_of(loop):
    return PHASE_SETS.get(loop.get("kind") or "improve", PHASES)


HOURS_MIN, HOURS_MAX = 0.25, 24.0
ROUNDS_MIN, ROUNDS_MAX = 1, 100
START_WAIT_S = 150            # after a prompt is typed, how long to wait for the agent to start working before pausing
PHASE_MAX_S = 3600            # one phase running longer than this pauses the loop for a human look
GOAL_MIN, GOAL_MAX = 8, 1500

NEXT_RE = re.compile(r"NEXT:\s*(continue|stop)\b", re.I)
RESULT_RE = re.compile(r"ITERATION RESULT:\s*(improved|neutral|reverted)\b", re.I)
BLOCKED_RE = re.compile(r"LOOP BLOCKED:\s*(.{3,160})", re.I)


class LoopError(ValueError):
    """A request we refuse, worded for the person who made it."""


def _rules(lid, goal, branch):
    where = f"work only on the git branch self-improve/{lid} (create it from the current branch if it is missing)" if branch else "work in this project"
    return (f"SELF-IMPROVEMENT LOOP {lid}. Goal: {goal} "
            f"Rules: {where}; commit small, clear commits; never push, never delete files outside this project, never install anything globally, never run destructive commands. "
            "Keep running notes (ideas, decisions, a ranked backlog) in .self-improve/notes.md and do not commit that file. "
            "I will send you one phase at a time: BRAINSTORM, BUILD, REVIEW, CHECK, then a new round. Use the task tool to spawn subagents wherever a phase says so. "
            "If you cannot edit files (for example you are in plan mode) or are otherwise stuck, reply with one line 'LOOP BLOCKED: <reason>' and stop.")


def _review_rules(lid, goal, branch):
    where = f"work only on the git branch self-review/{lid} (create it from the current branch if it is missing)" if branch else "work in this project"
    return (f"SELF-REVIEW LOOP {lid}. Focus: {goal} "
            f"Rules: {where}; you may add or fix tests, fixtures and test tooling, and commit small, clear commits; do NOT change application code, because this loop finds problems and does not fix them: "
            "when you find a real bug, write a failing test for it, mark that test as an expected failure or skip it with a clear reason, and list the bug with file and line. "
            "Never push, never delete files outside this project, never install anything globally, never run destructive commands. "
            "Keep running notes (coverage gaps, bugs found, a ranked list of what to test next) in .self-improve/review.md and do not commit that file. "
            "I will send you one phase at a time: AUDIT, TESTS, RUN, then a new round. Use the task tool to spawn subagents wherever a phase says so. "
            "If you cannot edit files (for example you are in plan mode) or are otherwise stuck, reply with one line 'LOOP BLOCKED: <reason>' and stop.")


def _dream_rules(lid, goal):
    return (f"DREAMING LOOP {lid}. Topic: {goal} "
            "Rules: this is only for ideas. Do NOT edit, create or delete any project file except .self-improve/dreams.md (do not commit it), do not run the project, do not install anything and do not run any command that changes anything: reading files is fine. "
            "Keep every idea in .self-improve/dreams.md with a short title, what it is, why it would matter, a rough size (small, medium or large) and the files it would touch. "
            "I will send you one phase at a time: DREAM, SIFT, then a new round. Use the task tool to spawn subagents wherever a phase says so. "
            "If you are stuck, reply with one line 'LOOP BLOCKED: <reason>' and stop.")


def _review_prompt(phase, loop):
    n, lid, goal = loop["iter"], loop["id"], loop["goal"]
    head = f"ROUND {n} PHASE "
    if phase == "audit":
        intro = (_review_rules(lid, goal, loop.get("branch", True)) + " ") if n == 1 else ""
        return (intro + head + "1 of 3, AUDIT: use the task tool to spawn 3 subagents in parallel, each reading the project from a different angle (correctness and edge cases; "
                "error handling and security; what has no test or only a weak one). Each returns the 3 to 5 riskiest untested behaviours, with the files and what a good test would check. "
                "Merge them into a ranked list in .self-improve/review.md, skip anything already covered or done in an earlier round, and pick the top items for this round. Reply with the chosen items and why.")
    if phase == "tests":
        return (head + "2 of 3, TESTS: write the tests for the items you chose, in the project's own test style and folder. Make each test small and specific, and make sure it fails when the behaviour is broken. "
                "Do not change application code. For a real bug, keep a failing test marked as an expected failure or skipped with the reason, and note it with file and line. Commit each logical change. Reply with the tests you added.")
    return (head + "3 of 3, RUN: run the whole test suite, plus linters and the build if the project has them. Investigate every failure: if the test is wrong, fix the test; if the code is wrong, leave the code, "
            "keep the test as an expected failure and record the bug. Then reply with a short report: tests added, passing and failing counts, bugs found (file and line), and what to test next. "
            "Finish with exactly these two lines as the LAST two lines of your reply: "
            "'ITERATION RESULT: improved' if you added useful passing tests or found a real bug, 'ITERATION RESULT: neutral' if nothing changed, or 'ITERATION RESULT: reverted' if you had to undo a change; "
            "and 'NEXT: continue' if there is more worth testing, or 'NEXT: stop' if there is not.")


def _dream_prompt(phase, loop):
    n, lid, goal = loop["iter"], loop["id"], loop["goal"]
    head = f"ROUND {n} PHASE "
    if phase == "dream":
        intro = (_dream_rules(lid, goal) + " ") if n == 1 else ""
        return (intro + head + "1 of 2, DREAM: use the task tool to spawn 4 subagents in parallel, each dreaming from a different angle (new features people would love; "
                "ways to make it simpler or faster; surprising combinations with other tools or data; what it would look like if it were ten times better). Each returns 5 bold ideas, none of them repeating "
                "earlier rounds. Add every idea to .self-improve/dreams.md. Reply with the five most interesting new ones, one line each.")
    return (head + "2 of 2, SIFT: use the task tool to spawn 2 subagents with fresh context, one that challenges the new ideas (what would go wrong, what already exists) and one that sizes them. "
            "Update .self-improve/dreams.md: mark each idea keep, maybe or drop with a one-line reason, and keep a short ranked top ten at the top of the file. "
            "Reply with the current top three and why. Finish with exactly this as the LAST line of your reply: 'NEXT: continue' if more dreaming would still add new ideas, or 'NEXT: stop' if it would not.")


def prompt_for(phase, loop):
    """The one-line prompt typed into the agent for a phase. One line, because a pane takes a typed line."""
    kind = loop.get("kind") or "improve"
    if kind == "review":
        return _review_prompt(phase, loop)
    if kind == "dream":
        return _dream_prompt(phase, loop)
    n, lid, goal = loop["iter"], loop["id"], loop["goal"]
    head = f"ROUND {n} PHASE "
    if phase == "brainstorm":
        intro = (_rules(lid, goal, loop.get("branch", True)) + " ") if n == 1 else ""
        return (intro + head + "1 of 4, BRAINSTORM: use the task tool to spawn 3 subagents in parallel, each looking at the project from a different angle (bugs and correctness; "
                "usability and clarity; simplicity, speed and test coverage). Each returns 3 to 5 concrete, small, testable improvements ranked by value over effort, "
                "with the files involved. Merge them into a ranked backlog in .self-improve/notes.md, skip anything already done, and pick the best one to three items "
                "for this round. Reply with the chosen items and why.")
    if phase == "build":
        return (head + "2 of 4, BUILD: implement the items you chose for this round. Keep each change small, follow the project's existing style, and commit each "
                "logical change with a clear message. Do not start anything outside the chosen items. Reply with what you changed.")
    if phase == "review":
        return (head + "3 of 4, REVIEW: use the task tool to spawn 2 independent reviewer subagents with fresh context. One reviews this round's diff for bugs, regressions, "
                "edge cases and security; the other for simplicity, readability and missing tests. Apply every valid fix, and for each finding you reject, say why in one line. "
                "Reply with the findings and what you did about them.")
    return (head + "4 of 4, CHECK: find out how this project is tested or built and run it (tests, linters, a build, a quick run). If something fails, fix it or revert the "
            "risky change on your branch only. Then reply with a short report: what changed this round, the evidence it works, and what risks remain. "
            "Finish with exactly these two lines as the LAST two lines of your reply: "
            "'ITERATION RESULT: improved' or 'ITERATION RESULT: neutral' or 'ITERATION RESULT: reverted'; "
            "and 'NEXT: continue' if there is more worth improving, or 'NEXT: stop' if there is not.")


def validate_start(a):
    """Clean and check the options for a new loop. Raises LoopError for anything out of range."""
    goal = " ".join(str(a.get("goal") or "").split())
    if not GOAL_MIN <= len(goal) <= GOAL_MAX:
        raise LoopError(f"say what to improve, in {GOAL_MIN} to {GOAL_MAX} characters")
    try:
        hours = float(a.get("hours", 2))
        rounds = int(a.get("max_rounds", 12))
    except (TypeError, ValueError):
        raise LoopError("hours and rounds must be numbers") from None
    if not HOURS_MIN <= hours <= HOURS_MAX:
        raise LoopError(f"hours must be between {HOURS_MIN} and {HOURS_MAX:g}")
    if not ROUNDS_MIN <= rounds <= ROUNDS_MAX:
        raise LoopError(f"rounds must be between {ROUNDS_MIN} and {ROUNDS_MAX}")
    kind = str(a.get("kind") or "improve").lower()
    if kind not in KINDS:
        raise LoopError("kind must be improve, review or dream")
    return {"kind": kind, "goal": goal, "hours": round(hours, 2), "max_rounds": rounds, "self_stop": bool(a.get("self_stop", True)), "branch": bool(a.get("branch", True))}


def new_loop(pane, machine, opts, now=None):
    now = now if now is not None else time.time()
    o = validate_start(opts)
    return {"id": secrets.token_hex(3), "kind": o["kind"], "pane": pane, "machine": machine or "", "goal": o["goal"], "hours": o["hours"], "max_rounds": o["max_rounds"],
            "self_stop": o["self_stop"], "branch": o["branch"], "started": now, "deadline": now + o["hours"] * 3600,
            "state": "ready", "phase": PHASE_SETS[o["kind"]][0], "iter": 1, "sent_at": None, "saw_working": False, "phase_started": None,
            "paused": False, "pause_reason": "", "stop_requested": False, "stop_reason": "", "history": [], "last_result": "", "ended": None}


def parse_markers(lines):
    """(next, result, blocked) from an agent's recent output. The last occurrence of each marker wins."""
    text = "\n".join(str(x) for x in (lines or []))
    nx = NEXT_RE.findall(text)
    rs = RESULT_RE.findall(text)
    bl = BLOCKED_RE.findall(text)
    return (nx[-1].lower() if nx else None, rs[-1].lower() if rs else None, bl[-1].strip() if bl else None)


def _stop(loop, reason, now):
    loop["state"], loop["stop_reason"], loop["ended"] = "stopped", reason, now
    return []


def _pause(loop, reason):
    loop["paused"], loop["pause_reason"] = True, reason
    return []


def time_left(loop, now):
    return max(0, int(loop["deadline"] - now))


def step(loop, obs, now):
    """Advance one loop by one observation. `obs` is {"status": working|idle|done|blocked|unknown|None, "tail": [recent output lines], "kind": "opencode"}.
    Changes `loop` in place and returns the actions to carry out: [{"type": "send", "text": ...}]. Never asks for anything but typing a prompt."""
    if loop["state"] == "stopped":
        return []
    st = obs.get("status")
    if st is None:
        return _stop(loop, "the agent's pane is gone", now)
    if obs.get("kind") not in (None, "opencode"):
        return _stop(loop, "the pane is no longer running OpenCode", now)
    winding_down = loop["stop_requested"] or now >= loop["deadline"] or loop["iter"] > loop["max_rounds"]
    busy = st in ("working", "blocked")

    if loop["state"] == "waiting_start":
        if st == "working":
            loop["state"], loop["saw_working"], loop["phase_started"] = "running", True, now
        elif now - (loop["sent_at"] or now) > START_WAIT_S and st != "blocked":
            loop["state"] = "ready"                                              # the prompt did not take: do not send it again blindly
            return _pause(loop, "the agent did not start working after the last prompt; check the pane, then resume")
        return []
    if loop["state"] == "running":
        if st == "working":
            if loop["phase_started"] and now - loop["phase_started"] > PHASE_MAX_S and not loop["paused"]:
                _pause(loop, "one phase has been running for over an hour; resume to keep waiting")
            return []
        if st in ("idle", "done"):
            return _finish_phase(loop, obs, now)
        return []                                                                # blocked: wait for a human, then carry on
    # state == "ready": about to send the next phase
    if loop["paused"] or busy or st == "unknown":
        return []
    if winding_down:
        reason = ("stopped by you" if loop["stop_requested"] else "time limit reached" if now >= loop["deadline"] else "round limit reached")
        return _stop(loop, reason, now)
    text = prompt_for(loop["phase"], loop)
    loop["state"], loop["sent_at"], loop["saw_working"] = "waiting_start", now, False
    return [{"type": "send", "text": text}]


def _finish_phase(loop, obs, now):
    nxt, result, blocked = parse_markers(obs.get("tail"))
    phase = loop["phase"]
    if blocked:
        loop["state"] = "ready"
        return _pause(loop, "the agent says it is blocked: " + blocked)
    entry = {"t": round(now), "iter": loop["iter"], "phase": phase}
    phases = phases_of(loop)
    if phase == phases[-1] and phases != PHASE_SETS["dream"]:
        entry["result"] = result or "unknown"
        loop["last_result"] = entry["result"]
    loop["history"].append(entry)
    loop["history"] = loop["history"][-60:]
    loop["state"] = "ready"
    idx = phases.index(phase)
    if idx + 1 < len(phases):
        loop["phase"] = phases[idx + 1]
        return []
    loop["phase"], loop["iter"] = phases[0], loop["iter"] + 1                    # a round is done
    if nxt == "stop" and loop["self_stop"]:
        return _stop(loop, "the agent reports nothing more worth improving", now)
    return []


def on_send_failed(loop, why):
    """The prompt could not be typed. Go back to ready and pause, so nothing is sent twice."""
    loop["state"], loop["sent_at"] = "ready", None
    return _pause(loop, "could not type into the agent: " + str(why)[:120])


def control(loop, action, now, extra_hours=0):
    """User controls: stop (no new phases; the phase in flight finishes), pause, resume, extend. Returns a message for the person."""
    if loop["state"] == "stopped":
        return "that loop has already stopped"
    if action == "stop_now":                                    # the red button: the loop ends this instant; the hub also interrupts the agent's step
        _stop(loop, "stopped immediately by you", now)
        return "stopped immediately"
    if action == "stop":
        loop["stop_requested"] = True
        return "stopping after the current phase" if loop["state"] != "ready" else "stopping"
    if action == "pause":
        loop["paused"], loop["pause_reason"] = True, "paused by you"
        return "paused: no new phases will be sent"
    if action == "resume":
        loop["paused"], loop["pause_reason"] = False, ""
        return "resumed"
    if action == "extend":
        h = max(0.25, min(float(extra_hours or 1), 12))
        loop["deadline"] = max(loop["deadline"], now) + h * 3600
        return f"added {h:g} hour{'s' if h != 1 else ''}"
    raise LoopError("action must be stop, stop_now, pause, resume or extend")


def view(loop, now=None):
    """What the page needs to show a loop."""
    now = now if now is not None else time.time()
    return {"kind": loop.get("kind") or "improve"} | {k: loop[k] for k in ("id", "pane", "machine", "goal", "state", "phase", "iter", "max_rounds", "paused", "pause_reason", "stop_requested",
                                 "stop_reason", "last_result", "self_stop", "branch", "hours", "started", "ended")} | {"phases": list(phases_of(loop)),
        "time_left": time_left(loop, now), "history": loop["history"][-12:], "active": loop["state"] != "stopped"}

"""Says what an agent's last turn shows for its work: did tests run after its last edit, and did they pass? Standard library only.

It looks at the steps in the chat, never at what they printed, and it doesn't take the agent's word. Where a step can't show it (the result is
hidden by a pipe or a command after it, or wasn't written down), it says so instead of guessing.
"""
import re

EDITS = {"edit", "write", "multiedit", "notebookedit", "apply_patch", "patch", "write_file", "edit_file", "create"}
SHELLS = {"bash", "shell", "exec_command", "local_shell", "exec", "shell_command", "run_command"}
_START = r"(?:^|&&|;|\|\||\(|\bthen\b)\s*(?:[A-Z_][A-Z0-9_]*=\S*\s+)*(?:(?:uv|poetry|pipenv|pdm) run\s+|npx\s+|bunx\s+|timeout \S+\s+|time\s+)*"
TESTS = re.compile(_START + r"(?:\S*/)?(?:pytest\b|python[\d.]* -m (?:pytest|unittest)\b|tox\b|nox\b|(?:npm|pnpm|yarn|bun) (?:run )?(?:test|t)\b|node --test\b|(?:vitest|jest|mocha|playwright test)\b"
                   r"|go test\b|cargo (?:test|nextest)\b|swift test\b|xcodebuild\b[^|;&]*\btest\b|(?:make|just) (?:test|check)\b|(?:\./)?gradlew? [^|;&]*\btest\b|mvn [^|;&]*\b(?:test|verify)\b"
                   r"|rspec\b|(?:bundle exec )?rake test\b|phpunit\b|dotnet test\b|mix test\b|ctest\b|node \S*test\S*\.[cm]?js\b|(?:(?:ba|z)?sh )?\S*(?:run_?-?)?tests?\.sh\b)")
COMMIT = re.compile(_START + r"git (?:-C (?:\"[^\"]*\"|'[^']*'|\S+) )?commit\b")


def _hidden(command, end):
    """Whether something after the tests decides how the step ended."""
    rest = re.sub(r"\d?>&\d|&>", "", command[end:])
    return bool(re.search(r"\||;|(?<!&)&(?!&)", rest))


def look(messages):
    """{"kind": "passed" | "failed" | "unclear" | "none", "text", "committed"} for a finished turn that edited files; else None."""
    turn = []
    for m in reversed(messages or []):
        if m.get("role") == "note":                       # a background task ended or another session wrote: still the same work
            continue
        if m.get("role") != "assistant":
            break
        turn = [x for x in m.get("items") or [] if isinstance(x, dict)] + turn
    edited, tests, committed, cut = False, None, False, False
    for x in turn:
        name, what = str(x.get("name") or "").lower().rpartition(".")[2], str(x.get("summary") or "")
        if x.get("t") == "patch" or x.get("t") == "tool" and name in EDITS:
            if not x.get("bad"):
                edited, tests, committed, cut = True, None, False, False
        elif x.get("t") == "tool" and name in SHELLS:
            hit = TESTS.search(what)
            if hit:
                bad = x.get("bad")
                tests = "unclear" if bad is None or not x.get("whole") or _hidden(what, hit.end()) or "||" in what[:hit.start() + 2] else "failed" if bad else "passed"
            if COMMIT.search(what) and x.get("bad") is False:
                committed = True
            cut = cut or not x.get("whole")
    if not edited:
        return None
    kind = tests or ("unclear" if cut else "none")
    text = {"passed": "tests passed after its last edit", "failed": "tests FAILED after its last edit", "none": "no tests seen after its last edit",
            "unclear": "ran tests after its last edit, result not clear" if tests else "can't tell whether it ran tests"}[kind]
    return {"kind": kind, "text": text, "committed": committed}

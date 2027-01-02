"""Is a working agent getting anywhere? Looks at its latest steps, never at what they printed: the same one over and over, one failure after
another, or nothing at all for a long time. It is a hint for the person, so it says what it saw, and does nothing by itself. Standard library only."""
import re

AFTER_S = 8 * 60                    # working at least this long
QUIET_S = 25 * 60                   # nothing new in its record for this long
SAME, LOOKED = 5, 16                # this many of the last so many steps are the same one
FAILS = 6                           # this many failures in a row
WAITS = re.compile(r"(?i)\b(sleep|watch|wait|tail|status|poll|gh run|gh pr checks|until|ps|date|curl|ls)\b")      # looking again and again is how these are used


def _said(step):
    s = " ".join(str(step.get("summary") or "").split())
    return s[:70] + ("…" if len(s) > 70 else "")


def look(messages, now, updated=None, since=None):
    """Why it may be stuck, {"kind", "why"}, or None. `updated`: when its record last grew; `since`: when it began to work (both in seconds)."""
    if since is not None and now - since < AFTER_S:
        return None
    turn = []
    for m in reversed(messages or []):
        if m.get("role") == "note":                       # a background task ended or another session wrote: still the same work
            continue
        if m.get("role") != "assistant":
            break
        turn = [x for x in m.get("items") or [] if isinstance(x, dict)] + turn
    steps = [x for x in turn if x.get("t") == "tool"]
    fails = 0
    for x in reversed(steps):
        if not x.get("bad"):
            break
        fails += 1
    if fails >= FAILS:
        return {"kind": "fails", "why": f"its last {fails} steps failed"}
    last = steps[-LOOKED:]
    if last and _said(last[-1]):
        key = (last[-1].get("name"), last[-1].get("summary"))
        same = [x for x in last if (x.get("name"), x.get("summary")) == key]
        if len(same) >= SAME and not (WAITS.search(key[1] or "") and not any(x.get("bad") for x in same)):
            return {"kind": "same", "why": f"did the same thing {len(same)} times: {_said(last[-1])}"}
    if updated and now - updated >= QUIET_S:
        return {"kind": "quiet", "why": f"nothing new for {int((now - updated) // 60)} minutes" + (f", since: {_said(steps[-1])}" if steps and _said(steps[-1]) else "")}
    return None

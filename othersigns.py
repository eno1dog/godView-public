"""What herdr misses on the screens of the other coding tools: pages that wait for the person to sign in, to trust a folder or (Devin) to allow a command, which it calls idle
(Cline: working), and Kimi at work. Only words seen with the real programs (2026-12-31 and 2027-01-01, herdr 0.9.3) count, at the bottom of the screen and at the
beginning of a line; anything else leaves herdr's word. Nothing here answers such a page. Standard library only."""
import re

# tool: [(the question, the last of its lines to look for)], both without the frame and the mark of a chosen row
ASKS = {
    "grok": [("Approve in your browser to finish signing in.", "Waiting for approval…"), ("Do you trust the contents of this directory?", "Yes, proceed")],
    "kimi": [("Trust this project?", "Trust and continue")],
    "gemini": [("Do you trust the files in this folder?", "1. Trust folder")],
    "cline": [("Do you trust the files in this folder?", "Yes, I trust this folder")],
    "droid": [("Please login with your Factory account to continue.", "Login")],
    "amp": [("Would you like to log in to Amp?", "Would you like to log in to Amp?")],
    "cursor": [("Press any key to log in...", "Press any key to log in..."), ("Do you trust the contents of this directory?", "[a] Trust this workspace")],
    "qodercli": [("Sign in to get started, or exit the application.", "1. Sign in to continue"), ("Do you trust the files in this folder?", "1. Trust folder")],
    "kiro": [("You are not logged in. Login now?", "Yes"), ("Trust this workspace?", "Trust, continue")],
    "devin": [("How would you like to log in?", "1 Log in with browser"), ("Do you trust the authors of this directory?", "1 Yes, trust"),
              ("Allow ", "↑↓ select · ←→ 1-4 scope")]                                   # its question before a command: herdr says done,
}
FRAME = re.compile(r"^[\s│┃◆❯▶●○✱>]+|[\s│┃]+$")
MOON = re.compile(r"^\s*[🌑🌒🌓🌔🌕🌖🌗🌘](?:\s+·.*|\s*)$")       # Kimi 2.12.0 writes a tip after it
DEEP, NEAR, AGAIN_S = 18, 8, 3


def look(tool, screen):
    """"blocked" on a page that waits for the person, "working" for a Kimi at work, else None."""
    raw = [x for x in (screen or "").splitlines() if x.strip()][-DEEP:]
    lines = [x for x in (FRAME.sub("", x) for x in raw) if x]
    for ask, last in ASKS.get(tool, ()):
        at = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(ask)), None)
        if at is not None and any(x.startswith(last) for x in lines[at:][-NEAR:]) and (ask != last or at == len(lines) - 1):
            return "blocked"
    return "working" if tool == "kimi" and any(MOON.match(x) for x in raw[-8:]) else None


SEEN = {}                                            # pane -> [what was looked at, what was found, finished and not looked at yet]


def mark(snap, read, now):
    """Correct the state of these tools' terminals in herdr's snapshot."""
    panes = [p for p in snap.get("panes") or [] if p.get("agent") in ASKS and p.get("pane_id")]
    for gone in set(SEEN) - {p["pane_id"] for p in panes}:
        del SEEN[gone]
    new = {}
    for p in panes:
        pid, said = p["pane_id"], p.get("agent_status")
        st = SEEN.setdefault(pid, [None, None, False])
        if said == "blocked":                          # herdr saw a question: its word is enough
            st[:] = [None, "blocked", False]
            continue
        key = (p["agent"], p.get("revision"), said, int(now // AGAIN_S))
        if st[0] != key:
            was, found = st[1], look(p["agent"], read(pid))
            st[:2] = key, found
            if p["agent"] == "kimi":
                st[2] = not found and (st[2] or was == "working")
        st[2] = st[2] and not p.get("focused")           # ready until it is looked at there, like herdr does it
        if st[1] or st[2] and said == "idle":
            new[pid] = st[1] or "done"
    for p in [*panes, *(snap.get("agents") or [])] if new else ():
        if p.get("pane_id") in new:
            p["agent_status"] = new[p["pane_id"]]

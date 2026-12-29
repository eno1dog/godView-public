"""Manager lease, capability policy and the digest an agent manager reads. Standard library only.

An agent can take over managing the herdr view by claiming a time-limited lease. What it may do is
capped by policy: read, prompt and interrupt by default; answering permission prompts only if a
human switches that on. Everything else (closing panes, workspaces, worktrees, starting agents)
is never available to an agent.
"""
import re
import threading
import time

DEFAULT_CAPS = ("read", "prompt", "interrupt")
TTL_DEFAULT, TTL_MIN, TTL_MAX = 300, 30, 3600
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")

# op -> capability the lease must carry. Ops not listed here are refused for agents.
OP_CAP = {
    "send_prompt": "prompt", "send_text": "prompt", "broadcast": "prompt",
    "rename_pane": "prompt", "focus_pane": "prompt",
    "focus_terminal": "prompt",             # jump: raise that terminal's window on its machine; types nothing, closes nothing
    "send_keys": "interrupt", "permission": "approve",
    "loop_control": "interrupt",              # pause or stop a self-improvement loop (never start, resume or extend: those spend compute)
    "end_agent": "close", "force_end_agent": "close",   # End and Force end: like closing, named assistants only
    "close_pane": "close",                    # end an agent (its conversation stays in history): named assistants only, see EXTRA_CAPS
    "git_commit": "commit",                   # commit everything in a repository the git panel lists (never pull or push): named assistants only
}
EXTRA_CAPS = {"approve", "close", "commit"}  # what a person may grant a NAMED assistant (assistants.json on the hub); never to a manager brain (ctl-...)
INTERRUPT_KEYS = {"esc", "ctrl+c"}
# One of these, pressed alone, needs only the prompt capability: clearing the input line or pressing Enter is what send_prompt already does.
# Needed for slash commands (OpenCode's /goal), which only run when Enter arrives separately from the text. The hub still refuses Enter
# while the agent is on a permission prompt, and agents can never pass ack/force to get past that.
PROMPT_KEYS = {"enter", "ctrl+u"}
AGENT_CHOICES = {"once", "reject"}          # "always" is a standing grant: humans only

BLOCKED_LONG_S = 300
WORKING_LONG_S = 1200
STALL_S = 300                    # says working, but its session has not changed for this long
SUBAGENT_LIVE_MS = 90_000
ERR_RE = re.compile(r"\b(error|traceback|exception|failed|fatal|denied)\b", re.I)


class Lease:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.holder = None
        self.since = 0.0
        self.expires = 0.0
        self.note = ""
        self.approve_granted = False
        self.extra = {}                       # assistant name -> extra capabilities granted to it by a person (assistants.json)

    def set_extra(self, grants):
        """{name: [caps]} from the hub's assistants.json. Only approve, close and commit; never for manager brains (ctl-...)."""
        clean = {}
        for n, caps in (grants or {}).items():
            if isinstance(n, str) and NAME_RE.match(n) and not n.startswith("ctl-") and isinstance(caps, list):
                clean[n] = sorted({c for c in caps if c in EXTRA_CAPS})
        with self._lock:
            self.extra = clean

    def _active(self, now):
        return self.holder is not None and now < self.expires

    def _caps(self):
        caps = list(DEFAULT_CAPS) + (["approve"] if self.approve_granted else [])
        return caps + [c for c in self.extra.get(self.holder or "", []) if c not in caps]

    def _status(self, now):
        act = self._active(now)
        return {
            "holder": self.holder if act else None,
            "since": self.since if act else None,
            "expires_in": max(0, int(self.expires - now)) if act else 0,
            "caps": self._caps() if act else [],
            "approve_granted": self.approve_granted,
            "note": self.note if act else "",
        }

    def status(self):
        with self._lock:
            return self._status(self._clock())

    @staticmethod
    def _ttl(ttl):
        try:
            ttl = int(ttl) if ttl is not None else TTL_DEFAULT
        except (TypeError, ValueError):
            ttl = TTL_DEFAULT
        return max(TTL_MIN, min(TTL_MAX, ttl))

    def claim(self, name, ttl=None, note=""):
        if not isinstance(name, str) or not NAME_RE.match(name):
            return False, "name must be 1-40 characters of letters, digits, _ . -"
        with self._lock:
            now = self._clock()
            if self._active(now) and self.holder != name:
                return False, f"managed by {self.holder} for another {int(self.expires - now)}s"
            if not self._active(now) or self.holder != name:
                self.since = now
            self.holder = name
            self.expires = now + self._ttl(ttl)
            self.note = str(note or "")[:120]
            return True, self._status(now)

    def heartbeat(self, name, ttl=None):
        with self._lock:
            now = self._clock()
            if not (self._active(now) and self.holder == name):
                return False, "you do not hold the lease"
            self.expires = now + self._ttl(ttl)
            return True, self._status(now)

    def release(self, name):
        with self._lock:
            if self.holder == name:
                self.holder, self.expires = None, 0.0
                return True, "released"
            return False, "you do not hold the lease"

    def revoke(self):
        with self._lock:
            self.holder, self.expires = None, 0.0

    def set_approve(self, on):
        with self._lock:
            self.approve_granted = bool(on)

    def authorize(self, name, op, args):
        """(ok, reason) for an agent action. Checks lease holder, capability and per-op limits."""
        with self._lock:
            now = self._clock()
            if not (self._active(now) and self.holder == name):
                return False, "claim the lease first (POST /api/agent/claim)"
            caps = self._caps()
        cap = OP_CAP.get(op)
        if cap is None:
            return False, f"op '{op}' is not available to agent managers"
        args = args if isinstance(args, dict) else {}
        targets = [args.get("pane")] + list(args.get("panes") or [])
        if any(isinstance(t, str) and t.startswith("oc:") for t in targets):
            return False, "OpenCode sessions found outside herdr are view-only: there is no pane to act on"
        if op == "broadcast" and any(isinstance(t, str) and "/" in t for t in targets):
            return False, "broadcast works on this computer's agents only; message remote agents one at a time"
        if args.get("ack") or args.get("force"):                 # these unlock a terminal on a permission prompt: a person at the page only
            return False, "ack and force are for a person at the God View page, not for agent managers"
        keys = args.get("keys")
        if op == "send_keys" and isinstance(keys, list) and len(keys) == 1 and keys[0] in PROMPT_KEYS:
            cap = "prompt"
        elif op in ("send_keys", "broadcast") and keys is not None:
            cap = "interrupt"
            if not isinstance(keys, list) or not keys or not set(keys) <= INTERRUPT_KEYS:
                return False, "agents may only send esc or ctrl+c, or a single enter or ctrl+u"
        if op == "send_keys" and keys is None:
            return False, "keys required"
        if op == "loop_control" and (args.get("action") not in ("pause", "stop") or not isinstance(args.get("id"), str)):
            return False, "agents may only pause or stop a loop (action: pause or stop, id: the loop id)"
        if op == "git_commit" and not (isinstance(args.get("path"), str) and args["path"] and isinstance(args.get("message"), str) and args["message"].strip()):
            return False, "git_commit needs path (a repository the git panel lists), machine and a message"
        if op == "permission" and args.get("choice") not in AGENT_CHOICES:
            return False, "agents may answer once or reject, never always"
        if cap not in caps:
            return False, f"lease lacks the '{cap}' capability" + (" (a human must enable approvals)" if cap == "approve" else
                                                                    " (only an assistant the user named in the hub's assistants.json may do this)" if cap in ("close", "commit") else "")
        return True, "ok"


AUTO_NAME = re.compile(r"(\s+(claude|codex|opencode|shell))+$", re.I)


def given_name(label, cwd, machine=None, workspace="", named=None, pane=None):
    """The name a person gave a session (its workspace's label), or "" when the label only repeats its folder, with or without
    the tool. This is what every list shows first; the agent's own title says what it is doing. `workspace`: its id, which herdr uses when there is no label.
    `named`: {workspace id or pane id: label} set through the hub, which count whatever they say. A name given to one pane
    (`pane`) wins, so two sessions in one workspace can have two names."""
    if pane and (named or {}).get(pane):
        return str(named[pane])
    label, folder = str(label or "").strip(), str(cwd or "").rstrip("/").rsplit("/", 1)[-1]
    if machine and label.startswith(machine + " / "):
        label = label[len(machine) + 3:].strip()
    if label and (named or {}).get(workspace) == label:
        return label
    plain = AUTO_NAME.sub("", label).strip().lower()
    return "" if plain in ("", "~", "discovered", folder.lower(), str(workspace or "").rsplit("/", 1)[-1].lower()) else label


def build_digest(*, panes, ws_labels, sessions, pane_sessions, last, prompts, since, now, now_ms, last_seq, loops=None, handoffs=None, named=None):
    """Compact, decision-ready view of every agent. Pure: all inputs are passed in."""
    children = {}
    for s in sessions.values():
        if s.get("parent"):
            children.setdefault(s["parent"], []).append(s)
    counts = {"working": 0, "blocked": 0, "idle": 0, "done": 0, "unknown": 0}
    agents, attention = [], []
    for p in panes:
        pid = p["pane_id"]
        st = p.get("agent_status") if p.get("agent_status") in counts else "unknown"
        counts[st] += 1
        sid = pane_sessions.get(pid)
        s = sessions.get(sid) or {}
        tok = s.get("tokens") or {}
        kids = max(sum(1 for c in children.get(sid, []) if now_ms - (c.get("updated") or 0) < SUBAGENT_LIVE_MS), s.get("subagents") or 0)
        entered = since.get(pid)
        age = int(now - entered) if isinstance(entered, (int, float)) else None
        lines = [str(x).strip() for x in (last.get(pid) or []) if str(x).strip()][-3:]
        pr = prompts.get(pid)
        flags = []
        if st == "blocked":
            flags.append("needs_approval")
            if age is not None and age > BLOCKED_LONG_S:
                flags.append("blocked_long")
        if st == "working" and age is not None and age > WORKING_LONG_S:
            flags.append("working_long")
        quiet = max(0, int((now_ms - s["updated"]) / 1000)) if s.get("updated") else None
        if st == "working" and quiet is not None and quiet > STALL_S and not kids:
            flags.append("stalled")                          # a long tool run can look the same: the flag asks for a look, not for action
        if lines and ERR_RE.search(" ".join(lines)):
            flags.append("possible_error")
        ho = (handoffs or {}).get(pid)
        if ho and st in ("idle", "done"):
            flags.append("handed_off_waiting")               # the person handed this session to the manager and it is waiting for its next step
        lp = (loops or {}).get(pid)
        if lp and lp.get("paused"):
            flags.append("loop_paused")                      # a self-improvement loop stopped itself and is waiting for a human
        a = {
            "id": pid,
            "name": s.get("title") or p.get("terminal_title_stripped") or pid,
            "workspace": ws_labels.get(p.get("workspace_id"), p.get("workspace_id")),
            "given": given_name(ws_labels.get(p.get("workspace_id")), p.get("cwd"), p.get("machine"), p.get("workspace_id"), named, pid),
            "cwd": p.get("cwd"),
            "tool": p.get("agent") or "shell",
            "status": st,
            "since_s": age,
            "quiet_s": quiet,
            "model": s.get("model"),
            "tokens": (tok.get("in") or 0) + (tok.get("out") or 0) + (tok.get("reasoning") or 0),
            "subagents_active": kids,
            "needs_approval": ({"summary": pr.get("summary"), "options": pr.get("options"), "sig": pr.get("sig"),
                                **{k: pr[k] for k in ("labels", "kind", "descs", "free", "multi", "checked") if pr.get(k) is not None}} if pr else None),
            "last_lines": lines,
            "flags": flags,
            "machine": p.get("machine"),
            "readonly": bool(p.get("discovered") or (p.get("remote") and not p.get("control"))),
            "handed_off": ({"note": str(ho.get("note") or "")[:400], "minutes": int((now - ho.get("t", now)) / 60)} if ho else None),
            "loop": ({"round": lp["iter"], "of": lp["max_rounds"], "phase": lp["phase"], "paused": bool(lp["paused"]), "why_paused": lp["pause_reason"][:160] or None,
                      "minutes_left": int(lp["time_left"] / 60)} if lp else None),
        }
        agents.append(a)
        if flags:
            attention.append({"id": pid, "name": a["name"], "flags": flags, "readonly": a["readonly"]})
    attention.sort(key=lambda x: 0 if "needs_approval" in x["flags"] else 1)
    return {"now": now, "counts": counts, "attention": attention, "agents": agents, "last_event_seq": last_seq}

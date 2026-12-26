import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import manager  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def lease():
    c = Clock()
    return manager.Lease(clock=c), c


def test_claim_and_exclusive_holder():
    l, c = lease()
    ok, st = l.claim("mgr-a", ttl=60)
    assert ok and st["holder"] == "mgr-a" and "approve" not in st["caps"]
    ok, why = l.claim("mgr-b")
    assert not ok and "mgr-a" in why


def test_expiry_lets_another_agent_take_over():
    l, c = lease()
    l.claim("a", ttl=60)
    c.t += 61
    assert l.status()["holder"] is None
    ok, _ = l.claim("b")
    assert ok and l.status()["holder"] == "b"


def test_heartbeat_extends_only_for_holder():
    l, c = lease()
    l.claim("a", ttl=60)
    c.t += 50
    assert l.heartbeat("a", ttl=60)[0]
    assert l.status()["expires_in"] == 60
    assert not l.heartbeat("b")[0]


def test_revoke_and_release():
    l, _ = lease()
    l.claim("a")
    assert not l.release("b")[0]
    assert l.release("a")[0]
    l.claim("a")
    l.revoke()
    assert l.status()["holder"] is None


def test_bad_names_rejected():
    l, _ = lease()
    for bad in ("", "a b", "x" * 41, None, "../x"):
        assert not l.claim(bad)[0]


def test_authorize_requires_lease():
    l, _ = lease()
    assert not l.authorize("a", "send_prompt", {"pane": "w1:p1", "text": "hi"})[0]
    l.claim("a")
    assert l.authorize("a", "send_prompt", {"pane": "w1:p1", "text": "hi"})[0]
    assert not l.authorize("b", "send_prompt", {})[0]


def test_destructive_ops_never_allowed():
    l, _ = lease()
    l.claim("a")
    l.set_approve(True)
    for op in ("close_pane", "workspace_close", "tab_close", "worktree_remove", "agent_start", "spinup", "new_project", "add_session", "create_project"):
        ok, why = l.authorize("a", op, {})
        assert not ok and ("not available" in why or "only an assistant the user named" in why)   # close_pane: named assistants only


def test_keys_limited_to_interrupts():
    l, _ = lease()
    l.claim("a")
    assert l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["esc"]})[0]
    assert l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["ctrl+c"]})[0]
    assert not l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["esc", "enter"]})[0]
    assert not l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["enter", "enter"]})[0]
    assert not l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["up"]})[0]
    assert not l.authorize("a", "send_keys", {"pane": "w1:p1"})[0]
    assert not l.authorize("a", "broadcast", {"panes": ["w1:p1"], "keys": ["enter"]})[0]
    assert l.authorize("a", "broadcast", {"panes": ["w1:p1"], "text": "hi"})[0]


def test_single_enter_or_clear_line_needs_the_prompt_capability(monkeypatch):
    """Slash commands (OpenCode's /goal) need Enter sent apart from the text; that is no more than send_prompt already allows."""
    l, _ = lease()
    l.claim("a")
    assert l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["enter"]})[0]
    assert l.authorize("a", "send_keys", {"pane": "m/w1:p1", "keys": ["ctrl+u"]})[0]
    monkeypatch.setattr(manager, "DEFAULT_CAPS", tuple(c for c in manager.DEFAULT_CAPS if c != "prompt"))
    ok, why = l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["enter"]})
    assert not ok and "prompt" in why
    assert l.authorize("a", "send_keys", {"pane": "w1:p1", "keys": ["esc"]})[0]


def test_agents_can_never_pass_ack_or_force():
    """ack/force get text or keys into an agent sitting on a permission prompt: only a person at the page may do that."""
    l, _ = lease()
    l.claim("a")
    for op, args in (("send_text", {"pane": "w1:p1", "text": "y", "ack": True}),
                     ("send_prompt", {"pane": "w1:p1", "text": "y", "force": True}),
                     ("send_keys", {"pane": "w1:p1", "keys": ["enter"], "ack": True})):
        ok, why = l.authorize("a", op, args)
        assert not ok and "person" in why


def test_approval_needs_human_switch_and_never_always():
    l, _ = lease()
    l.claim("a")
    args = {"pane": "w1:p1", "choice": "once", "sig": "x"}
    ok, why = l.authorize("a", "permission", args)
    assert not ok and "human" in why
    l.set_approve(True)
    assert l.authorize("a", "permission", args)[0]
    assert l.authorize("a", "permission", {**args, "choice": "reject"})[0]
    assert not l.authorize("a", "permission", {**args, "choice": "always"})[0]


def test_ttl_is_clamped():
    l, _ = lease()
    assert l.claim("a", ttl=1)[1]["expires_in"] == manager.TTL_MIN
    l.release("a")
    assert l.claim("a", ttl=10**9)[1]["expires_in"] == manager.TTL_MAX
    l.release("a")
    assert l.claim("a", ttl="junk")[1]["expires_in"] == manager.TTL_DEFAULT


def digest(**over):
    base = dict(
        panes=[
            {"pane_id": "w1:p1", "agent_status": "blocked", "workspace_id": "w1", "cwd": "/x", "agent": "opencode", "terminal_title_stripped": "t1"},
            {"pane_id": "w1:p2", "agent_status": "working", "workspace_id": "w1", "cwd": "/x", "agent": "claude"},
            {"pane_id": "w1:p3", "agent_status": "idle", "workspace_id": "w1", "cwd": "/x", "agent": "opencode"},
        ],
        ws_labels={"w1": "proj"},
        sessions={"s1": {"title": "Fix bug", "model": "m", "tokens": {"in": 10, "out": 5, "reasoning": 1}, "parent": None},
                  "k1": {"parent": "s1", "updated": 99_000}, "k2": {"parent": "s1", "updated": 1}},
        pane_sessions={"w1:p1": "s1"},
        last={"w1:p3": ["Traceback (most recent call last)", "", "ValueError: boom"]},
        prompts={"w1:p1": {"summary": "run rm -rf build", "options": ["Allow once", "Reject"], "sig": "abc"}},
        since={"w1:p1": 100, "w1:p2": 100, "w1:p3": 4990},
        now=5000, now_ms=100_000, last_seq=7,
    )
    base.update(over)
    return manager.build_digest(**base)


def test_digest_counts_and_attention_order():
    d = digest()
    assert d["counts"]["blocked"] == 1 and d["counts"]["working"] == 1 and d["counts"]["idle"] == 1
    assert d["last_event_seq"] == 7
    assert d["attention"][0]["id"] == "w1:p1"
    by = {a["id"]: a for a in d["agents"]}
    assert by["w1:p1"]["flags"] == ["needs_approval", "blocked_long"]
    assert by["w1:p1"]["needs_approval"]["sig"] == "abc"
    assert by["w1:p1"]["name"] == "Fix bug" and by["w1:p1"]["tokens"] == 16
    assert by["w1:p1"]["subagents_active"] == 1
    assert "working_long" in by["w1:p2"]["flags"]
    assert by["w1:p3"]["flags"] == ["possible_error"]
    assert by["w1:p3"]["last_lines"] == ["Traceback (most recent call last)", "ValueError: boom"]
    assert by["w1:p2"]["workspace"] == "proj"


def test_digest_quiet_system_has_no_attention():
    d = digest(panes=[{"pane_id": "w1:p3", "agent_status": "idle", "workspace_id": "w1"}], last={}, prompts={}, since={"w1:p3": 4999})
    assert d["attention"] == []


def test_registry_ask_stores_a_short_instruction_that_expires(tmp_path):
    import controllers
    now = [1000.0]
    reg = controllers.Registry([], tmp_path / "state.json", clock=lambda: now[0])
    assert reg.pending_request() is None
    req = reg.ask("  look at   the\nloop " + "x" * 900)
    assert req["note"].startswith("look at the loop x") and len(req["note"]) == 600 and req["age"] == 0
    first = req["id"]
    now[0] += 60
    assert reg.pending_request()["id"] == first and reg.pending_request()["age"] == 60
    assert reg.ask("again")["id"] != first
    now[0] += controllers.Registry.REQUEST_LIFE_S + 1
    assert reg.pending_request() is None                                              # an old instruction is never acted on late
    reg.set_limits(paused=True)
    assert reg.limits()["paused"] is True and reg.ask("")["note"] == ""               # asking does not disturb the other settings


def test_named_assistant_grants_never_reach_manager_brains():
    import manager as m
    t = [1000.0]
    lease = m.Lease(clock=lambda: t[0])
    lease.set_extra({"hermes-text": ["approve", "close", "commit", "push"], "ctl-brain": ["approve", "close"]})
    assert lease.extra == {"hermes-text": ["approve", "close", "commit"]}          # push is not grantable; brains get nothing
    assert lease.claim("ctl-brain", 300)[0]
    assert not lease.authorize("ctl-brain", "close_pane", {"pane": "w1:p1"})[0]
    assert not lease.authorize("ctl-brain", "permission", {"pane": "w1:p1", "choice": "once", "sig": "s"})[0]
    lease.release("ctl-brain")
    assert lease.claim("hermes-text", 300)[0]
    assert lease.authorize("hermes-text", "close_pane", {"pane": "w1:p1"})[0]
    assert lease.authorize("hermes-text", "permission", {"pane": "w1:p1", "choice": "once", "sig": "s"})[0]
    assert not lease.authorize("hermes-text", "permission", {"pane": "w1:p1", "choice": "always", "sig": "s"})[0]
    assert lease.authorize("hermes-text", "git_commit", {"machine": "laptop", "path": "/u/p", "message": "x"})[0]
    assert not lease.authorize("hermes-text", "git_commit", {"machine": "laptop", "path": "/u/p", "message": " "})[0]
    assert not lease.authorize("hermes-text", "git_push", {"path": "/u/p"})[0]

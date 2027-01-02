"""The phone page (/godview/pocket): served with the hub token, wired to real endpoints, and guarded like the desktop page."""
import importlib.machinery
import importlib.util
import json
import re
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agents  # noqa: E402
import server  # noqa: E402

HTML = (ROOT / "pocket.html").read_text()
SERVER = (ROOT / "server.py").read_text()


# ---------- the real route ----------
def test_pocket_page_is_served_with_the_token_and_build(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/godview/pocket", timeout=10) as r:
            body = r.read().decode()
            assert r.status == 200 and r.headers["Content-Type"].startswith("text/html")
    finally:
        srv.shutdown()
        srv.server_close()
    assert server.TOKEN in body and "__TOKEN__" not in body
    assert f'name="herdr-build" content="{server.build_id()}"' in body and "__BUILD__" not in body
    assert 'name="herdr-token"' in body and "<title>God View Pocket</title>" in body


def test_pocket_page_is_self_contained_phone_first_and_themed():
    vp = re.search(r'<meta name="viewport" content="([^"]+)"', HTML).group(1)
    for part in ("width=device-width", "initial-scale=1", "maximum-scale=1", "minimum-scale=1", "user-scalable=no",
                 "viewport-fit=cover", "interactive-widget=resizes-content"):
        assert part in vp, part
    assert '<script src="/godview-themes.js"></script>' in HTML and 'rel="manifest"' in HTML
    assert '<link rel="manifest" href="/manifest-pocket.webmanifest">' in HTML
    assert 'name="apple-mobile-web-app-title" content="God View Pocket"' in HTML
    assert not re.search(r'(?:src|href)="https?://', HTML)                          # no external assets
    assert 'name="apple-mobile-web-app-capable"' in HTML and 'name="mobile-web-app-capable"' in HTML
    assert "-webkit-tap-highlight-color" in HTML or "min-height:44px" in HTML
    assert "env(safe-area-inset-bottom)" in HTML
    # reading, chatting and typing all live in this one page
    for tab in ("read", "chat", "term"):
        assert f'data-tab="{tab}"' in HTML
    for tid in ("v-read", "v-chat", "v-term", "v-chatlog", "v-chatsend", "v-termkeys", "v-termscr", "v-termin", "v-termsend"):
        assert f'id="{tid}"' in HTML, tid


def test_every_api_route_pocket_calls_exists_on_the_hub():
    apis = set(re.findall(r"""['"](/api/[A-Za-z0-9_/-]+)""", HTML))
    assert {"/api/wall", "/api/prompts", "/api/action", "/api/chat", "/api/term", "/api/machines", "/api/route",
            "/api/project/start", "/api/project/session", "/api/project/create", "/api/project/job",
            "/api/rules", "/api/push", "/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test", "/api/push/config"} <= apis
    missing = sorted(p for p in apis if p not in SERVER)
    assert not missing, f"pocket.html calls API routes server.py never mentions: {missing}"


# ---------- gv's ordering and the thumb bar ----------
def test_gv_ordering_and_thumb_bar_keys_are_present():
    assert HTML.index("sec('sec-blocked','WAITING'") < HTML.index("sec('sec-ready','READY'") \
        < HTML.index("sec('sec-working','WORKING'") < HTML.index("sec('sec-idle','IDLE'")
    assert 'id="keys"' in HTML
    for key in ("w", "y", "n", "a", "v", "m", "l", "W", "s"):
        assert f'data-k="{key}"' in HTML, key
    assert "if('wynavmlWs'.includes(e.key))" in HTML or "'wynavmlWs'.includes(e.key)" in HTML


def test_ready_excludes_read_only_sessions_and_wall_filters_tools():
    ready = HTML.split("function isReady(a){")[1].split("\n}")[0]
    assert "if(a.readonly)return false" in ready
    assert "AGENT_TOOLS.includes(a.tool)" in HTML
    assert "const AGENT_TOOLS=['claude','codex','opencode','hermes',...Object.keys(OTHERTOOLS)];" in HTML
    others = HTML.split("const OTHERTOOLS={")[1].split("};")[0]
    assert dict(re.findall(r"(\w+):'([^']+)'", others)) == {t: agents.name(t) for t in agents.CODERS if t not in agents.FULL}


def test_a_tool_without_a_readable_chat_opens_in_its_terminal():
    assert "if(P.tab==='chat'&&noChat(a))P.tab='term';" in HTML


# ---------- answers, confirmations and guards ----------
def test_every_answer_goes_through_a_confirmation_with_the_exact_prompt():
    for fn in ("answerByChoice", "answerOption", "answerTyped"):
        body = HTML.split(f"async function {fn}(")[1].split("\nasync function ")[0].split("\nfunction ")[0]
        assert "confirmAct(" in body, fn
        assert "summaryText(pr)" in body, fn
    assert "async function sendAnswer(a,pr,choice,extra)" in HTML
    assert "const args={pane:a.id,choice,sig:pr.sig,sure:false};" in HTML
    assert "if(pr.selected==null)" in HTML                                         # an unreadable highlight is never guessed
    assert "if(choice==='always'&&String(id).includes('/'))" in HTML                # other computers: once or reject only
    assert "opts.includes('Allow always')&&!remote" in HTML
    assert "free==null" in HTML                                                    # typed answers only when the question offers one
    for choice in ("once", "reject", "always"):
        assert f"choice==='{choice}'" in HTML
    assert "never always" in HTML


def test_gv_keys_confirm_and_do_not_bypass_blocks():
    y_key = HTML.split("if(k==='y'||k==='n'){")[1].split("if(k==='a'){")[0]
    assert "answerByChoice(a.id,k==='y'?'once':'reject')" in y_key                # y/n share the confirmed answer path
    stop = HTML.split("async function stopKey(){")[1].split("async function doKey(")[0]
    assert "confirmAct(" in stop and "keys:['esc']" in stop
    end = HTML.split("async function endKey(){")[1].split("async function forceEnd(a){")[0]
    assert "confirmAct(" in end and "WRAP_UP" in end and "'end_agent'" in end
    force = HTML.split("async function forceEnd(a){")[1].split("async function stopKey(){")[0]
    assert force.count("confirmAct(") == 1 and "sign:d1.sign" in force                  # asked what it would do, confirmed, then sent that sign
    later = HTML.split("async function laterKey(){")[1].split("async function endKey(){")[0]
    assert "confirmAct(" in later


def test_terminal_is_locked_while_blocked_unless_unlocked_for_that_prompt():
    lock = HTML.split("function termLocked(a){")[1].split("\n}")[0]
    assert "stRaw(a)!=='blocked'" in lock and "P.term.unlock===a.id&&P.term.unlockSig===sig" in lock
    key = HTML.split("async function termSendKey(k){")[1].split("async function termSendText(){")[0]
    assert "['esc','ctrl+c'].includes(k)" in key
    assert "if(blocked&&!locked)args.ack=true" in key
    text = HTML.split("async function termSendText(){")[1].split("/* ---------- quick start")[0]
    assert "if(blocked&&locked)" in text and "if(blocked&&!locked)args.ack=true" in text
    unlock = HTML.split("async function termUnlock(){")[1].split("async function termSendKey(")[0]
    assert "confirmAct(" in unlock and "P.term.unlockSig=sig" in unlock
    assert "if(P.term.unlockSig&&P.term.unlockSig!==sig)" in HTML                    # relocks when the request changes


# ---------- quick start / new project ----------
def test_quick_start_wires_to_route_and_project_endpoints():
    assert "seqGo:0" in HTML                                                       # counters are initialized (NaN bug regression)
    qsgo = HTML.split("async function qsGo(){")[1].split("async function qsCreate(){")[0]
    assert "const seq=++P.qs.seqGo" in qsgo and "P.qs.seqGo!==seq" in qsgo
    assert "/api/project/start" in qsgo and "/api/project/session" in qsgo and "/api/project/job?id=" in qsgo
    create = HTML.split("async function qsCreate(){")[1].split("/* ---------- standing rules sheet")[0]
    assert "const seq=++P.qs.seqGo" in create and "/api/project/create" in create
    assert "P.qs.seqGo!==seq" in create
    assert "postTo('/api/route'" in HTML
    for tool in ("claude", "codex", "opencode"):
        assert f'data-qt="{tool}"' in HTML
    assert "gv.tool." in HTML and "gv.recent" in HTML
    assert "P.qs.tool==='claude'" in HTML                                           # claude trust prompt answered only for claude


# ---------- standing approvals sheet ----------
def test_rules_sheet_adds_and_removes_after_confirmations_and_says_the_hub_enforces():
    assert "hub-enforced" in HTML.lower() or "The <b>hub</b>" in HTML
    assert "no rules yet · nothing is auto-approved" in HTML
    assert "Never Allow always" in HTML
    add = HTML.split("async function ruleAdd(){")[1].split("async function ruleRemove(")[0]
    assert "confirmAct(" in add and "postTo('/api/rules',{op:'add',project:proj,request:req})" in add
    rem = HTML.split("async function ruleRemove(id){")[1].split("/* ---------- push:")[0]
    assert "confirmAct(" in rem and "postTo('/api/rules',{op:'remove',id})" in rem
    assert "data-rule-rm=" in HTML and "data-rule-rm" in HTML and "rules-projects" in HTML
    assert "Allow once" in HTML
    # rows show when a rule fired (and only for five minutes)
    assert "function ruleLine(a)" in HTML and "a.rule_fired" in HTML and "P.now-(rf.t||0)>300" in HTML
    assert "rulebadge" in HTML and "Answered by a standing rule" in HTML


# ---------- phone push ----------
def test_push_sheet_uses_the_existing_push_endpoints_and_deep_links():
    for needle in ("navigator.serviceWorker.register('/sw.js'", "PushManager", "Notification.requestPermission",
                   "/api/push/subscribe", "/api/push/test", "/api/push/unsubscribe", "/api/push/config",
                   "gv-open", "gv-close", "Add to Home Screen", "tailscale serve", "data-pact", "data-pev",
                   "enable phone push", "send test", "remove all devices"):
        assert needle in HTML, needle
    assert "if(isIOS()&&!isStandalone())" in HTML
    assert "window.isSecureContext" in HTML
    sw = (ROOT / "sw.js").read_text()
    assert "/godview/pocket" in sw and "Android|iPhone|iPad|iPod|Mobile" in sw     # phone taps open the pocket page


# ---------- deep links and view ----------
def test_deep_links_and_live_view_poll_only_the_open_tab():
    assert "function hashSel()" in HTML and "'#sel='+encodeURIComponent" in HTML
    tick = HTML.split("async function tick(){")[1].split("function init(){")[0]
    assert "P.tab==='chat'" in tick and "P.tab==='term'" in tick
    assert "chatPoll().catch" in tick and "termPoll().catch" in tick
    assert "poll().catch" in tick
    assert "visibilitychange" in HTML and "document.hidden" in HTML
    assert "checkBuild(mc)" in HTML and "refreshToken()" in HTML                   # token refreshes after a hub restart
    assert "function goLogin(){saveReturnHash();location.href='/login?next=/godview/pocket'}" in HTML
    assert "if(r.status===401){goLogin();return null}" in HTML


def test_mobile_enhancements_are_wired_in_the_page():
    # 1) quick start collapses while waiting; keyboard hides the thumb bar and tracks visualViewport
    assert 'id="qs-bar"' in HTML and "qsCollapseSync()" in HTML and "classList.toggle('compact'" in HTML
    assert "qsAfterSubmit()" in HTML and "P.qs.open=false" in HTML
    assert "body.kb-open #keys{display:none}" in HTML and "visualViewport" in HTML
    assert "--vvh" in HTML and "--vvtop" in HTML and "syncKeyboard()" in HTML
    # iOS keyboard shell: non-scrolling body, visual-viewport-sized app/view, internal list scrolling,
    # keyboard detected from the viewport delta and chrome compacted while typing
    assert "body{position:fixed;inset:0;width:100%;overflow:hidden}" in HTML
    assert "#app{position:fixed;top:var(--vvtop,0px)" in HTML and "height:var(--vvh,100dvh)" in HTML
    assert "#list{flex:1;min-height:0;overflow-y:auto" in HTML
    assert "top:var(--vvtop,0px);bottom:calc(var(--kh)" in HTML
    assert "--kbbot" in HTML and "m.kb>100" in HTML and "editingField()" in HTML and "function blurInput()" in HTML
    assert "visualViewport.addEventListener('resize',queueKeyboard)" in HTML
    assert "body.kb-open .vh .sub{display:none}" in HTML and "body.kb-open #v-need .nb .q{display:none}" in HTML
    assert "body.kb-open #v-termwarn .grow.warn{display:none}" in HTML and "body.kb-open #v-termkeys" in HTML
    assert "function termRefit()" in HTML and "termRefit()" in HTML and "chatMaxH()" in HTML
    assert "t.closest('.sheet,#cfm')" in HTML and "t.closest('#qs')" in HTML
    assert "$('#v-head').addEventListener('click'" in HTML
    # 2) rule from prompt + project chips (no datalist)
    assert "data-mkrule" in HTML and "make this a rule" in HTML and "rule_requests" in HTML and "rule_project" in HTML
    assert "function rulePrimary(" in HTML and "data-rproj=" in HTML and "<datalist" not in HTML
    # 3) back handling, drafts per pane, and hash return after login
    assert "addEventListener('popstate'" in HTML and "histPush(" in HTML and "histBackFor(" in HTML
    assert "draftSet('qs'" in HTML and "draftSet('chat'" in HTML and "draftSet('term'" in HTML
    assert "draftGet('chat'" in HTML and "draftGet('term'" in HTML and "draftGet('qs')" in HTML
    assert "function saveReturnHash(" in HTML and "function restoreReturn()" in HTML and "gv.return" in HTML
    login = (ROOT / "login.html").read_text()
    assert "gv.return" in login and "location.hash" in login
    # 4) stale-while-revalidate wall snapshot + reconnecting banner
    assert "loadWallCache()" in HTML and "saveWallCache(w)" in HTML and "gv.wall" in HTML
    assert 'id="net"' in HTML and "function renderNet()" in HTML and "reconnecting…" in HTML and "last seen" in HTML
    assert "addEventListener('online'" in HTML and "addEventListener('offline'" in HTML
    # 5) PWA badge, push dedupe/test/quiet, and manifest shortcuts
    assert "navigator.setAppBadge" in HTML and "navigator.clearAppBadge" in HTML
    assert "quiet for 1 hour" in HTML and "pushQuiet(60)" in HTML and "quiet_minutes" in HTML
    assert "P.push.open&&Date.now()-P.push.at>4000" in HTML
    man = json.loads((ROOT / "manifest.webmanifest").read_text())
    urls = {x["url"] for x in man.get("shortcuts", [])}
    assert {"/godview/pocket#waiting", "/godview/pocket#new", "/godview/pocket#rules"} <= urls
    sw = (ROOT / "sw.js").read_text()
    assert "n.tag === tag" in sw and "actions:" in sw and "dismiss" in sw


def test_pocket_has_its_own_installable_identity_and_locks_terminal_zoom():
    man = json.loads((ROOT / "manifest-pocket.webmanifest").read_text())
    assert man["id"] == "/godview/pocket" and man["start_url"] == "/godview/pocket" and man["scope"] == "/godview/pocket"
    assert man["display"] == "standalone" and man["name"] == "God View Pocket" and man["short_name"]
    assert man["icons"] and all(i["src"] in server.PUBLIC_STATIC for i in man["icons"])
    urls = {x["url"] for x in man.get("shortcuts", [])}
    assert {"/godview/pocket#waiting", "/godview/pocket#new", "/godview/pocket#rules"} <= urls
    assert "/manifest-pocket.webmanifest" in server.PUBLIC_STATIC
    # zoom/pan lock: viewport limits, iOS gesture events, multi-touch pinch, double-tap, terminal scroll lock
    for ev in ("gesturestart", "gesturechange", "gestureend"):
        assert ev in HTML
    assert "e.touches&&e.touches.length>1" in HTML and "e.preventDefault()" in HTML
    assert "addEventListener('dblclick'" in HTML
    assert "#v-termscr{flex:1;min-height:0;overflow-x:hidden;overflow-y:auto" in HTML
    assert "touch-action:pan-y" in HTML and "el.scrollLeft=0" in HTML
    # chat pending dedupe compares every text item in a user message
    assert "filter(i=>i.t==='text').map(i=>i.text).join" in HTML


def test_login_remembers_the_device_by_default():
    login = (ROOT / "login.html").read_text()
    assert 'name="remember"' in login and "checked" in login and "Keep me signed in" in login
    auth = (ROOT / "auth.py").read_text()
    assert "REMEMBER_TTL" in auth and "_token_key" in auth and "sessions_path" in auth


def test_pocket_triage_buttons_allow_all_once_and_end_all_ready():
    # WAITING gets "allow all once" only when 2+ eligible approvals are waiting; READY gets "end all ready" only with 2+
    assert "allowOnceList().length>=2?'<button type=\"button\" id=\"l-allowall\">allow all once</button>':''" in HTML
    assert "g.ready.length>=2?'<button type=\"button\" id=\"l-endall\">end all ready</button>':''" in HTML
    assert "if(e.target.closest('#l-allowall')){allowAllOnce();return}" in HTML
    assert "if(e.target.closest('#l-endall')){endAllReady();return}" in HTML
    assert "act('permission_all',bulkOnceItems(list))" in HTML
    # allow-all's confirm says just this once, never always; end-all's confirm says each wraps up first and never forces
    assert "Each one is allowed just this once, never always." in HTML
    assert "Never forced." in HTML
    endall = HTML.split("async function endAllReady(){")[1].split("\nasync function ")[0]
    assert "act('end_agent',{pane:cur.id})" in endall and "force_end_agent" not in endall
    assert "one action at a time" in endall


def test_a_question_the_hub_cannot_read_leads_to_its_screen():
    assert 'data-act="term"' in HTML and "what==='term'?'term':'read'" in HTML
    assert HTML.count('data-need="term"') == 2 and "if(nd){setTab(nd.dataset.need);return}" in HTML
    assert "Use READ to answer it." not in HTML and "answer it in the agent's own terminal" not in HTML
    assert "P.herdrDown=w.available===false" in HTML and "isn't answering, so its own agents are missing here" in HTML

"""Another computer joins the hub with one command. Standard library only.

The easy way: a person taps "Add a computer" (gv, the web page or the app), which opens the hub's door for 15 minutes. The installer on the other
computer finds the hub among the person's own computers on Tailscale and asks to join. Both sides show the same number, and the person taps Allow.
The way with a code: `godctl add` on the hub's computer prints a command with a code that works once, for 15 minutes.
Either way the other computer gets a key of its own, and keeps herdr and the reporter running."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import godclient

LASTS = 15 * 60
LETTERS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"                # none that look alike
GET = "curl -fsSL https://godviewer.com/install.sh | sh"
INSTALL = GET + " -s -- --join"
PORT = 8787
TAILNET = ipaddress.ip_network("100.64.0.0/10")


# ---------- the code, on the hub. Only its hash is kept.

def _file(data):
    return Path(data) / "join.json"


def _hash(code):
    return hashlib.sha256(re.sub(r"[^A-Z0-9]", "", str(code or "").upper()).encode()).hexdigest()


def new_code(data, now=None):
    code = "-".join("".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(3))
    tmp = _file(data).with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"hash": _hash(code), "until": (now or time.time()) + LASTS}, f)
    os.replace(tmp, _file(data))
    return code


def is_right(data, code, now=None):
    try:
        d = json.loads(_file(data).read_text())
        return hmac.compare_digest(d["hash"], _hash(code)) and (now or time.time()) < d["until"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def spend(data):
    """It works once. False when another computer was faster."""
    try:
        _file(data).unlink()
        return True
    except OSError:
        return False


# ---------- the door, on the hub: requests to join, which only a signed-in person can allow. In memory: a restart closes it.

class Door:
    MOST, TRIES, QUIET, ANSWERED = 5, 12, 45, 120                       # waiting at once; requests per address while open; seconds until one that stopped asking is gone; seconds an answer is kept

    def __init__(self, changed=lambda: None):
        self._lock, self._changed = threading.Lock(), changed
        self._until, self._asks, self._tries = 0, {}, {}

    def _tidy(self, now):
        if now >= self._until:
            self._asks = {i: a for i, a in self._asks.items() if a["state"] != "waiting"}
        gone = [i for i, a in self._asks.items() if now - a["seen"] > (self.QUIET if a["state"] == "waiting" else self.ANSWERED)]
        for i in gone:
            del self._asks[i]

    def open(self, now=None):
        now = now or time.time()
        with self._lock:
            if now >= self._until:
                self._tries = {}
            self._until = now + LASTS
        self._changed()

    def close(self):
        with self._lock:
            self._until = 0
            self._asks = {i: a for i, a in self._asks.items() if a["state"] != "waiting"}
        self._changed()

    def ask(self, name, watch, address, again=False, now=None):
        """{id, ticket, number} for the computer that asks, or None while the door is closed. JoinError when it asks too much."""
        now = now or time.time()
        with self._lock:
            self._tidy(now)
            if now >= self._until:
                return None
            self._tries[address] = self._tries.get(address, 0) + 1
            if self._tries[address] > self.TRIES:
                raise JoinError("This computer asked too often. Close Add a computer on the hub and open it again.")
            self._asks = {i: a for i, a in self._asks.items() if a["address"] != address or a["state"] != "waiting"}      # asked again: the new one counts
            if sum(a["state"] == "waiting" for a in self._asks.values()) >= self.MOST:
                raise JoinError("Too many computers are asking at once. Try again in a minute.")
            if any(a["name"] == name and a["state"] == "waiting" for a in self._asks.values()):
                raise JoinError(f"Another computer called {name} is asking right now. Give this one another name with --machine NAME.")
            taken = {a["number"] for a in self._asks.values()}
            number = next(n for n in iter(lambda: f"{secrets.randbelow(10000):04d}", None) if n not in taken)
            i, ticket = secrets.token_hex(8), secrets.token_urlsafe(32)
            self._asks[i] = {"name": name, "watch": bool(watch), "address": address, "again": bool(again), "number": number,
                             "ticket": hashlib.sha256(ticket.encode()).hexdigest(), "state": "waiting", "t": now, "seen": now}
        self._changed()
        return {"id": i, "ticket": ticket, "number": number}

    def look(self, i, ticket, address, now=None):
        """How a request stands, for the computer that made it: (state, name, first read of an answer). An answer is kept for two minutes, so a
        lost reply can be read again; the same computer only."""
        now = now or time.time()
        with self._lock:
            self._tidy(now)
            a = self._asks.get(i) if isinstance(i, str) else None
            if not a or a["address"] != address or not hmac.compare_digest(a["ticket"], hashlib.sha256(str(ticket).encode()).hexdigest()):
                return "gone", None, False
            if a["state"] == "waiting":
                a["seen"] = now
                return a["state"], a["name"], False
            first = not a.get("read")
            a["read"] = True
            return a["state"], a["name"], first

    def answer(self, i, number, allow, now=None):
        """A person allows or refuses the request that shows this number. Its name, or None when it isn't there any more. One yes closes the door."""
        now = now or time.time()
        with self._lock:
            self._tidy(now)
            a = self._asks.get(i) if isinstance(i, str) else None
            if not a or a["state"] != "waiting" or a["number"] != str(number):
                return None
            a["state"], a["seen"] = "allowed" if allow else "refused", now
            if allow:
                self._until = 0
                self._asks = {k: x for k, x in self._asks.items() if x["state"] != "waiting"}
        self._changed()
        return a["name"]

    def forget(self, name):
        """A computer that was removed can't read its old answer again: that would hand it a new key."""
        with self._lock:
            self._asks = {i: a for i, a in self._asks.items() if a["name"] != name}
        self._changed()

    def view(self, now=None):
        now = now or time.time()
        with self._lock:
            self._tidy(now)
            return {"open": max(0, int(self._until - now)),
                    "waiting": [{"id": i, **{k: a[k] for k in ("name", "number", "watch", "address", "again")}} for i, a in self._asks.items() if a["state"] == "waiting"]}


# ---------- godctl add

def _programs(which=shutil.which):
    return [t for t in (which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale") if t and os.path.exists(t)]


def _tailscale(*args, which=shutil.which):
    """What each Tailscale program on this computer answers."""
    for t in _programs(which):
        try:
            p = subprocess.run([t, *args], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
            if p.returncode == 0:
                yield p.stdout
        except (OSError, ValueError, subprocess.SubprocessError):
            continue


def tailscale_ip(which=shutil.which):
    for said in _tailscale("ip", "-4", which=which):
        try:
            ip = (said.split() or [""])[0]
            if ip and ipaddress.ip_address(ip) in TAILNET:
                return ip
        except ValueError:
            continue
    return None


def my_computers(status):
    """[(name, address)] of the person's own computers that are on, from `tailscale status --json`. Never what someone else shared with them or a
    colleague's computer: a hub can start agents on the computers that join it."""
    me, suffix = status.get("Self") or {}, str(status.get("MagicDNSSuffix") or "")
    if status.get("BackendState") != "Running" or not me.get("UserID"):
        return []
    out = []
    for p in (status.get("Peer") or {}).values():
        dns = str(p.get("DNSName") or "").rstrip(".")
        mine = p.get("UserID") == me["UserID"] or bool(p.get("Tags")) and bool(suffix) and dns.endswith("." + suffix)      # a tagged server belongs to nobody, but is in the same network
        ip = next((x for x in p.get("TailscaleIPs") or [] if why_not(x) is None), None)
        if mine and p.get("Online") and ip and not p.get("ShareeNode"):
            out.append((re.sub(r"[^\w.-]", "", dns.split(".")[0] or str(p.get("HostName") or ""))[:40] or ip, ip))
    return out


def _call(hub, path, body=None, timeout=15):
    """(status, answer) from a hub. Never through a proxy: a key can come back this way."""
    req = urllib.request.Request(f"http://{hub}{path}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            code, raw = r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read(4096)
    d = json.loads(raw)
    if not isinstance(d, dict):
        raise ValueError
    return code, d


def find_hubs():
    """[(name, "address:port", can it be asked)] of the God View hubs on the person's own computers."""
    mine = []
    for said in _tailscale("status", "--json"):
        try:
            mine = my_computers(json.loads(said))
            break
        except (ValueError, AttributeError, TypeError):
            continue
    found = []

    def look(name, ip):
        try:
            code, d = _call(f"{ip}:{PORT}", "/api/app/hello", timeout=3)
            if code == 200 and d.get("app") == "godview":
                found.append((name, f"{ip}:{PORT}", d.get("join") is True))
        except (OSError, ValueError):
            pass
    ts = [threading.Thread(target=look, args=x, daemon=True) for x in mine[:100]]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    return sorted(found)


def why_not(address):
    """Why the hub must not be opened on this address, or None."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return f"{address} is not an address like 100.64.0.10"
    if ip.version != 4 or ip.is_loopback or ip.is_unspecified or not (ip in TAILNET or ip.is_private):
        return f"{address} is not on a private network, and the hub must never be reachable from the internet"
    return None


def reaches(address, port, seconds=20):
    end = time.time() + seconds
    while True:
        try:
            socket.create_connection((address, port), timeout=2).close()
            return True
        except OSError:
            if time.time() > end:
                return False
            time.sleep(0.5)


def open_hub(address=None, out=print, password=None, again="godctl add"):
    """Let the person's other computers and phone reach the hub of this computer. "address:port", or None (and it says why)."""
    import auth
    import service
    port = service.our_hub()
    if port is None:
        out("The hub on this computer isn't kept running by this copy of God View, so it can't be opened from here.\n"
            "No hub yet?  godctl setup      Your own service for it?  DEPLOY.md says how to add a computer by hand.")
        return None
    args = service.hub_args()
    bound = args[args.index("--bind") + 1] if "--bind" in args[:-1] else None
    if not address and bound and why_not(bound) is None:
        address = bound
        if ipaddress.ip_address(bound) in TAILNET:                            # a Tailscale address that changed: follow this computer's now
            address = tailscale_ip() or bound
    address = address or tailscale_ip()
    if not address:
        if _programs():
            out("Tailscale is installed on this computer but not connected. Sign in (on a Mac: open the Tailscale app; on Linux: sudo tailscale up).\n"
                f"Then run this again:  {again}")
        else:
            phone_too = again == "godctl phone"
            out(f"Your {'computer and your phone' if phone_too else 'computers'} need a private network between them. The simplest is Tailscale, free for personal use:\n"
                f"  1. install it on this computer and on {'your iPhone or iPad' if phone_too else 'the other one'}: https://tailscale.com/download\n"
                "  2. sign in on both with the same account\n"
                f"Then run this again:  {again}")
        return None
    problem = why_not(address)
    if problem:
        out(problem)
        return None
    if auth.load_record() is None:
        out("Your hub will now be reachable from your other computers, so it needs a password (for its web page and the phone). Choose one:")
        if (password or auth.set_password_interactive)():
            return None
    if bound != address:
        out(f"Opening the hub to your private network, on {address} …")
        try:
            service.install_hub(port=port, bind=address, auth="--auth" in args)
        except (RuntimeError, ValueError) as e:
            out(f"That didn't work: {e}")
            return None
    if not reaches(address, port):
        out(f"The hub doesn't answer on {address}:{port}. Is that this computer's address, and is Tailscale on?")
        return None
    return f"{address}:{port}"


def add(address=None, out=print, password=None, ssh=None, name="", watch=False, over=None):
    """On the hub's computer. Prints the command for the other one, or runs it there through ssh."""
    import computers
    if ssh and not computers.HOST.match(ssh):
        out("Give the computer as you would type it after ssh, for example  sam@192.168.1.20")
        return 2
    where = open_hub(address, out, password)
    if not where:
        return 1
    if ssh:
        return (over or computers.add_over_ssh)(ssh, f"{INSTALL} {where}/{new_code(godclient.data_dir())}", name=name, watch=watch)
    out(f"""
On the other computer, open a terminal and paste this:

  {INSTALL} {where}/{new_code(godclient.data_dir())}

It works once, for {LASTS // 60} minutes. God View is already there?  godctl join  with the last part of it.
Its web page, from any of your computers or your phone: http://{where}/godview""")
    return 0


# ---------- godctl phone

HTTPS_PORTS = (443, 8443, 10000)
LINK = re.compile(r"https://login\.tailscale\.com/\S+")


def _ts(*args, timeout=30, which=shutil.which):
    """(worked, what it said) from this computer's Tailscale. One that waits for the person (it printed a link) is stopped after `timeout`."""
    said = "Tailscale isn't installed on this computer: https://tailscale.com/download"
    for t in _programs(which):
        try:
            p = subprocess.run([t, *args], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
            ok = p.returncode == 0
            said = p.stdout if ok else p.stdout + p.stderr                  # a warning beside a good answer is not part of it
        except subprocess.TimeoutExpired as e:
            ok, said = False, (e.stdout or b"") + (e.stderr or b"")
        except OSError as e:
            ok, said = False, str(e).encode()
        said = said.decode(errors="replace").strip()
        if ok or LINK.search(said) or "denied" in said.lower():
            return ok, said
    return False, said


def _me():
    """The person's user name; not from $USER, which isn't always set."""
    import pwd
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return "$USER"


def https_place(serving, name, port):
    """(https port, is the hub there already) in what `tailscale serve status --json` lists, or (None, False). What the person serves already is
    never replaced, and a port that Funnel opens to the internet is never used."""
    web, tcp, funnel = serving.get("Web") or {}, serving.get("TCP") or {}, serving.get("AllowFunnel") or {}
    hub = {f"http://{h}:{port}" for h in ("127.0.0.1", "localhost")}
    free = None
    for p in HTTPS_PORTS:
        if funnel.get(f"{name}:{p}"):
            continue
        root = ((web.get(f"{name}:{p}") or {}).get("Handlers") or {}).get("/") or {}
        if str(root.get("Proxy") or "").rstrip("/") in hub:
            return p, True
        if free is None and str(p) not in tcp and f"{name}:{p}" not in web:
            free = p
    return free, False


def answers_https(url, seconds=90, sleep=time.sleep):
    """The hub answers there, with a certificate this computer trusts. The first certificate can take a minute. With curl: a Mac's own Python may
    not know any certificates."""
    end = time.time() + seconds
    while True:
        try:
            p = subprocess.run(["curl", "-fsS", "--noproxy", "*", "-m", "20", url + "/api/app/hello"], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            if p.returncode == 0 and json.loads(p.stdout).get("app") == "godview":
                return True
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass
        if time.time() > end:
            return False
        sleep(3)


def phone(out=print, password=None):
    """On the hub's computer: the https address the iPhone and iPad app needs, made by Tailscale and only for the person's own network."""
    where = open_hub(out=out, password=password, again="godctl phone")
    if not where:
        return 1
    port = int(where.rsplit(":", 1)[1])
    try:
        ok, said = _ts("status", "--json")
        status = json.loads(said) if ok else {}
        name = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".")
        if status.get("BackendState") != "Running":
            out("Tailscale isn't connected on this computer. Turn it on, then run this again:  godctl phone")
            return 1
        if not name or not status.get("CertDomains"):
            out("Tailscale has to be allowed to make https addresses, once for your whole network:\n"
                "  1. open https://login.tailscale.com/admin/dns\n"
                "  2. turn on MagicDNS, and below it HTTPS Certificates\n"
                "Then run this again:  godctl phone")
            return 1
        ok, said = _ts("serve", "status", "--json")
        serving = json.loads(said or "{}") if ok else None
        if not isinstance(serving, dict):
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        out("Tailscale on this computer gave an answer God View doesn't understand. Update Tailscale, then run this again:  godctl phone")
        return 1
    at, there = https_place(serving, name, port)
    if at is None:
        out("Tailscale already uses this computer's https addresses for something else, and that is left alone. See them with:  tailscale serve status")
        return 1
    url = f"https://{name}" + ("" if at == 443 else f":{at}")
    if not there:
        out(f"Asking Tailscale for {url} …")
        ok, said = _ts("serve", "--bg", f"--https={at}", f"http://127.0.0.1:{port}")
        link = LINK.search(said)
        if not ok:
            if link:
                out(f"Tailscale wants your OK first. Open this, allow it, then run  godctl phone  again:\n  {link[0]}")
            elif "denied" in said.lower():
                out(f"Tailscale only takes this from an administrator. Allow your own user once, then run  godctl phone  again:\n  sudo tailscale set --operator={_me()}")
            else:
                out(f"Tailscale didn't do it: {said[-400:] or 'it gave no reason'}")
            return 1
    out("Checking that it answers (the first time can take a minute) …")
    if not answers_https(url):
        out(f"{url} doesn't answer yet. Wait a few minutes, then run this again:  godctl phone")
        return 1
    out(f"""
Ready. On your iPhone or iPad, with Tailscale on and signed in to the same account:

  address    {url}
  password   the one you chose for this hub (a new one:  godview-hub --set-password)

Only your own Tailscale network can open it, not the internet. To take it back:  tailscale serve --https={at} off""")
    return 0


# ---------- godctl join

class JoinError(RuntimeError):
    pass


def parse(where):
    """"100.64.0.10:8787/ABCD-EFGH-JKLM" -> ("100.64.0.10:8787", "ABCD-EFGH-JKLM")"""
    m = re.match(r"^(?:http://)?(\w[\w.-]*(?::\d{1,5})?)/([A-Za-z0-9-]{12,20})$", str(where or "").strip())
    if not m:
        raise JoinError("That isn't the whole code. On the hub's computer, type  godctl add  and copy all of the line it prints.")
    return (m[1] if ":" in m[1] else m[1] + ":8787"), m[2]


TOO_OLD = "That hub is too old to add computers this way. On its computer, type  godctl update"


def _no_answer(hub):
    return JoinError(f"The hub at {hub} doesn't answer. Is Tailscale on here, signed in with the same account as on the hub's computer?")


def trade(hub, code, machine, timeout=15):
    """The code for this computer's own key."""
    try:
        said, d = _call(hub, "/api/join", {"code": code, "machine": machine}, timeout)
    except (OSError, ValueError):
        raise _no_answer(hub) from None
    if said == 200 and isinstance(d.get("key"), str):
        return d
    why = str(d.get("error") or "")
    raise JoinError(TOO_OLD if said in (401, 403, 404) and "code" not in why else why or f"the hub said {said}")


HOW = "gv: type /add      web page: type /add      app: the menu, Add a computer"


def knock(hub, machine, watch=False, out=print, sleep=time.sleep, clock=time.monotonic):
    """Ask the hub to join, and wait until a person there allows it: this computer's own key. JoinError when it doesn't come to that."""
    end, mine, told, lost = clock() + LASTS, None, False, 0
    try:
        while clock() < end:
            try:
                if mine:
                    said, d = _call(hub, "/api/join/wait", {"id": mine["id"], "ticket": mine["ticket"]})
                else:
                    said, d = _call(hub, "/api/join/ask", {"machine": machine, "watch": watch})
                lost = 0
            except (OSError, ValueError):
                lost += 1
                if not mine and not told or lost > 20:
                    raise _no_answer(hub) from None
                sleep(2)
                continue
            if mine:
                if said == 200 and d.get("state") == "allowed" and isinstance(d.get("key"), str):
                    return d
                if d.get("state") == "refused":
                    raise JoinError("The hub said no to this computer.")
                if d.get("state") == "gone":
                    raise JoinError("The hub isn't waiting for this computer any more. Tap Add a computer there, then ask again.")
            elif said == 200 and d.get("number"):
                mine = d
                out(f"\n  Number:  {d['number']}\n\nThe hub now shows \"{machine} wants to join\". If the number there is the same, allow it. Waiting …")
            elif d.get("closed"):
                if not told:
                    out(f"\nThe hub only takes new computers after you say so. Open Add a computer there:\n  {HOW}\nWaiting …")
                told = True
            else:
                raise JoinError(TOO_OLD if said in (401, 403, 404) else str(d.get("error") or f"the hub said {said}"))
            sleep(2)
    except KeyboardInterrupt:
        raise JoinError("Stopped.") from None
    raise JoinError("Nobody allowed it in time.")


def key_file():
    return Path.home() / ".config" / "godview" / "joined.key"


def keep_key(key):
    f = key_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as h:
        h.write(key + "\n")
    os.chmod(f, 0o600)
    return f


def point_gv(hub, user):
    """gv here reads from that hub over ssh, unless gv was already told where its hub is. Returns the ssh address it will use."""
    f = Path.home() / ".config" / "gv" / "config.json"
    try:
        d = json.loads(f.read_text())
        if not isinstance(d, dict):
            return None
    except FileNotFoundError:
        d = {}
    except (OSError, ValueError):
        return None                                                    # theirs, and not readable: leave it
    if d.get("hub_ssh"):
        return d["hub_ssh"]
    host = hub.rsplit(":", 1)[0]
    d.update(hub_ssh=f"{user}@{host}" if user and re.match(r"^[A-Za-z_][\w.-]*$", user) else host, hub_web=f"http://{hub}/godview")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, indent=2) + "\n")
    return d["hub_ssh"]


def wait_for_tailscale(out=print, sleep=time.sleep, seconds=600):
    """Tailscale isn't there or isn't signed in: say so, open its page, and wait. True once it is on."""
    if tailscale_ip():
        return True
    page = "https://tailscale.com/download"
    out(f"To find your hub, this computer needs to be on Tailscale, like the hub's:\n  1. install it from {page} (free for personal use)\n"
        "  2. sign in with the same account as on the hub's computer\nThis goes on by itself once it is on. Waiting …      (ctrl+c stops)")
    if sys.platform == "darwin" and not os.environ.get("SSH_CONNECTION"):
        subprocess.run(["open", page], capture_output=True, timeout=10)
    try:
        for _ in range(seconds // 3):
            if tailscale_ip():
                return True
            sleep(3)
    except KeyboardInterrupt:
        pass
    out("Tailscale isn't on yet. Later:  godctl join")
    return False


def choose(hubs, ask=input, out=print):
    """Which hub, when there are more. None for none of them."""
    if len(hubs) == 1:
        return hubs[0]
    out("\nThere are God View hubs on these computers of yours:")
    for i, h in enumerate(hubs, 1):
        out(f"  {i}. {h[0]}")
    try:
        said = ask(f"Which one should this computer join? [1-{len(hubs)}, Enter for none] ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return hubs[int(said) - 1] if said.isdecimal() and 1 <= int(said) <= len(hubs) else None


def join(where=None, machine=None, watch=False, yes=False, ask=input, out=print, hubs=None):
    """On the other computer: one question, then everything. `where`: what `godctl add` printed, only the hub's address, or nothing (it is looked for).
    None when the person said no."""
    import gitview
    import service
    import setup_here
    code = name = None
    if not where:
        if hubs is None:
            if not wait_for_tailscale(out):
                return 1
            out("Looking for your hub …")
            hubs = find_hubs()
        if not hubs:
            out("No hub found on your computers. Is it on, is Tailscale on there too, and is it open to your other computers?\nOn the hub's computer, type  godctl add  : it opens the hub, and prints a command that works here.")
            return 1
        got = choose(hubs, ask, out)
        if not got:
            out("Nothing was changed. Later:  godctl join")
            return None
        name, hub, can = got
        if not can:
            out(f"The hub on {name} is older and can't be asked. On its computer:  godctl update   or   godctl add")
            return 1
    elif re.match(r"^\d{1,3}(\.\d{1,3}){3}(:\d{1,5})?$", str(where)) and why_not(str(where).split(":")[0]) is None:
        hub = where if ":" in where else f"{where}:{PORT}"
    else:
        try:
            hub, code = parse(where)
        except JoinError as e:
            out(str(e))
            return 1
    machine = machine or gitview.machine_name()
    if service.beacon_file().exists() and not service.our_beacon():
        out(f"This computer already reports to a hub, set up by hand ({service.beacon_file()}). Remove that first if you want it to join another one.")
        return 1
    if os.environ.get("SSH_CONNECTION") and sys.platform == "darwin":
        out("Note: over ssh a Mac may refuse to start things at login. If a step fails, run this in a terminal on that Mac itself.")
    got, tried = {}, []

    def first():
        tried.append(1)
        got.update(trade(hub, code, machine) if code else knock(hub, machine, watch, out))
        keep_key(got["key"])

    def report():
        opts = {} if watch else {"allow_control": True, "allow_create": True}
        service.install("beacon", url=f"http://{hub}", key_file=str(key_file()), machine=machine, scans=[], max_repos=20, **opts)
        service.restart_beacon()
        return f"this computer reports to the hub as {machine}, and starts doing so by itself"
    which = f"on {name} ({hub})" if name else f"at {hub}"
    head = [f"\nThis computer joins the hub {which}, and shows up there as \"{machine}\" (another name: --machine NAME)."]
    head.append("The hub will only see its agents (--watch)." if watch else
                "From the hub, your phone and your other computers you can then start, message and answer agents here. Only look?  Add --watch.")
    rc = setup_here.steps("herdr and the reporter", report, head=head, first=first, yes=yes, ask=ask, out=out, later="godctl join" + (f" {where}" if where else ""))
    if not got:
        return 1 if tried or where else None
    ssh = None if service.our_hub() is not None or service.answers() else point_gv(hub, str(got.get("user") or ""))
    out(f"\nNow open a NEW terminal window and start an agent as you always do. It shows up at http://{hub}/godview within a few seconds.")
    if ssh:
        out(f"gv works here too, once this works without asking for a password:  ssh {ssh}")
    return rc

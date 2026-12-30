"""Another computer joins the hub with one command. Standard library only.

On the hub: `godctl add` opens it to your private network (asking for a password if there is none) and prints a command with a code that works once, for
15 minutes. On the other computer that command installs God View, trades the code for a key of its own, and keeps herdr and the reporter running."""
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
import time
import urllib.error
import urllib.request
from pathlib import Path

import godclient

LASTS = 15 * 60
LETTERS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"                # none that look alike
INSTALL = "curl -fsSL https://godviewer.com/install.sh | sh -s -- --join"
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


# ---------- godctl add

def tailscale_ip(which=shutil.which):
    for t in (which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if not t or not os.path.exists(t):
            continue
        try:
            p = subprocess.run([t, "ip", "-4"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
            ip = p.stdout.split()[0] if p.returncode == 0 and p.stdout.split() else ""
            if ip and ipaddress.ip_address(ip) in TAILNET:
                return ip
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None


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


def add(address=None, out=print, password=None):
    """On the hub's computer. Prints the command for the other one."""
    import auth
    import service
    port = service.our_hub()
    if port is None:
        out("The hub on this computer isn't kept running by this copy of God View, so it can't be opened from here.\n"
            "No hub yet?  godctl setup      Your own service for it?  DEPLOY.md says how to add a computer by hand.")
        return 1
    args = service.hub_args()
    bound = args[args.index("--bind") + 1] if "--bind" in args[:-1] else None
    address = address or (bound if bound and why_not(bound) is None else None) or tailscale_ip()
    if not address:
        out("Your computers need a private network between them. The simplest is Tailscale, free for personal use:\n"
            "  1. install it on this computer and on the other one: https://tailscale.com/download\n"
            "  2. sign in on both with the same account\n"
            "Then run this again:  godctl add")
        return 1
    problem = why_not(address)
    if problem:
        out(problem)
        return 1
    if auth.load_record() is None:
        out("Your hub will now be reachable from your other computers, so it needs a password (for its web page and the phone). Choose one:")
        if (password or auth.set_password_interactive)():
            return 1
    if bound != address:
        out(f"Opening the hub to your private network, on {address} …")
        try:
            service.install_hub(port=port, bind=address, auth="--auth" in args)
        except (RuntimeError, ValueError) as e:
            out(f"That didn't work: {e}")
            return 1
    if not reaches(address, port):
        out(f"The hub doesn't answer on {address}:{port}. Is that this computer's address, and is Tailscale on?")
        return 1
    out(f"""
On the other computer, open a terminal and paste this:

  {INSTALL} {address}:{port}/{new_code(godclient.data_dir())}

It works once, for {LASTS // 60} minutes. God View is already there?  godctl join  with the last part of it.
Its web page, from any of your computers or your phone: http://{address}:{port}/godview""")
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


def trade(hub, code, machine, timeout=15):
    """The code for this computer's own key."""
    req = urllib.request.Request(f"http://{hub}/api/join", json.dumps({"code": code, "machine": machine}).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:      # never through a proxy: the key comes back this way
            d = json.loads(r.read(4096))
        if not isinstance(d, dict) or not isinstance(d.get("key"), str):
            raise ValueError
        return d
    except urllib.error.HTTPError as e:
        try:
            why = str(json.loads(e.read(4096)).get("error") or "")
        except (ValueError, AttributeError, OSError):
            why = ""
        if e.code in (401, 403, 404) and "code" not in why:
            why = "That hub is too old to add computers this way. On its computer, type  godctl update"
        raise JoinError(why or f"the hub said {e.code}") from None
    except (OSError, ValueError):
        raise JoinError(f"The hub at {hub} doesn't answer. Is Tailscale on here, signed in with the same account as on the hub's computer?") from None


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


def join(where, machine=None, watch=False, yes=False, ask=input, out=print):
    """On the other computer: one question, then everything."""
    import gitview
    import service
    import setup_here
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
    got = {}

    def first():
        got.update(trade(hub, code, machine))
        keep_key(got["key"])

    def report():
        opts = {} if watch else {"allow_control": True, "allow_create": True}
        service.install("beacon", url=f"http://{hub}", key_file=str(key_file()), machine=machine, scans=[], max_repos=20, **opts)
        service.restart_beacon()
        return f"this computer reports to the hub as {machine}, and starts doing so by itself"
    head = [f"\nThis computer joins the hub at {hub}, and shows up there as \"{machine}\" (another name: --machine NAME)."]
    head.append("The hub will only see its agents (--watch)." if watch else
                "From the hub, your phone and your other computers you can then start, message and answer agents here. Only look?  Add --watch.")
    rc = setup_here.steps("herdr and the reporter", report, head=head, first=first, yes=yes, ask=ask, out=out, later=f"godctl join {where}")
    if not got:
        return 1
    ssh = None if service.our_hub() is not None or service.answers() else point_gv(hub, str(got.get("user") or ""))
    out(f"\nNow open a NEW terminal window and start an agent as you always do. It shows up at http://{hub}/godview within a few seconds.")
    if ssh:
        out(f"gv works here too, once this works without asking for a password:  ssh {ssh}")
    return rc

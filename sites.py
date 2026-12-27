"""Web sites that run on this computer while someone builds them (a dev server an agent started), and a door to one for a single device.

Nothing here is on by itself. When the app asks, the web servers of your own user that run in a project folder are listed. Opening one makes a
small forwarder on this computer's Tailscale address that only lets in the one device that asked, and that closes when it isn't used for a
while. The site itself stays on localhost. Standard library only."""
import html
import http.client
import ipaddress
import os
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import previews

IDLE_S = 30 * 60
MOST = 40
TAILNET = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
NOT_SITES = {"herdr", "ollama", "postgres", "mysqld", "redis-server", "mongod", "sshd", "tailscaled", "claude", "codex", "opencode"}


def _run(*cmd):
    for exe in (cmd[0], "/usr/sbin/" + cmd[0]):                  # services often have no /usr/sbin on their PATH
        try:
            return subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=8).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
    return ""


def parse_ss(out):
    """`ss -ltnpH` -> {port: (host, pid, name)}. Processes of other users have no pid there, and are left out."""
    found = {}
    for ln in out.splitlines():
        parts, who = ln.split(), re.search(r'\(\("([^"]+)",pid=(\d+)', ln)
        if len(parts) >= 4 and who:
            _add(found, parts[3], int(who[2]), who[1])
    return found


def parse_lsof(out):
    """`lsof -nP -iTCP -sTCP:LISTEN -Fpcn` -> the same."""
    found, pid, name = {}, None, ""
    for ln in out.splitlines():
        if ln[:1] == "p" and ln[1:].isdigit():
            pid = int(ln[1:])
        elif ln[:1] == "c":
            name = ln[1:]
        elif ln[:1] == "n" and pid:
            _add(found, ln[1:], pid, name)
    return found


def _add(found, addr, pid, name):
    host, _, port = addr.rpartition(":")
    host = host.strip("[]").split("%")[0]
    if not port.isdigit() or host not in ("127.0.0.1", "::1", "*", "0.0.0.0", "::", "::ffff:127.0.0.1"):
        return
    to = "::1" if host == "::1" else "127.0.0.1"
    if int(port) not in found or to == "127.0.0.1":
        found[int(port)] = (to, pid, name)


def listening():
    found = parse_ss(_run("ss", "-ltnpH")) if os.path.isdir("/proc") else {}
    return found or parse_lsof(_run("lsof", "-nP", "-a", "-u", str(os.getuid()), "-iTCP", "-sTCP:LISTEN", "-Fpcn"))


def cwd_of(pid):
    try:
        return os.path.realpath(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        pass
    line = next((x for x in _run("lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn").splitlines() if x.startswith("n/")), "")
    return os.path.realpath(line[1:]) if line else ""


def look(host, port, timeout=2.0):
    """The title of the page that is served there ("" if it has none, or sends you on), else None."""
    c = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        c.request("GET", "/", headers={"Accept": "text/html", "Host": f"localhost:{port}", "User-Agent": "GodView"})
        r = c.getresponse()
        if "html" not in (r.getheader("Content-Type") or ""):
            return "" if r.status in (301, 302, 303, 307, 308) else None
        head = r.read(30000).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        c.close()
    m = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    return " ".join(html.unescape(m[1]).split())[:80] if m else ""


def running(home=None, ports=listening, where=cwd_of, page=look, skip=()):
    """The sites in project folders here: [{port, title, cwd, by}]. God View's own server is not one of them."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    mine = {os.getpid(), *skip}
    todo = [(p, h, pid, n) for p, (h, pid, n) in sorted(ports().items()) if p >= 1024 and pid not in mine and n not in NOT_SITES][:MOST]
    if not todo:
        return []

    def one(x):
        port, host, pid, name = x
        cwd = where(pid)
        if not cwd.startswith(home + os.sep) or os.path.isfile(os.path.join(cwd, "godctl")) or "/Library/" in cwd or "/." in cwd[len(home):]:
            return None                                          # apps, tools and God View itself, not something you are building
        title = page(host, port)
        return None if title is None else {"port": port, "title": title, "cwd": cwd, "by": name, "host": host}
    with ThreadPoolExecutor(8) as pool:
        return [x for x in pool.map(one, todo) if x]


class Door(previews.Forwarder):
    """Closes itself when nobody came through for a while."""

    def __init__(self, host, public_port, port, allow, to):
        super().__init__(host, public_port, port, allow, to=to)
        self.used = time.time()

    def passed(self):
        self.used = time.time()


class Doors:
    def __init__(self, host=None, sites=running):
        self.host, self.sites, self.open_, self.lock = host or previews.tailscale_ip, sites, {}, threading.Lock()
        self.watcher = None

    def tidy(self, now=None):
        now = now or time.time()
        with self.lock:
            for port, d in list(self.open_.items()):
                if now - d.used > IDLE_S or not d.alive:
                    d.stop()
                    del self.open_[port]

    def open(self, port, who):
        """Let the device with address `who` reach the site on `port`. Returns (ok, address or why not)."""
        try:
            ip = ipaddress.ip_address(str(who))
        except ValueError:
            return False, "no address to let in"
        if not any(ip in net for net in TAILNET if net.version == ip.version):
            return False, "only a device on your Tailscale network can open it"
        site = next((s for s in self.sites() if s["port"] == port), None)
        if not site:
            return False, f"nothing you are building answers on port {port} there any more"
        host = self.host()
        if not host:
            return False, "that computer has no Tailscale address"
        self.tidy()
        with self.lock:
            d = self.open_.get(port)
            if not d or d.to != site["host"]:
                if d:
                    d.stop()
                for public in (40000 + port % 20000, 0):         # the same address each time, so the page keeps what it stored
                    try:
                        d = Door(host, public, port, (), site["host"])
                        break
                    except OSError:
                        d = None
                if not d:
                    return False, "no free port for it there"
                d.start()
                self.open_[port] = d
            d.allow.add(str(ip))
            d.passed()
            self._watch()
            return True, f"http://{host}:{d.srv.getsockname()[1]}"

    def _watch(self):
        if self.watcher and self.watcher.is_alive():
            return

        def loop():
            while self.open_:
                time.sleep(60)
                self.tidy()
        self.watcher = threading.Thread(target=loop, daemon=True)
        self.watcher.start()


DOORS = Doors()

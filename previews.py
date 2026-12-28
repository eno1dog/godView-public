"""Run a project's app on this computer and make it reachable from other computers on your Tailscale network. Standard library only.

A *preview* is a named, pre-approved command (for example the Gazette dashboard's `python3 -m gazette serve`) listed in
~/.config/godview/previews.json on the computer that runs it. The God View can start, stop and restart a preview by NAME only: the command
itself never comes from the hub, so a request can only ever run something you already approved on this computer.

An app that listens on 127.0.0.1 is made reachable over the tailnet by a small TCP forwarder bound to this computer's Tailscale address only
(`public_port` -> `port`), so nothing is exposed beyond your own tailnet. The forwarder has no sign-in of its own: only preview an app you are
happy to expose to your own devices. To make that safe, every preview names the tailnet addresses that may open it (`allow`); any other
source address is dropped at once, so other people or devices on a shared tailnet cannot see it.
"""
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,40}$")
CONF_PATH = Path.home() / ".config" / "godview" / "previews.json"
STATE_PATH = Path.home() / ".cache" / "godview" / "previews-state.json"
LOG_DIR = Path.home() / ".cache" / "godview"
MAX_PREVIEWS = 8


class PreviewError(ValueError):
    """A preview we refuse to define or run, worded for the person who asked."""


def clean_entry(d, home=None):
    """Validate one config entry. Returns the cleaned dict or raises PreviewError."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    if not isinstance(d, dict):
        raise PreviewError("a preview must be an object")
    name = d.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise PreviewError("name: 1 to 32 lowercase letters, digits, - or _, starting with a letter or digit")
    cwd = os.path.realpath(os.path.expanduser(str(d.get("cwd") or "")))
    if not os.path.isdir(cwd) or not (cwd + os.sep).startswith(home + os.sep) or cwd == home:
        raise PreviewError("cwd must be an existing project folder inside your home folder")
    cmd = d.get("cmd")
    if not isinstance(cmd, list) or not cmd or len(cmd) > 24 or not all(isinstance(x, str) and 0 < len(x) <= 300 and "\x00" not in x for x in cmd):
        raise PreviewError("cmd must be a list of words (an argument list, not a shell string), for example [\"python3\", \"-m\", \"app\", \"serve\"]")
    ports = []
    for k in ("port", "public_port"):
        v = d.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not 1024 <= v <= 65535:
            raise PreviewError(f"{k} must be a number from 1024 to 65535")
        ports.append(v)
    if ports[0] == ports[1]:
        raise PreviewError("public_port must differ from port (the app listens on port; the tailnet address uses public_port)")
    env = d.get("env") or {}
    if not isinstance(env, dict) or len(env) > 20 or not all(isinstance(k, str) and ENV_KEY_RE.match(k) and isinstance(v, str) and len(v) <= 300 for k, v in env.items()):
        raise PreviewError("env must be a few NAME: value pairs of plain text")
    allow = d.get("allow")
    if not isinstance(allow, list) or not 1 <= len(allow) <= 8:
        raise PreviewError("allow: list the addresses allowed to open it (for example your laptop's Tailscale address): the forwarder has no sign-in of its own")
    try:
        allow = [str(ipaddress.ip_address(str(x).strip())) for x in allow]
    except ValueError:
        raise PreviewError("allow must be plain IP addresses") from None
    out = {"name": name, "cwd": cwd, "cmd": cmd, "port": ports[0], "public_port": ports[1], "env": env, "allow": allow}
    data = d.get("data")
    if data:                                                      # optional: a clean copy of the app's data folder that a reset restores, so test data does not pile up
        if not isinstance(data, dict):
            raise PreviewError("data must be {live, pristine, exclude}")
        live, pristine = (os.path.realpath(os.path.expanduser(str(data.get(k) or ""))) for k in ("live", "pristine"))
        for label, p in (("live", live), ("pristine", pristine)):
            if not (p + os.sep).startswith(home + os.sep) or p == home:
                raise PreviewError(f"data.{label} must be a folder inside your home folder")
        if live == pristine or (live + os.sep).startswith(pristine + os.sep) or (pristine + os.sep).startswith(live + os.sep):
            raise PreviewError("data.live and data.pristine must be two separate folders (neither inside the other)")
        excl = data.get("exclude") or []
        if not isinstance(excl, list) or len(excl) > 10 or not all(isinstance(x, str) and re.match(r"^[A-Za-z0-9._-]{1,60}$", x) for x in excl):
            raise PreviewError("data.exclude must be a few plain folder or file names")
        out["data"] = {"live": live, "pristine": pristine, "exclude": excl}
    return out


def load_config(path=None, home=None):
    """The valid previews in the config file (invalid entries are skipped, never fatal)."""
    try:
        data = json.loads(Path(path or CONF_PATH).read_text())
    except (OSError, ValueError):
        return []
    out, seen = [], set()
    for d in data if isinstance(data, list) else []:
        try:
            e = clean_entry(d, home)
        except PreviewError:
            continue
        if e["name"] not in seen:
            seen.add(e["name"])
            out.append(e)
    return out[:MAX_PREVIEWS]


def save_config(entries, path=None):
    p = Path(path or CONF_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(entries, f, indent=1)


def add_entry(d, path=None, home=None):
    """Validate and add (or replace) one preview. Returns the cleaned entry."""
    e = clean_entry(d, home)
    cur = [x for x in load_config(path, home) if x["name"] != e["name"]]
    if len(cur) >= MAX_PREVIEWS:
        raise PreviewError(f"at most {MAX_PREVIEWS} previews")
    clash = next((x["name"] for x in cur if {x["port"], x["public_port"]} & {e["port"], e["public_port"]}), None)
    if clash:
        raise PreviewError(f"a port is already used by the preview '{clash}'")
    save_config(cur + [e], path)
    return e


def remove_entry(name, path=None, home=None):
    cur = load_config(path, home)
    left = [x for x in cur if x["name"] != name]
    if len(left) == len(cur):
        return False
    save_config(left, path)
    return True


def tailscale_ip():
    """This computer's Tailscale IPv4 address, or None. GODVIEW_PREVIEW_HOST overrides it (tests, unusual setups)."""
    if os.environ.get("GODVIEW_PREVIEW_HOST"):
        return os.environ["GODVIEW_PREVIEW_HOST"]
    for exe in ("tailscale", "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale", "/usr/bin/tailscale",
                "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):    # a service has a bare PATH, so look in the usual places too
        try:
            out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=6).stdout.split()
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out:
            return out[0]
    return None


def _pump(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Forwarder(threading.Thread):
    """host:public_port -> 127.0.0.1:port, byte for byte. Stops when `stop()` is called."""

    def __init__(self, host, public_port, port, allow=(), to="127.0.0.1"):
        super().__init__(daemon=True)
        self.allow = set(allow)
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, public_port))
        self.srv.listen(16)
        self.srv.settimeout(0.5)
        self.port, self.to, self.alive = port, to, True

    def passed(self):
        """Someone allowed came through."""

    def run(self):
        while self.alive:
            try:
                c, peer = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if peer[0] not in self.allow:                         # not one of your devices: dropped before anything is read or forwarded
                c.close()
                continue
            try:
                u = socket.create_connection((self.to, self.port), timeout=5)
            except OSError:
                c.close()
                continue
            u.settimeout(None)                                    # a page that listens for changes can be silent for long
            self.passed()
            for a, b in ((c, u), (u, c)):
                threading.Thread(target=_pump, args=(a, b), daemon=True).start()

    def stop(self):
        """Stop accepting and give the port back: waits for the accept loop to notice (it checks twice a second), so a restart can bind the port again at once."""
        self.alive = False
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=2)
        try:
            self.srv.close()
        except OSError:
            pass


def _git(cwd, *args):
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-C", str(cwd), *args], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def _listening(port, timeout=0.4):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=timeout).close()
        return True
    except OSError:
        return False


def listener_pid(port):
    """The process listening on 127.0.0.1:`port`, if we may see it (our own processes), else None."""
    for cmd in (["ss", "-ltnpH", f"sport = :{port}"], ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        m = re.search(r"pid=(\d+)", out) or re.match(r"^\s*(\d+)\s*$", out.strip().splitlines()[0] if out.strip() else "")
        if m:
            return int(m.group(1))
    return None


def _cwd_of(pid):
    try:
        return os.path.realpath(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return ""


def _alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    return True


_DB_SUFFIXES = (".sqlite3", ".sqlite", ".db")


def copy_data(src, dst, exclude=()):
    """Copy a data folder into a new folder `dst` (which must not exist). SQLite files go through SQLite's own backup, so the copy is consistent
    even if the app is writing; names in `exclude` are skipped at the top level. Returns the number of files copied."""
    n = 0
    os.makedirs(dst)
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        if rel == ".":
            dirs[:] = [d for d in dirs if d not in exclude]
            files = [f for f in files if f not in exclude]
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for f in files:
            s, t = os.path.join(root, f), os.path.join(dst, rel, f)
            if f.endswith(_DB_SUFFIXES):
                a = sqlite3.connect(f"file:{s}?mode=ro", uri=True)
                b = sqlite3.connect(t)
                try:
                    a.backup(b)
                finally:
                    a.close()
                    b.close()
            else:
                shutil.copy2(s, t)
            n += 1
    return n


class Previews:
    """The previews of this computer: start, stop, restart, status. `conf`, `state` and `host` are injectable for tests."""

    def __init__(self, conf=None, state=None, host=None, home=None, log_dir=None):
        self.conf, self.state, self.home = conf or CONF_PATH, state or STATE_PATH, home
        self.host = host or tailscale_ip
        self.log_dir = Path(log_dir or LOG_DIR)
        self.fwd = {}
        self.lock = threading.Lock()
        self._behind = {}

    def _entries(self):
        return {e["name"]: e for e in load_config(self.conf, self.home)}

    def _read(self):
        try:
            d = json.loads(Path(self.state).read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, d):
        p = Path(self.state)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d))

    def _forward(self, e, host):
        old = self.fwd.pop(e["name"], None)
        if old:
            old.stop()
        f = Forwarder(host, e["public_port"], e["port"], e["allow"])
        f.start()
        self.fwd[e["name"]] = f

    def start(self, name):
        """Start a preview (and its forwarder). Returns (ok, message)."""
        with self.lock:
            e = self._entries().get(name)
            if not e:
                return False, f"no preview named '{name}' is set up on this computer"
            st = self._read()
            cur = st.get(name)
            if cur and _alive(cur.get("pid")):
                return True, f"{name} is already running"
            host = self.host()
            if not host:
                return False, "this computer has no Tailscale address, so a preview could not be opened from other computers"
            if _listening(e["port"]):                                  # something already serves that port: the same project (started by hand or by an agent) is adopted, anything else is refused
                pid = listener_pid(e["port"])
                cwd = _cwd_of(pid) if pid else ""
                if not (cwd and (cwd + os.sep).startswith(e["cwd"] + os.sep)):
                    return False, f"port {e['port']} is already used by something else" + (f" (process {pid})" if pid else "") + ": stop it, or choose another port for this preview"
                try:
                    self._forward(e, host)
                except OSError as ex:
                    return False, f"could not open port {e['public_port']} on {host}: {str(ex)[:100]}"
                st[name] = {"pid": pid, "started": time.time(), "commit": _git(e["cwd"], "rev-parse", "HEAD") or "", "adopted": True}
                self._write(st)
                return True, f"{name} was already running (started outside the God View, process {pid}): now reachable on {host}:{e['public_port']}"
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                log = open(self.log_dir / f"preview-{name}.log", "ab")
                p = subprocess.Popen(e["cmd"], cwd=e["cwd"], env={**os.environ, **e["env"]}, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            except (OSError, ValueError) as ex:
                return False, f"could not start it: {str(ex)[:120]}"
            try:
                self._forward(e, host)
            except OSError as ex:
                os.killpg(p.pid, signal.SIGTERM)
                return False, f"could not open port {e['public_port']} on {host}: {str(ex)[:100]}"
            st[name] = {"pid": p.pid, "started": time.time(), "commit": _git(e["cwd"], "rev-parse", "HEAD") or ""}
            self._write(st)
        for _ in range(60):                                            # up to ~15 s for the app to start listening
            if p.poll() is not None:
                self.stop(name)
                return False, "it exited right away: " + (self.log_tail(name, 3) or "no output")
            if _listening(e["port"]):
                return True, f"{name} started on {host}:{e['public_port']}"
            time.sleep(0.25)
        self.stop(name)
        return False, f"it did not start listening on port {e['port']} within 15 seconds: " + (self.log_tail(name, 3) or "no output")

    def stop(self, name):
        with self.lock:
            st = self._read()
            cur = st.pop(name, None)
            f = self.fwd.pop(name, None)
            if f:
                f.stop()
            self._write(st)
        if not cur:
            return True, f"{name} was not running"
        pid = cur.get("pid")
        if _alive(pid):
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                pass
            for _ in range(30):
                if not _alive(pid):
                    break
                time.sleep(0.1)
            if _alive(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    pass
        return True, f"{name} stopped"

    def restart(self, name):
        if name not in self._entries():
            return False, f"no preview named '{name}' is set up on this computer"
        self.stop(name)
        return self.start(name)

    def snapshot(self, name):
        """Save the app's current data folder as the clean copy a reset restores. Returns (ok, message)."""
        e = self._entries().get(name)
        if not e or not e.get("data"):
            return False, f"'{name}' has no data folder configured (add data: live, pristine)"
        d = e["data"]
        if not os.path.isdir(d["live"]):
            return False, "the live data folder does not exist"
        tmp = d["pristine"] + ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            n = copy_data(d["live"], tmp, d["exclude"])
        except (OSError, sqlite3.Error) as ex:
            shutil.rmtree(tmp, ignore_errors=True)
            return False, f"could not copy the data: {str(ex)[:120]}"
        shutil.rmtree(d["pristine"], ignore_errors=True)
        os.replace(tmp, d["pristine"])
        return True, f"saved a clean copy of {n} files"

    def reset(self, name):
        """Stop the app, replace its live data with the clean copy, and start it again if it was running. Returns (ok, message)."""
        e = self._entries().get(name)
        if not e or not e.get("data"):
            return False, f"'{name}' has no data folder configured"
        d = e["data"]
        if not os.path.isdir(d["pristine"]):
            return False, "there is no clean copy yet: take one first (godctl preview snapshot " + name + ")"
        was = bool((self._read().get(name) or {}).get("pid") and _alive(self._read()[name]["pid"]))
        self.stop(name)
        tmp, old = d["live"] + ".new", d["live"] + ".old"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        try:
            n = copy_data(d["pristine"], tmp)
            if os.path.isdir(d["live"]):
                os.replace(d["live"], old)
            os.replace(tmp, d["live"])
        except (OSError, sqlite3.Error) as ex:
            shutil.rmtree(tmp, ignore_errors=True)
            if os.path.isdir(old) and not os.path.isdir(d["live"]):
                os.replace(old, d["live"])                       # put the old data back rather than leave the app without any
            return False, f"could not restore the data: {str(ex)[:120]}"
        shutil.rmtree(old, ignore_errors=True)
        msg = f"data reset to the clean copy ({n} files)"
        if was:
            ok, m2 = self.start(name)
            return ok, msg + ("; " + m2 if ok else "; but it did not start: " + m2)
        return True, msg

    def resume(self):
        """After the reporter restarts: reopen the forwarders of previews that are still running."""
        st, changed, host = self._read(), False, None
        for name, e in self._entries().items():
            cur = st.get(name)
            if cur and _alive(cur.get("pid")):
                if name not in self.fwd or not self.fwd[name].is_alive():
                    host = host or self.host()
                    if host:
                        try:
                            self._forward(e, host)
                        except OSError:
                            pass
            elif cur:
                st.pop(name, None)
                f = self.fwd.pop(name, None)
                if f:
                    f.stop()
                changed = True
        if changed:
            self._write(st)

    def log_tail(self, name, n=5):
        try:
            data = (self.log_dir / f"preview-{name}.log").read_bytes()[-4000:].decode("utf-8", "replace")
        except OSError:
            return ""
        return " | ".join(x.strip() for x in data.splitlines() if x.strip())[-300:] if n else ""

    def _commits_behind(self, e, start):
        """Commits that landed in the project's repository since the preview started (so the running code is that many commits old)."""
        if not start:
            return 0
        key = (e["name"], start)
        hit = self._behind.get(key)
        if hit and time.time() - hit[0] < 15:
            return hit[1]
        n = _git(e["cwd"], "rev-list", "--count", f"{start}..HEAD")
        val = int(n) if n and n.isdigit() else 0
        self._behind[key] = (time.time(), val)
        return val

    def status(self):
        """[{name, cwd, running, url, uptime, behind, branch, commit, port, public_port}] for every configured preview (bounded, plain values)."""
        st, host, out = self._read(), None, []
        for name, e in self._entries().items():
            cur = st.get(name)
            running = bool(cur and _alive(cur.get("pid")))
            host = host or self.host()
            row = {"name": name, "cwd": e["cwd"], "running": running, "port": e["port"], "public_port": e["public_port"],
                   "url": f"http://{host}:{e['public_port']}/" if running and host else "", "uptime": int(time.time() - cur["started"]) if running else 0,
                   "behind": self._commits_behind(e, cur.get("commit")) if running else 0,
                   "branch": (_git(e["cwd"], "rev-parse", "--abbrev-ref", "HEAD") or "")[:80], "commit": (_git(e["cwd"], "rev-parse", "--short", "HEAD") or "")[:12],
                   "resettable": bool(e.get("data")) and os.path.isdir(e["data"]["pristine"]) if e.get("data") else False,
                   "snapshot_age": int(time.time() - os.path.getmtime(e["data"]["pristine"])) if e.get("data") and os.path.isdir(e["data"]["pristine"]) else -1}
            out.append(row)
        return out


def clean_report(rows):
    """Preview status pushed by a reporter, forced into bounded plain values."""
    out = []
    for r in (rows if isinstance(rows, list) else [])[:MAX_PREVIEWS]:
        try:
            name = str(r["name"])
            if not NAME_RE.match(name):
                continue
            url = str(r.get("url") or "")
            out.append({"name": name, "cwd": str(r.get("cwd") or "")[:200], "running": bool(r.get("running")),
                        "url": url[:120] if re.match(r"^http://[0-9A-Za-z.\-]{1,60}:\d{2,5}/$", url) else "",
                        "uptime": max(0, int(r.get("uptime") or 0)), "behind": max(0, min(int(r.get("behind") or 0), 100000)),
                        "branch": str(r.get("branch") or "")[:80], "commit": str(r.get("commit") or "")[:12],
                        "resettable": bool(r.get("resettable")), "snapshot_age": max(-1, min(int(r.get("snapshot_age", -1)), 10**9))})
        except (KeyError, TypeError, ValueError):
            continue
    return out

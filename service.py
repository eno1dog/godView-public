"""Install the God View hub, reporter (beacon) or the controller runner so it starts by itself and restarts if it stops. Standard library only.

macOS: a LaunchAgent that runs at login and is kept alive. Linux: a systemd user unit, plus lingering so it also starts at boot
without anyone logging in. Used by `godctl install`; the file generation is separate from loading it so it can be tested.
"""
import os
import plistlib
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

ROLES = {"hub", "beacon", "runner", "tunnel"}
HUB_PORT = 8787


def label(role):
    return f"com.godview.{role}"


def _systemd(text):
    """Escape what systemd would otherwise expand as a specifier or environment variable."""
    return str(text).replace("%", "%%").replace("$", "$$")


def command_args(role, machine=None, scans=(), max_repos=None, allow_control=False, dry_run=False, allow_create=False):
    """The godctl arguments for a role (without python and the godctl path)."""
    if role == "beacon":
        a = ["beacon", "--machine", machine]
        for s in scans:
            a += ["--scan", s]
        if max_repos:
            a += ["--max-repos", str(max_repos)]
        if allow_control:
            a.append("--allow-control")
        if allow_create:
            a.append("--allow-create")
        return a
    return ["run"] + (["--dry-run"] if dry_run else [])


def render(role, *, system, home, python, here, url, key_file, **opts):
    """(path, text_or_bytes, kind) for the service file. `system` is "Darwin" or "Linux"."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {sorted(ROLES)}")
    if role == "beacon" and not opts.get("machine"):
        raise ValueError("a beacon needs --machine NAME (the name this computer shows under in the God View)")
    if role == "tunnel":                                   # an SSH tunnel to the hub for computers that cannot use Tailscale (a full-tunnel VPN)
        if not (opts.get("ssh_user") and opts.get("hosts") and opts.get("target")):
            raise ValueError("a tunnel needs --ssh-user, --hosts (comma separated, home-network address first) and --hub-target IP:PORT")
        # a background /bin/sh may not read ~/Desktop or ~/Documents on macOS, so the script lives in a plain folder (install() copies it there)
        args = ["/bin/sh", f"{home}/.local/share/godview/godview-tunnel", opts["ssh_user"], str(opts.get("port") or 18787), opts["target"], *opts["hosts"]]
    elif role == "hub":
        args = [python, os.path.join(here, "server.py"), "--port", str(opts.get("port") or HUB_PORT)] + (["--bind", opts["bind"]] if opts.get("bind") else []) + (["--auth"] if opts.get("auth") else [])
    else:
        args = [python, os.path.join(here, "godctl")] + command_args(role, **{k: v for k, v in opts.items() if k in ("machine", "scans", "max_repos", "allow_control", "allow_create", "dry_run")})
    path_env = ":".join([f"{home}/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    env = {"GODVIEW_URL": url, "GODVIEW_KEY_FILE": key_file, "PATH": path_env} if role != "tunnel" else {"PATH": path_env, **({"GODVIEW_TUNNEL_ALIAS": opts["alias"]} if opts.get("alias") else {})}
    if role == "hub":                                      # the person's own PATH too: herdr and the agents can be anywhere on it
        env = {"PATH": ":".join(dict.fromkeys([*(p for p in str(opts.get("path") or "").split(":") if p.startswith("/")), *path_env.split(":")])),
               **({"GODVIEW_DATA": opts["data"]} if opts.get("data") else {}), **({"GODVIEW_INSTALLED": "1"} if opts.get("installed") else {})}
    if system == "Darwin":
        log = f"{home}/Library/Logs/godview-{role}.log"
        data = {"Label": label(role), "ProgramArguments": args, "WorkingDirectory": home if role == "tunnel" else here, "EnvironmentVariables": env,
                "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 15, "StandardOutPath": log, "StandardErrorPath": log}
        return f"{home}/Library/LaunchAgents/{label(role)}.plist", plistlib.dumps(data), "launchd"
    wd = _systemd(home if role == "tunnel" else here)
    unit = "\n".join([
        "[Unit]", f"Description=God View {role}", "After=network-online.target", "Wants=network-online.target", "",
        "[Service]", f"WorkingDirectory={wd}", *[f"Environment={shlex.quote(_systemd(k + '=' + v))}" for k, v in env.items()],
        f"ExecStart={shlex.join([_systemd(a) for a in args])}", "Restart=always", "RestartSec=10", "",
        "[Install]", "WantedBy=default.target", ""])
    return f"{home}/.config/systemd/user/godview-{role}.service", unit, "systemd"


def _run(*cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return 127, f"{cmd[0]} is not on this computer"
    return p.returncode, (p.stdout + p.stderr).strip()


def load(path, role, kind):
    """Start the service now and on every login or boot. Returns a list of human-readable steps."""
    steps = []
    if kind == "launchd":
        dom, lab = f"gui/{os.getuid()}", label(role)
        _run("launchctl", "bootout", f"{dom}/{lab}")                    # an edited file is only read after a full reload
        for attempt in range(3):
            rc, out = _run("launchctl", "bootstrap", dom, path)
            if rc == 0:
                break
            time.sleep(1.5)                                             # right after a bootout launchd can briefly refuse
        else:
            raise RuntimeError(f"launchctl bootstrap failed: {out}")
        steps.append(f"loaded {lab}: it runs at every login and is restarted if it stops")
    else:
        name = f"godview-{role}.service"
        _run("systemctl", "--user", "daemon-reload")
        rc, out = _run("systemctl", "--user", "enable", "--now", name)
        if rc != 0:
            raise RuntimeError(f"systemctl enable failed: {out}")
        steps.append(f"enabled {name}: it is restarted if it stops")
        rc, out = _run("loginctl", "enable-linger", os.environ.get("USER", ""))
        steps.append("lingering is on: it also starts at boot, before anyone logs in" if rc == 0
                     else f"could not enable lingering ({out}); run `sudo loginctl enable-linger $USER` so it starts at boot")
    return steps


def unload(role, kind, path):
    if kind == "launchd":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{label(role)}")
    else:
        _run("systemctl", "--user", "disable", "--now", f"godview-{role}.service")
    try:
        Path(path).unlink()
    except OSError:
        pass


def answers(port=HUB_PORT):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def _wait(port, seconds=25):
    end = time.time() + seconds
    while time.time() < end:
        if answers(port):
            return True
        time.sleep(0.4)
    return False


def _service_file(role):
    import platform
    mac = platform.system() == "Darwin"
    return Path.home() / (f"Library/LaunchAgents/{label(role)}.plist" if mac else f".config/systemd/user/godview-{role}.service"), "launchd" if mac else "systemd"


def _hub_file():
    return _service_file("hub")


def _hub_args(path, kind):
    """What the hub service on this computer runs, or [] when there is none."""
    try:
        if kind == "launchd":
            return [str(x) for x in plistlib.loads(path.read_bytes()).get("ProgramArguments") or []]
        line = next((x for x in path.read_text().splitlines() if x.startswith("ExecStart=")), "ExecStart=")
        return shlex.split(line[len("ExecStart="):])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return []


def our_hub(here=None):
    """The port of the hub service that runs this copy of godView, or None. One made by hand, or from another copy, is never touched."""
    args = _hub_args(*_hub_file())
    if os.path.join(here or os.path.dirname(os.path.realpath(__file__)), "server.py") not in args:
        return None
    try:
        return int(args[args.index("--port") + 1])
    except (ValueError, IndexError):
        return HUB_PORT


def hub_args():
    return _hub_args(*_hub_file())


def beacon_file():
    return _service_file("beacon")[0]


def our_beacon(here=None):
    """This computer's reporter runs this copy of godView."""
    args = _hub_args(*_service_file("beacon"))
    return os.path.join(here or os.path.dirname(os.path.realpath(__file__)), "godctl") in args and "beacon" in args


def _again(role, kind):
    return _run("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label(role)}") if kind == "launchd" else _run("systemctl", "--user", "restart", f"godview-{role}.service")


def restart_beacon(here=None):
    """After an update: the reporter runs the new code. None when it isn't ours."""
    return _again("beacon", _service_file("beacon")[1])[0] == 0 if our_beacon(here) else None


def leave():
    """Undo `godctl join`: the reporter it made stops, and its key goes. One set up by hand has another key file, and stays."""
    key = Path.home() / ".config" / "godview" / "joined.key"
    path, kind = _service_file("beacon")
    if not key.exists():
        return False
    if our_beacon() and str(key) in path.read_text(errors="replace"):
        unload("beacon", kind, str(path))
    key.unlink()
    return True


def restart_hub(here=None):
    """After an update: the hub runs the new code. True when it answers again, None when there is no hub service of ours."""
    port = our_hub(here)
    if port is None:
        return None
    rc, _ = _again("hub", _hub_file()[1])
    time.sleep(1)
    return rc == 0 and _wait(port)


def install_hub(*, port=None, bind=None, auth=False, uninstall=False, print_only=False, here=None):
    """Keep the hub running: now, at every login (macOS) or boot (Linux), and again if it stops."""
    import platform
    if platform.system() not in ("Darwin", "Linux"):
        raise RuntimeError("automatic start is supported on macOS and Linux")
    here = here or os.path.dirname(os.path.realpath(__file__))
    path, kind = _hub_file()
    ours, port = our_hub(here), int(port or HUB_PORT)
    if path.exists() and ours is None and not print_only:
        raise RuntimeError(f"{path} starts another hub, not this copy of godView. Remove it yourself first if you don't want it any more")
    if uninstall:
        if ours is None:
            return {"ok": True, "removed": None}
        unload("hub", kind, str(path))
        return {"ok": True, "removed": str(path)}
    import auth as passwords
    import godclient
    problem = passwords.check_bind(bind or "127.0.0.1", auth, passwords.load_record() is not None)
    if problem:
        raise ValueError(problem)
    if ours is None and answers(port) and not print_only:
        raise RuntimeError(f"something already answers on port {port}: a hub in another window? Stop it there (ctrl+c), then run this again")
    _, text, _ = render("hub", system=platform.system(), home=str(Path.home()), python=sys.executable, here=here, url="", key_file="", port=port, bind=bind, auth=auth,
                        path=os.environ.get("PATH"), data=str(godclient.data_dir()), installed=bool(os.environ.get("GODVIEW_INSTALLED")))
    out = {"ok": True, "file": str(path)}
    if print_only:
        return {**out, "text": text.decode() if isinstance(text, bytes) else text}
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "launchd":
        (Path.home() / "Library/Logs").mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    try:
        out["steps"] = load(str(path), "hub", kind)
        if kind == "systemd" and ours is not None:                  # `enable --now` leaves one that runs already as it was
            _run("systemctl", "--user", "restart", "godview-hub.service")
    except RuntimeError as e:
        unload("hub", kind, str(path))
        raise RuntimeError(f"{e}. This computer can't keep the hub running by itself. Run godview-hub in another window and leave it open") from None
    if not _wait(port):
        log = "~/Library/Logs/godview-hub.log" if kind == "launchd" else "journalctl --user -u godview-hub"
        raise RuntimeError(f"the hub was started but doesn't answer on port {port}. See {log}")
    out["open"] = f"http://127.0.0.1:{port}/godview"
    return out


def _herdr_file():
    f = _hub_file()[0]
    return (f.with_name(f"{label('herdr-server')}.plist"), "launchd") if f.suffix == ".plist" else (f.with_name("herdr-server.service"), "systemd")


def keep_herdr(herdr, running):
    """Keep herdr's server running without a window, from every login or boot. One that runs now is never stopped: its agents live in it.
    Returns what was done, in words."""
    import platform
    path, kind = _herdr_file()
    if path.exists():
        return "herdr already starts by itself"
    path_env = os.pathsep.join(p for p in dict.fromkeys([os.path.dirname(herdr), *os.environ.get("PATH", "").split(":")]) if p.startswith("/"))
    env = {"PATH": path_env, "SHELL": os.environ.get("SHELL") or "/bin/sh", "LANG": os.environ.get("LANG") or "en_US.UTF-8", "GODVIEW_SETUP": "1"}
    path.parent.mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin":
        log = f"{Path.home()}/Library/Logs/herdr-server.log"
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps({"Label": label("herdr-server"), "ProgramArguments": [herdr, "server"], "WorkingDirectory": str(Path.home()), "EnvironmentVariables": env,
                                         "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 15, "StandardOutPath": log, "StandardErrorPath": log}))
        rc, out = (0, "") if running else _run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(path))
    else:
        path.write_text("\n".join(["[Unit]", "Description=herdr server (runs the coding agents)", "", "[Service]", f"WorkingDirectory={_systemd(Path.home())}",
                                   *[f"Environment={shlex.quote(_systemd(k + '=' + v))}" for k, v in env.items()],
                                   f"ExecStart={shlex.join([_systemd(herdr), 'server'])}", "Restart=always", "RestartSec=10", "",
                                   "[Install]", "WantedBy=default.target", ""]))
        _run("systemctl", "--user", "daemon-reload")
        rc, out = _run("systemctl", "--user", "enable", *([] if running else ["--now"]), path.name)
        _run("loginctl", "enable-linger", os.environ.get("USER", ""))
    if rc != 0:
        path.unlink()
        raise RuntimeError(f"herdr can't be kept running on this computer ({out}). Type  herdr  in a window and leave it open")
    return "herdr runs now and starts by itself from the next login" if running else "herdr runs, and starts by itself"


def forget_herdr():
    """No longer start herdr by itself. The one that runs is left alone, with its agents."""
    path, kind = _herdr_file()
    if not path.exists() or "GODVIEW_SETUP" not in path.read_text(errors="replace"):
        return False
    if kind == "systemd":
        _run("systemctl", "--user", "disable", path.name)
    path.unlink()
    return True


def install(role, *, url, key_file, here=None, print_only=False, uninstall=False, **opts):
    import platform
    system = platform.system()
    if system not in ("Darwin", "Linux"):
        raise RuntimeError("automatic start is supported on macOS and Linux")
    here = here or os.path.dirname(os.path.realpath(__file__))
    key_file = os.path.abspath(os.path.expanduser(key_file)) if key_file else ""
    path, text, kind = render(role, system=system, home=str(Path.home()), python=sys.executable, here=here, url=url, key_file=key_file, **opts)
    if uninstall:
        unload(role, kind, path)
        return {"ok": True, "removed": path}
    if role != "tunnel":
        if not url or not key_file:
            raise ValueError("--hub URL and --key-file PATH are required (the hub address, and the file holding this computer's key)")
        if not os.path.isfile(key_file):
            raise ValueError(f"key file not found: {key_file}")
    out = {"ok": True, "file": path}
    if print_only:
        out["text"] = text.decode() if isinstance(text, bytes) else text
        return out
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if role == "tunnel":
        dest = Path.home() / ".local" / "share" / "godview" / "godview-tunnel"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((Path(here) / "godview-tunnel").read_bytes())
        dest.chmod(0o755)
    Path(path).write_bytes(text if isinstance(text, bytes) else text.encode())
    if system == "Darwin":
        Path(f"{Path.home()}/Library/Logs").mkdir(parents=True, exist_ok=True)
    out["steps"] = load(path, role, kind)
    if role != "tunnel" and oct(os.stat(key_file).st_mode & 0o077) != "0o0":
        out["warning"] = f"{key_file} is readable by other users; run chmod 600 on it"
    return out

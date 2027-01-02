"""Get God View running on one computer. Standard library only.

`godctl init` creates the keys, changes nothing else and starts nothing. `godctl setup` asks one question and then does the rest: herdr, the hub, and
a few lines in the shell's own file so that agents typed in any terminal start inside herdr, where God View sees them. `--undo` takes it back."""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import godclient
import herdr_cli


def command(name):
    """How to run one of God View's programs here: its installed command, or the file beside this one."""
    if os.environ.get("GODVIEW_INSTALLED"):
        return name
    here = Path(__file__).resolve().parent
    return {"godview-hub": f"python3 '{here / 'server.py'}'"}.get(name, f"'{here / name}'")


def checks(which=shutil.which, version=sys.version_info):
    """[(ok, required, text)]"""
    return [(tuple(version[:2]) >= (3, 9), True, "Python 3.9 or newer"),
            (bool(which("git")), True, "git"),
            (bool(which("herdr")), False, "herdr (https://herdr.dev), which runs the agents"),
            (any(which(t) for t in ("claude", "codex", "opencode")), False, "at least one agent: claude, codex or opencode"),
            (bool(which("tailscale")), False, "Tailscale or another private network, only needed for more than one computer")]


HERDR = "curl -fsSL https://herdr.dev/install.sh | sh"


ENDING = "Then start an agent, such as claude, and type gv."
KNOWN = shutil.which("gv") is not None                     # whether the window this was started from finds gv already; steps() widens the PATH later
NO_PASSWORD = "The hub starts with no password: any program or user on this computer can control your agents through it."


def run(port=8787, out=print, which=shutil.which):
    rows = checks(which)
    for ok, required, text in rows:
        out(f"  {'ok     ' if ok else 'MISSING' if required else 'not yet'}  {text}")
    if any(required and not ok for ok, required, _ in rows):
        out("\nInstall what is missing, then run this again.")
        return 1
    import server
    problem = server.data_problem()
    if problem:
        out("\n" + problem)
        return 1
    server.load_agent_key()
    ctl, gv = command("godctl"), command("gv")
    out(f"Keys are in {godclient.data_dir()} (agent.key and brain.key stay here; never share them).")
    if os.environ.get("GODVIEW_INSTALLED"):
        out("What to do now:")
        if port == 8787:
            out(f"  1. {ctl} setup")
        else:
            out(f"  1. {ctl} install hub --port {port}")
        out("  2. open a new terminal and start an agent")
        out(f"  3. {gv}   \u00b7  http://127.0.0.1:{port}/godview")
        out(NO_PASSWORD)
        out(f"To take it back:  {ctl} setup --undo  \u00b7  Never open the hub to the internet  \u00b7  Update later:  godctl update")
    else:
        out(f"Start the hub:  {ctl} install hub --port {port}  \u00b7  http://127.0.0.1:{port}/godview")
        out(NO_PASSWORD)
        out(f"To add another computer:  {ctl} add  \u00b7  To take it back:  {ctl} setup --undo")
        out("Never open the hub to the internet.")
        ending(out)
    return 0


# ---------- godctl setup

MARK, END = "# >>> godview >>>", "# <<< godview <<<"
BLOCK = re.compile(r"(?:(?<=\n)\n)?" + re.escape(MARK) + r".*?" + re.escape(END) + r"\n?", re.S)      # with the empty line put before it


def ending(out=print, system=sys.platform):
    """What to do now. The window that ran the installer can't be changed from here: it finds neither gv nor the agents' add-on yet."""
    file, name = shell_file(system=system)
    if not KNOWN:
        out("")
        if file:
            out("One last step: this window doesn't know gv yet.")
            out(f"Open a new terminal window, or type this here:  exec {name}{' -l' if name == 'bash' and system == 'darwin' else ''}")
        else:
            out(f"One last step: put {os.environ.get('GODVIEW_BIN') or Path.home() / '.local' / 'bin'} on your PATH ({name} isn't set up by God View), then open a new terminal window.")
    out(ENDING)


def shell_file(home=None, shell=None, system=sys.platform):
    """(the file this person's shell reads for every new window, "zsh" | "bash"), or (None, name) for a shell the add-on isn't made for."""
    home, name = Path(home or Path.home()), os.path.basename(shell or os.environ.get("SHELL") or "")
    if name == "zsh":
        return Path(os.environ.get("ZDOTDIR") or home) / ".zshrc", name
    if name == "bash":
        login = next((home / f for f in (".bash_profile", ".bash_login", ".profile") if (home / f).exists()), home / ".bash_profile")
        return (login if system == "darwin" else home / ".bashrc"), name                  # a Mac's terminal opens login shells, which don't read .bashrc
    return None, name or "unknown"


def _write_shell(file, text):
    """Replace a shell rc file in one step, keeping its mode and writing through a link if it is one."""
    target = Path(os.path.realpath(file))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = os.stat(target).st_mode & 0o7777
    except OSError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_to_shell(file, name, bindir, here):
    """The commands on the PATH, and agents that start inside herdr. False when nothing had to change."""
    file = Path(file)
    old = file.read_text(encoding="utf-8", errors="surrogateescape") if file.exists() else ""
    clean = BLOCK.sub("", old)
    addon = Path(here) / "deploy" / f"herdr-auto.{name}"
    lines = [MARK, "# made by `godctl setup`; `godctl setup --undo` takes it out", f'export PATH="{bindir}:$PATH"']
    if "herdr-auto" not in clean:                                                         # set up by hand before: once is enough
        lines.append(f'[ -f "{addon}" ] && . "{addon}"')
    new = clean + ("" if not clean or clean.endswith("\n") else "\n") + ("\n" if clean.strip() else "") + "\n".join([*lines, END]) + "\n"
    if new == old:
        return False
    _write_shell(file, new)                                                               # through a link, if that is what it is
    return True


def remove_from_shell(file):
    if file is None or not Path(file).exists():
        return False
    old = Path(file).read_text(encoding="utf-8", errors="surrogateescape")
    if MARK not in old:
        return False
    _write_shell(file, BLOCK.sub("", old))
    return True


def herdr_runs():
    try:
        p = herdr_cli.run("status", "server", timeout=10)
        return "status: running" in p.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def get_herdr():
    """herdr's own installer, as its site gives it."""
    subprocess.run(["sh", "-c", HERDR], stdin=subprocess.DEVNULL, timeout=600)
    return shutil.which("herdr")


def setup(yes=False, undo=False, ask=input, out=print, machine=None, watch=False):
    """One question, then everything a computer needs."""
    import service
    if undo:
        home, file = Path.home(), shell_file()[0]
        tilde = lambda p: str(p).replace(str(home), "~", 1)
        try:
            gone = service.install_hub(uninstall=True)["removed"]
        except RuntimeError as e:
            gone = out(f"  left    {e}")
        import asks
        import doctor
        try:
            asks.turn(None)
        except (RuntimeError, OSError) as e:
            out(f"  left    {e}")
        doctor.undo(out=out)
        for done, text in ((gone, "the hub stopped, and no longer starts by itself"), (service.leave(), "this computer no longer reports to a hub"),
                           (service.forget_herdr(), "herdr no longer starts by itself (it runs on for now, with your agents)"),
                           (remove_from_shell(file), f"the lines in {tilde(file)} are gone")):
            if done:
                out(f"  undone  {text}")
        return 0

    if not yes and service.our_hub() is None and not service.answers() and not service.beacon_file().exists():
        import joining
        hubs = joining.find_hubs()                                                        # God View on another computer of this person: join that one
        if any(can for *_, can in hubs):
            rc = joining.join(machine=machine, watch=watch, ask=ask, out=out, hubs=hubs)
            if rc is not None:
                return rc

    def hub():
        if service.our_hub() is None and service.answers():
            return "hub (already running)"
        return f"hub at {service.install_hub()['open']}"
    later = "godctl setup" if shutil.which("godctl") else f"{shlex.quote(str(Path(os.environ.get('GODVIEW_BIN') or Path.home() / '.local' / 'bin') / 'godctl'))} setup"
    rc = steps("the hub, starting now and at every login, like herdr", hub, head=["Set up this computer:"], yes=yes, ask=ask, out=out, later=later, password_warning=service.our_hub() is None)
    if rc is not None:
        import joining
        if not yes and rc == 0 and service.our_hub() is not None and joining.tailscale_ip():
            try:
                if ask("Use this from your other computers and your phone too, over Tailscale? It asks you to choose a password. [y/N] ").strip().lower() in ("y", "yes"):
                    where = joining.open_hub(out=out)
                    if where:
                        out(f"Open at http://{where}/godview")
            except (EOFError, KeyboardInterrupt):
                pass
        ending(out)
    return 1 if rc is None else rc


def steps(what, keep, head, first=None, yes=False, ask=input, out=print, later="godctl setup", password_warning=False):
    """What a hub's computer and one that joins it have in common: herdr, its add-ons, `keep` (the hub or the reporter), and the shell's file.
    `first` comes after the question and before anything else: when it raises, nothing was changed. After that each step stands alone: one that fails
    is said, and the rest still happens. Returns how it went (0 or 1), or None when nothing was changed."""
    import service
    here, home = Path(__file__).resolve().parent, Path.home()
    bindir = Path(os.environ.get("GODVIEW_BIN") or home / ".local" / "bin")
    file, name = shell_file()
    tilde = lambda p: str(p).replace(str(home), "~", 1)
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys([str(bindir), str(home / ".local" / "bin"), *os.environ.get("PATH", "").split(os.pathsep)]))
    have = shutil.which("herdr")
    for h in head:
        out(h)
    out("  herdr, which runs your agents" + (" (already installed)" if have else " (from its own installer at https://herdr.dev)"))
    out("  add-ons for your coding tools (herdr's, and Claude Code's plan limits)")
    out(f"  {what}")
    out(f"  a few lines in {tilde(file)}, so agents you start in any terminal show up" if file else f"  (your shell, {name}, has no add-on yet: start agents inside herdr)")
    if password_warning:
        out(NO_PASSWORD)
    out("To take it back:  godctl setup --undo")
    if not yes:
        try:
            if ask("Do this now? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                out(f"Nothing was changed. Later:  {later}")
                return None
        except (EOFError, KeyboardInterrupt):
            out(f"\nNothing was changed. Later:  {later}")
            return None
    if first:
        try:
            first()
        except (OSError, RuntimeError, ValueError) as e:
            out(f"\n{e}\nNothing was changed.")
            return None
    bad = 0

    def step(f):
        nonlocal bad
        try:
            out(f"  ok      {f()}")
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            bad += 1
            out(f"  FAILED  {e}")

    def herdr():
        path = have or get_herdr()
        if not path:
            raise RuntimeError(f"herdr was not installed. Try it yourself:  {HERDR}")
        service.keep_herdr(path, herdr_runs())
        for _ in range(40):
            if herdr_runs():
                return "herdr"
            time.sleep(0.25)
        raise RuntimeError("herdr doesn't answer yet. Type  herdr  in a window to see why")

    def add_ons():
        import doctor
        said = []
        bad = doctor.fix(yes=True, quiet=True, which=shutil.which, out=said.append)
        if bad:
            why = next((x.strip() for x in said if x.strip()), "could not install them")
            raise RuntimeError(f"add-ons for your coding tools: {why}")
        return "add-ons for your coding tools"

    step(herdr)
    step(add_ons)
    step(keep)
    if file:
        step(lambda: f"lines in {tilde(file)}" if add_to_shell(file, name, bindir, here) else f"lines in {tilde(file)} (already set)")
    return 1 if bad else 0

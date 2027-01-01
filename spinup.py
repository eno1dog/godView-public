#!/usr/bin/env python3
"""Spin up OpenCode agents inside herdr, and resume earlier sessions.

  python3 spinup.py --cwd ~/proj --count 2 [--model NAME] --label proj

Creates a herdr workspace, splits it into COUNT panes, and starts a named OpenCode agent in each. With no settings they use
OpenCode's own default model. models.json (see load_config) names one provider to use instead. Providers and API keys come
from your existing ~/.config/opencode/opencode.json; this module only reads the model names from it.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

import herdr_cli

PROVIDER = ""                   # a provider in OpenCode's config; "": any of them, by full name (provider/model)
DEFAULT_MODEL = ""              # "": whatever OpenCode itself uses
LABEL = ""                      # what to call the model service on the pages
NOTE = ""                       # what it needs, shown beside it and when it can't be reached ("Connect to the VPN first.")
CHECK_URL = ""                  # asked before starting agents; any answer means the service is reachable ("": not checked)
CONFIG = os.path.expanduser("~/.config/opencode/opencode.json")
FALLBACK_MODELS = []            # the provider's models when OpenCode's config does not list them


class SpinupError(RuntimeError):
    pass


def load_config(path):
    """Read models.json: {"provider", "default_model", "label", "note", "check_url", "fallback_models"}, all optional. No file:
    OpenCode's own defaults. Raises ValueError for a mistake, so agents never start on a model you did not choose."""
    global PROVIDER, DEFAULT_MODEL, LABEL, NOTE, CHECK_URL, FALLBACK_MODELS
    try:
        with open(path) as f:
            d = json.load(f)
    except FileNotFoundError:
        d = {}
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {path}: {e}")
    words = ("provider", "default_model", "label", "note", "check_url")
    if not isinstance(d, dict) or set(d) - {*words, "fallback_models"}:
        raise ValueError(f"{path} may only hold {', '.join(words)} and fallback_models")
    fallback = d.get("fallback_models", [])
    if not all(isinstance(d.get(k, ""), str) for k in words) or not isinstance(fallback, list) or not all(isinstance(m, str) for m in fallback):
        raise ValueError(f"{path}: fallback_models must be a list of names and everything else text")
    if d.get("check_url") and not d["check_url"].startswith(("http://", "https://")):
        raise ValueError(f"{path}: check_url must start with http:// or https://")
    PROVIDER, DEFAULT_MODEL, LABEL, NOTE, CHECK_URL = (d.get(k, "").strip() for k in words)
    FALLBACK_MODELS = fallback


def models():
    """The models to choose from (names only; never reads a key): the provider's, or every provider's as provider/model."""
    try:
        with open(CONFIG) as f:
            providers = json.load(f)["provider"]
        if PROVIDER:
            return list(providers[PROVIDER]["models"])
        return [f"{p}/{m}" for p, v in providers.items() for m in (v.get("models") or {})]
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return list(FALLBACK_MODELS)


def full_model(model):
    """What `opencode -m` takes, or "" for OpenCode's own default."""
    return f"{PROVIDER}/{model}" if model and PROVIDER else model or ""


def herdr(*args):
    p = herdr_cli.run(*args, timeout=60)
    out = (p.stdout or "").strip()
    try:
        data = json.loads(out)
    except ValueError:
        data = out
    if p.returncode != 0:
        raise SpinupError(f"herdr {' '.join(args[:2])} failed: {(p.stderr or out)[:200]}")
    return data


def service_reachable(timeout=5):
    """True if the model service answers at all (any HTTP status), or there is none to check."""
    if not CHECK_URL:
        return True
    try:
        urllib.request.urlopen(CHECK_URL, timeout=timeout)
    except urllib.error.HTTPError:
        return True  # 401 etc. still means the host is reachable
    except Exception:
        return False
    return True


def slug(s):
    s = re.sub(r"[^a-z0-9_-]+", "-", s.lower()).strip("-_")
    return (s if s and s[0].isalpha() else "a" + s)[:24]


def spinup(cwd, count=1, model=None, label=None, check_service=True):
    model = model or DEFAULT_MODEL
    cwd = os.path.abspath(os.path.expanduser(cwd))
    if not os.path.isdir(cwd):
        raise SpinupError(f"not a directory: {cwd}")
    if model and model not in models():
        raise SpinupError(f"unknown model '{model}'. Available: {', '.join(models())}")
    if not 1 <= count <= 6:
        raise SpinupError("count must be 1-6")
    if check_service and not service_reachable():
        raise SpinupError(f"{urlparse(CHECK_URL).hostname} is not reachable. {NOTE}".strip())
    label = label or os.path.basename(cwd) or "opencode"
    base = slug(label)
    taken = {a["name"] for a in herdr("agent", "list")["result"].get("agents", []) if a.get("name")}

    ws = herdr("workspace", "create", "--cwd", cwd, "--label", label, "--no-focus")["result"]
    started = start_agents(ws["root_pane"]["pane_id"], cwd, count, model, base, taken)
    return {"workspace": ws["workspace"]["workspace_id"], "agents": started, "model": full_model(model) or "OpenCode's default model", "cwd": cwd}


def start_agents(root_pane, cwd, count, model, base, taken=None):
    """Tile `count` panes starting from `root_pane` and start a named OpenCode agent in each."""
    if taken is None:
        taken = {a["name"] for a in herdr("agent", "list")["result"].get("agents", []) if a.get("name")}
    panes = [root_pane]
    for i in range(1, count):  # alternate right/down so panes tile
        sp = herdr("pane", "split", panes[-1], "--direction", "right" if i % 2 else "down", "--cwd", cwd, "--no-focus")
        panes.append(sp["result"]["pane"]["pane_id"])
    started = []
    for i, pane in enumerate(panes, 1):
        name, n = f"{base}-{i}", i
        while name in taken:
            n += 1
            name = f"{base}-{n}"
        taken.add(name)
        for attempt in (1, 2):  # the new shell needs a moment before it is at a prompt
            try:
                time.sleep(1.0 if attempt == 1 else 2.5)
                herdr("agent", "start", name, "--kind", "opencode", "--pane", pane, "--timeout", "30000",
                      *(["--", "-m", full_model(model)] if model else []))
                break
            except SpinupError:
                if _started(name):                              # the first try did start it (it only timed out waiting): don't type it twice
                    break
                if attempt == 2:
                    raise
        started.append({"name": name, "pane": pane})
    return started


def _started(name):
    """True if herdr already has an agent by this name (a start that timed out may still have worked)."""
    try:
        return any(a.get("name") == name for a in herdr("agent", "list")["result"].get("agents", []))
    except (SpinupError, KeyError, TypeError):
        return False


SESSION_RE = re.compile(r"^ses_[A-Za-z0-9]{6,40}$")


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
RESUME_ARGS = {"opencode": lambda sid: ["--session", sid], "claude": lambda sid: ["--resume", sid], "codex": lambda sid: ["resume", sid],
               "agy": lambda sid: ["--conversation", sid], "pi": lambda sid: ["--session", sid],
               "copilot": lambda sid: [f"--resume={sid}"], "qwen": lambda sid: ["--resume", sid], "grok": lambda sid: ["--resume", sid],
               "kimi": lambda sid: ["--session", f"session_{sid}"]}


def resume(session_id, cwd, title=None, tool="opencode"):
    """Continue an earlier session in a new herdr workspace (`opencode --session ID`, `claude --resume ID`, `codex resume ID`). Returns {workspace, pane, name, cwd}."""
    if tool not in RESUME_ARGS:
        raise SpinupError("cannot resume sessions of that tool")
    if not (SESSION_RE if tool == "opencode" else UUID_RE).match(str(session_id)):
        raise SpinupError("not a session id")
    import otherchats
    if tool in otherchats.LOCKS and otherchats.open_now(tool, session_id) is not False:
        raise SpinupError("that chat is open in a terminal already, or God View can't tell")
    cwd = os.path.abspath(os.path.expanduser(str(cwd)))
    if not os.path.isdir(cwd):
        raise SpinupError(f"the folder no longer exists: {cwd}")
    base = slug(title or os.path.basename(cwd) or "session")
    taken = {a["name"] for a in herdr("agent", "list")["result"].get("agents", []) if a.get("name")}
    name, n = f"{base}-resumed", 1
    while name in taken:
        n += 1
        name = f"{base}-resumed{n}"
    ws = herdr("workspace", "create", "--cwd", cwd, "--label", base, "--no-focus")["result"]
    pane = ws["root_pane"]["pane_id"]
    for attempt in (1, 2):                                      # the new shell needs a moment before it is at a prompt
        try:
            time.sleep(1.0 if attempt == 1 else 2.5)
            herdr("agent", "start", name, "--kind", tool, "--pane", pane, "--timeout", "30000", "--", *RESUME_ARGS[tool](session_id))
            break
        except SpinupError:
            if _started(name):
                break
            if attempt == 2:
                raise
    return {"workspace": ws["workspace"]["workspace_id"], "pane": pane, "name": name, "cwd": cwd}


def main():
    here = os.environ.get("GODVIEW_DATA") or os.path.dirname(os.path.realpath(__file__))
    try:
        load_config(os.path.join(os.path.expanduser(here), "models.json"))
    except ValueError as e:
        sys.exit(f"error: {e}")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cwd", default=".", help="project directory (default: current)")
    ap.add_argument("--count", type=int, default=1, help="number of agents/panes, 1-6")
    ap.add_argument("--model", help=f"model to use (default: {DEFAULT_MODEL or 'OpenCode' + chr(39) + 's own'}); --list to see all")
    ap.add_argument("--label", help="workspace label (default: directory name)")
    ap.add_argument("--list", action="store_true", help="list available models and exit")
    ap.add_argument("--skip-check", action="store_true", help="do not check that the model service is reachable")
    a = ap.parse_args()
    if a.list:
        print("\n".join(models()))
        return
    try:
        r = spinup(a.cwd, a.count, a.model, a.label, check_service=not a.skip_check)
    except SpinupError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"workspace {r['workspace']} in {r['cwd']} on {r['model']}")
    for ag in r["agents"]:
        print(f"  {ag['name']}  ({ag['pane']})")


if __name__ == "__main__":
    main()

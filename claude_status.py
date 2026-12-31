#!/usr/bin/env python3
"""Claude Code's status line, so God View can show how much of the plan is used. `godctl doctor --fix` sets it up. Standard library only.

Claude Code runs this after each answer and gives it a small JSON on stdin. Its plan limits are kept in ~/.cache/gv/claude-limits.json, on this
computer. Then the status line you had before runs, with the same input. Without one, the model and how full its context is are shown.
"""
import json
import os
import subprocess
import sys
import time

WINDOWS = ("five_hour", "seven_day")


def keep(d, path, now=None):
    """Keep the limits Claude just told; a window it leaves out this time stays as it was."""
    rl = d.get("rate_limits") if isinstance(d, dict) else None
    new = {k: rl[k] for k in WINDOWS if isinstance(rl.get(k), dict)} if isinstance(rl, dict) else {}
    if not new:
        return False
    try:
        with open(path) as f:
            old = json.load(f)["rate_limits"]
        old = old if isinstance(old, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        old = {}
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({"t": int(now or time.time()), "rate_limits": {**old, **new}}, f)
    os.replace(tmp, path)
    return True


def line(d):
    model, ctx = (d.get("model") or {}).get("display_name"), (d.get("context_window") or {}).get("used_percentage")
    return " · ".join(x for x in (model, f"ctx: {round(ctx)}%" if isinstance(ctx, (int, float)) else None) if x)


def main(home=None):
    home = home or os.path.expanduser("~")
    raw = sys.stdin.read()
    try:
        d = json.loads(raw)
        d = d if isinstance(d, dict) else {}
    except ValueError:
        d = {}
    try:
        keep(d, os.path.join(home, ".cache", "gv", "claude-limits.json"))
    except (OSError, TypeError, ValueError):
        pass                                             # the line itself matters more
    try:
        with open(os.path.join(home, ".config", "godview", "doctor.json")) as f:
            was = (json.load(f).get("status_line") or {}).get("command")
    except (OSError, ValueError, AttributeError):
        was = None
    if was:
        return subprocess.run(was, shell=True, input=raw, text=True).returncode      # your own line, as Claude Code would run it
    try:
        print(line(d))
    except (AttributeError, TypeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The one place where God View starts the herdr program. Everything else asks here, so a new herdr version, or another program that does herdr's
job, is one file to change. Standard library only.

What God View uses of it: list (api snapshot), read and send (pane read, send-text, send-keys, run), start and stop (workspace, tab and pane
create, close), worktrees, names (rename) and one agent in a window (agent attach; gv starts that one itself, in the person's terminal).
"""
import subprocess

PROGRAM = "herdr"


def run(*args, timeout=15, **more):
    """Run one herdr command, without a shell. The finished process; OSError without herdr, subprocess.TimeoutExpired when it hangs."""
    return subprocess.run([PROGRAM, *args], capture_output=True, text=True, timeout=timeout, **more)

#!/usr/bin/env python3
"""Claude Code runs this when it asks for permission (see asks.py). It says nothing unless a person answered in God View, and whatever goes
wrong here, Claude Code's own question stays on the screen. Standard library only."""
import json
import os
import sys


def main():
    import asks
    mode = asks.mode()
    if not mode:
        return
    aid = asks.begin(json.loads(sys.stdin.read()), os.environ.get("HERDR_PANE_ID"))
    if not aid:
        return
    said = asks.wait(aid)
    if said and mode == "answer":
        print(asks.output(said))


if __name__ == "__main__":
    try:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        main()
    except BaseException:                                # noqa: BLE001  no answer is always a good answer
        pass
    try:
        sys.stdout.flush()
    finally:
        os._exit(0)

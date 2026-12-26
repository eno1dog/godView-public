"""The gv, godctl and godview-hub commands when God View is installed as a package (pipx install)."""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _run(name):
    os.environ.setdefault("GODVIEW_DATA", str(Path.home() / ".local" / "share" / "godview-hub"))     # never beside the installed code
    os.environ["GODVIEW_INSTALLED"] = "1"
    os.execv(sys.executable, [sys.executable, str(HERE / name), *sys.argv[1:]])


def gv():
    _run("gv")


def godctl():
    _run("godctl")


def hub():
    _run("server.py")

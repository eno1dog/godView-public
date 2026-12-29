#!/bin/sh
# A newcomer's first hour on a real, empty computer: install, keep the hub running, update, remove. Only for throwaway computers (CI):
# it uses the real home folder and the real login items.
set -eu
[ "${CI:-}" = true ] || { echo "only for a throwaway computer: set CI=true if this is one" >&2; exit 2; }
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
[ "$(uname)" = Linux ] && { export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; }
T=$(mktemp -d); PAGE=http://127.0.0.1:8787/godview
up() { for _ in $(seq 60); do curl -fsS -o /dev/null "$PAGE" 2>/dev/null && return 0; sleep 0.5; done; echo "the hub does not answer"; tail -20 "$HOME/Library/Logs/godview-hub.log" 2>/dev/null; journalctl --user -u godview-hub --no-pager 2>/dev/null | tail -20; return 1; }
hubpid() { pgrep -f "server.py --port 8787" | head -1; }

git clone -q --bare . "$T/r.git"; git -C "$T/r.git" update-ref refs/heads/main "$(git rev-parse HEAD)"; git -C "$T/r.git" symbolic-ref HEAD refs/heads/main
echo "== install"; GODVIEW_REPO="$T/r.git" sh install.sh
echo "== keep the hub running"; godctl install hub; up
echo "== it comes back when it stops"; one=$(hubpid); kill -9 "$one"; sleep 1; up; two=$(hubpid); [ -n "$two" ] && [ "$one" != "$two" ]
echo "== an update restarts it"; git clone -q "$T/r.git" "$T/w"; echo "# new" >> "$T/w/server.py"; git -C "$T/w" commit -qam "Something new"; git -C "$T/w" push -q origin HEAD:main
godctl update --check | grep -q '"behind": 1'; godctl update | tee "$T/out"; grep -q '"hub": "restarted"' "$T/out"; up; [ "$(hubpid)" != "$two" ]
echo "== the installer again"; GODVIEW_REPO="$T/r.git" sh install.sh > /dev/null; up
echo "== remove"; sh install.sh --uninstall; sleep 2; if curl -fsS -o /dev/null "$PAGE" 2>/dev/null; then echo "the hub still runs"; exit 1; fi
[ ! -e "$HOME/.godview" ] && [ ! -e "$HOME/.local/bin/gv" ]; echo "all good"

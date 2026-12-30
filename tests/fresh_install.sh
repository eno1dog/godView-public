#!/bin/sh
# A newcomer's first hour on a real, empty computer: install, keep the hub running, update, remove. Only for throwaway computers (CI):
# it uses the real home folder and the real login items.
set -eu
[ "${CI:-}" = true ] || { echo "only for a throwaway computer: set CI=true if this is one" >&2; exit 2; }
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
[ "$(uname)" = Linux ] && { export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; }
T=$(mktemp -d); PAGE=http://127.0.0.1:8787/godview
logs() { echo "== logs"; tail -30 "$HOME/Library/Logs/godview-hub.log" "$HOME/Library/Logs/herdr-server.log" 2>/dev/null; journalctl --user -u godview-hub --no-pager 2>/dev/null | tail -20; ps axo pid,etime,time,command | grep -E "server.py|herdr" | grep -v grep; date; return 1; }
up() { for _ in $(seq 60); do curl -fsS -o /dev/null "$PAGE" 2>/dev/null && return 0; sleep 0.5; done; echo "the hub does not answer"; logs; }
hubpid() { pgrep -f "server.py --port 8787" | head -1; }

git clone -q --bare . "$T/r.git"; git -C "$T/r.git" update-ref refs/heads/main "$(git rev-parse HEAD)"; git -C "$T/r.git" symbolic-ref HEAD refs/heads/main
echo "== install"; GODVIEW_REPO="$T/r.git" sh install.sh
echo "== one question sets up the rest"; unset ZDOTDIR; RC=$(python3 -c 'import sys; sys.path.insert(0, "."); import setup_here; print(setup_here.shell_file()[0] or "")'); [ -f "$RC" ] && cp "$RC" "$T/rc" || : > "$T/rc"
printf '\n' | godctl setup || logs; up; herdr status server | grep -q "status: running"; grep -q herdr-auto "$RC"
echo "== twice is the same as once"; cp "$RC" "$T/rc2"; godctl setup --yes; up; cmp "$RC" "$T/rc2"
echo "== another computer joins with one command (this one plays both)"
IP=$(python3 -c 'import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])')
python3 -c 'import sys, secrets; sys.path.insert(0, "."); import auth; auth.save_record(auth.hash_password(secrets.token_hex(12)))'      # what the question about a password does
godctl add --address "$IP" | tee "$T/add" || logs; LINE=$(grep -o -- "--join .*" "$T/add" | cut -d' ' -f2); up
printf 'n\n' | godctl join "$LINE" --machine second && exit 1; [ ! -e "$HOME/.config/godview/joined.key" ]      # no changes nothing
sh install.sh --join "$LINE" --machine second < /dev/null | tee "$T/join"; if grep -q "finish it yourself" "$T/join"; then godctl join "$LINE" --machine second --yes; fi
for _ in $(seq 60); do curl -fsS "http://127.0.0.1:8787/api/machines" | grep -q '"second"' && break; sleep 0.5; done
curl -fsS "http://127.0.0.1:8787/api/machines" | grep -q '"second"' || { tail -20 "$HOME/Library/Logs/godview-beacon.log" 2>/dev/null; journalctl --user -u godview-beacon --no-pager 2>/dev/null | tail -20; logs; }
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://$IP:8787/api/machines")" = 401 ]                              # from the network it asks for the password
if godctl join "$LINE" --machine third --yes; then echo "a code worked twice"; exit 1; fi
echo "== and without a code: it asks, a person allows the same number"
T0=$(curl -fsS "$PAGE" | grep -o 'herdr-token" content="[^"]*' | head -1 | cut -d'"' -f3); joins() { curl -fsS -H "X-Herdr-Web: $T0" ${1:+-d "$1"} http://127.0.0.1:8787/api/joins; }
godctl join "$IP" --machine asker --yes > "$T/ask" 2>&1 & asker=$!
sleep 3; joins | grep -q '"waiting": \[\]'; joins '{"op": "open"}' > /dev/null                                    # nobody is let in before the door is open
for _ in $(seq 30); do joins > "$T/joins"; grep -q '"asker"' "$T/joins" && break; sleep 0.5; done
N=$(python3 -c 'import json, sys; a = json.load(open(sys.argv[1]))["waiting"][0]; print(json.dumps({"op": "allow", "id": a["id"], "number": a["number"]}))' "$T/joins")
joins "$N" > /dev/null; wait $asker || { cat "$T/ask"; logs; }; grep -q "Number:" "$T/ask"
for _ in $(seq 60); do curl -fsS "http://127.0.0.1:8787/api/machines" | grep -q '"asker"' && break; sleep 0.5; done; curl -fsS "http://127.0.0.1:8787/api/machines" | grep -q '"asker"'
echo "== it comes back when it stops"; one=$(hubpid); kill -9 "$one"; sleep 1; up; two=$(hubpid); [ -n "$two" ] && [ "$one" != "$two" ]
echo "== an update restarts it"; git clone -q "$T/r.git" "$T/w"; echo "# new" >> "$T/w/server.py"; git -C "$T/w" commit -qam "Something new"; git -C "$T/w" push -q origin HEAD:main
godctl update --check | grep -q '"behind": 1'; godctl update | tee "$T/out"; grep -q '"hub": "restarted"' "$T/out"; up; [ "$(hubpid)" != "$two" ]
echo "== the installer again"; GODVIEW_REPO="$T/r.git" sh install.sh > /dev/null; up
echo "== remove"; sh install.sh --uninstall; sleep 2; if curl -fsS -o /dev/null "$PAGE" 2>/dev/null; then echo "the hub still runs"; exit 1; fi
[ "$(cat "$RC")" = "$(cat "$T/rc")" ]; herdr status server | grep -q "status: running"      # their file is as it was, and their agents run on
if [ -e "$HOME/.config/godview/joined.key" ] || pgrep -f "godctl beacon" > /dev/null; then echo "the reporter is still there"; exit 1; fi
[ ! -e "$HOME/.godview" ] && [ ! -e "$HOME/.local/bin/gv" ]; echo "all good"

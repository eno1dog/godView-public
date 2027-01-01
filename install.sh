#!/bin/sh
# Install godView for your own user, or update it. Nothing here needs sudo and nothing is written outside your home folder.
#
#   sh install.sh               install (or update) in ~/.godview and put gv, godctl and godview-hub in ~/.local/bin
#                               with God View on another computer of yours it finds that one, and asks to join it
#   sh install.sh --no-setup    the same without the question at the end (godctl setup asks it later)
#   sh install.sh --join CODE   the same, and join the hub on another computer (`godctl add` there prints the whole line);
#                               --watch: it may only look at this one; --machine NAME: what to call it
#   sh install.sh --dry-run     say what it would do and change nothing
#   sh install.sh --uninstall   remove the commands and the code (your keys and history in ~/.local/share/godview-hub stay)
#
# Settings by environment variable: GODVIEW_REPO (where to get the code), GODVIEW_HOME (default ~/.godview),
# GODVIEW_BIN (default ~/.local/bin), GODVIEW_BRANCH (default: the repository's own).
# Read this file before you run it; it is short on purpose.
set -eu

REPO="${GODVIEW_REPO:-}"
DIR="${GODVIEW_HOME:-$HOME/.godview}"
BIN="${GODVIEW_BIN:-$HOME/.local/bin}"
BRANCH="${GODVIEW_BRANCH:-}"
DRY=0; UNINSTALL=0; SETUP=1; JOIN=""; WATCH=""; NAME=""
while [ $# -gt 0 ]; do
  a="$1"; shift
  case "$a" in
    --join) JOIN="${1:-}"; [ -n "$JOIN" ] || { echo "--join needs the code that godctl add printed on the hub's computer" >&2; exit 2; }; shift ;;
    --watch) WATCH=1 ;;
    --machine) NAME="${1:-}"; [ -n "$NAME" ] || { echo "--machine needs a name" >&2; exit 2; }; shift ;;
    --dry-run) DRY=1 ;;
    --no-setup) SETUP=0 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (try --help)" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
do_() { if [ "$DRY" = 1 ]; then say "  would run: $*"; else "$@"; fi; }
is_godview() { [ -f "$DIR/server.py" ] && [ -f "$DIR/godctl" ] && [ -f "$DIR/install.sh" ]; }

if [ "$UNINSTALL" = 1 ]; then
  if [ -e "$DIR" ] && ! is_godview; then say "$DIR exists and is not a godView copy; not touching it (set GODVIEW_HOME)." >&2; exit 1; fi
  if [ -f "$BIN/godctl" ] && grep -q "godview-installer" "$BIN/godctl" 2>/dev/null; then do_ "$BIN/godctl" setup --undo || true; fi   # the hub, the login items and the lines in your shell's file
  for c in gv godctl godview-hub; do
    if [ -f "$BIN/$c" ] && grep -q "godview-installer" "$BIN/$c" 2>/dev/null; then
      if [ "$DRY" = 1 ]; then say "  would remove $BIN/$c"; else rm -f "$BIN/$c"; say "removed $BIN/$c"; fi
    fi
  done
  if [ -d "$DIR/.git" ] && is_godview; then
    if [ "$DRY" = 1 ]; then say "  would remove $DIR"; else rm -rf "$DIR"; say "removed $DIR"; fi
  fi
  say "Your keys and history are in ~/.local/share/godview-hub; delete that folder too if you want them gone."
  exit 0
fi

# 1. what is needed
need=0
if ! command -v git >/dev/null 2>&1; then say "git is missing. Install it (macOS: xcode-select --install; Debian/Ubuntu: sudo apt install git)."; need=1; fi
PY=""
for p in python3 python; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then say "Python 3.9 or newer is missing. Install it (macOS: brew install python; Debian/Ubuntu: sudo apt install python3)."; need=1; fi
[ "$need" = 0 ] || exit 1

# 2. where the code comes from: this folder if it is a checkout, else GODVIEW_REPO
if [ -z "$REPO" ] && [ -f "$0" ] && git -C "$(dirname "$0")" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  REPO="$(git -C "$(dirname "$0")" config --get remote.origin.url || true)"
fi
if [ ! -d "$DIR/.git" ] && [ -z "$REPO" ]; then
  say "Don't know where to get godView from. Set GODVIEW_REPO to its git address, or run this from a clone of it." >&2; exit 1
fi

# 3. the code
if [ -d "$DIR/.git" ]; then
  if ! is_godview; then say "$DIR exists and is not a godView copy; move it away or set GODVIEW_HOME." >&2; exit 1; fi
  SETUP=0
  say "Updating $DIR"
  do_ git -C "$DIR" pull --ff-only --quiet || { say "Could not fast-forward $DIR (you have changes there?). Fix that, then run this again." >&2; exit 1; }
  if ! do_ "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import service; service.restart_hub(); service.restart_beacon()' "$DIR"; then
    say "Could not restart the running hub; it will use the new code the next time it starts." >&2
  fi
else
  [ -e "$DIR" ] && { say "$DIR exists and is not a godView copy; move it away or set GODVIEW_HOME." >&2; exit 1; }
  say "Fetching godView into $DIR"
  if [ -n "$BRANCH" ]; then do_ git clone --quiet --branch "$BRANCH" "$REPO" "$DIR"; else do_ git clone --quiet "$REPO" "$DIR"; fi
fi

# 4. the commands. Each is a tiny launcher that keeps your keys and history outside the code, so updating never touches them.
do_ mkdir -p "$BIN"
for pair in "gv:gv" "godctl:godctl" "godview-hub:hub"; do
  name="${pair%%:*}"; fn="${pair##*:}"
  if [ "$DRY" = 1 ]; then say "  would write $BIN/$name"; continue; fi
  "$PY" - "$BIN/$name" "$DIR" "$PY" "$fn" <<'LAUNCHPY'
import shlex, sys
path, d, py, fn = sys.argv[1:5]
code = "import sys; sys.path.insert(0, sys.argv.pop(1)); import launch; launch.%s()" % fn
with open(path, "w", encoding="utf-8") as f:
    f.write("#!/bin/sh\n# godview-installer: made by install.sh, safe to delete\n"
            "exec %s -c %s %s \"$@\"\n" % (shlex.quote(py), shlex.quote(code), shlex.quote(d)))
LAUNCHPY
  chmod +x "$BIN/$name"
done

# 5. join the hub on another computer, if that is what was asked
if [ -n "$JOIN" ]; then
  set -- join "$JOIN"
  if [ -n "$WATCH" ]; then set -- "$@" --watch; fi
  if [ -n "$NAME" ]; then set -- "$@" --machine "$NAME"; fi
  quoted=$("$PY" -c 'import shlex,sys; print(shlex.join(sys.argv[1:]))' "$BIN/godctl" "$@")
  if [ "$DRY" = 1 ]; then say "  would run: $quoted"; exit 0; fi
  if (exec </dev/tty) 2>/dev/null; then GODVIEW_BIN="$BIN" "$BIN/godctl" "$@" </dev/tty; exit $?; fi
  say "God View is installed. There is no terminal to ask in, so finish it yourself:  $quoted --yes"; exit 0
fi

# 6. set this computer up, after one question (it shows what it will do). With curl | sh the question comes from the terminal itself.
if [ "$DRY" = 0 ] && [ "$SETUP" = 1 ] && [ -t 1 ] && (exec </dev/tty) 2>/dev/null; then
  GODVIEW_BIN="$BIN" "$BIN/godctl" setup ${WATCH:+--watch} ${NAME:+--machine "$NAME"} </dev/tty && exit 0
  say ""
fi

# 7. keys and a check of what is installed (changes nothing else, starts nothing)
if [ "$DRY" = 0 ]; then
  GODVIEW_DATA="${GODVIEW_DATA:-$HOME/.local/share/godview-hub}" GODVIEW_INSTALLED=1 "$PY" "$DIR/godctl" init || true
fi

say ""
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) case "${SHELL:-}" in *zsh) rc="~/.zshrc" ;; *bash) rc="~/.bashrc" ;; *) rc="~/.profile" ;; esac
     say "FIRST: your terminal doesn't look in $BIN yet. Run this, then open a new terminal window:"
     say "  echo 'export PATH=\"$BIN:\$PATH\"' >> $rc"; say "" ;;
esac
say "Update later with:  godctl update     (or run this installer again)"

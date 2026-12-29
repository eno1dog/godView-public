# herdr-auto (bash version of herdr-auto.zsh, for the Linux machines).
# claude / codex / opencode typed in any plain shell start inside herdr (a new workspace in that folder), so God View
# and the desk can always see and drive them, and this terminal shows just that one session (`herdr terminal attach`).
# Not plain `herdr`: herdr has one shared view, so a second full window is a mirror and a new agent flips them all.
# Closing this terminal (or an ssh drop) leaves the agent running; when it exits, its workspace closes.
# Inside herdr (HERDR_ENV=1) nothing changes. Skip it once: GV_PLAIN=1 claude ... or `command claude`.
# Over SSH herdr is not opened on its own; only the agent commands are routed.
[[ $- == *i* ]] || return 0

_gv_herdr_ok() { command -v herdr >/dev/null && herdr status server 2>/dev/null | grep -q 'status: running'; }

_gv_in_herdr() {
  local cmd=$1; shift
  if [[ -n $HERDR_ENV || -n $GV_PLAIN || ! -t 0 || ! -t 1 ]] || ! _gv_herdr_ok; then
    command "$cmd" "$@"; return
  fi
  local out pane term q=""
  out=$(herdr workspace create --cwd "$PWD" --label "${PWD##*/}" 2>/dev/null)        # not --focus: leave every herdr window alone
  pane=$(printf '%s' "$out" | grep -o '"pane_id":"[^"]*"' | head -1 | cut -d'"' -f4)
  term=$(printf '%s' "$out" | grep -o '"terminal_id":"[^"]*"' | head -1 | cut -d'"' -f4)
  if [[ -z $pane || -z $term ]]; then command "$cmd" "$@"; return; fi
  (( $# )) && printf -v q ' %q' "$@"
  # when the agent ends, its last screen stays until Return (or 10 min), so an answer like "No, exit" or "Update now" is visible
  herdr pane run "$pane" "clear; $cmd$q; echo; printf '[$cmd ended · press Return to close]'; read -r -t 600; exit" >/dev/null 2>&1
  printf '\033[90mstarted in herdr (%s) · closing this terminal keeps it running · see all: God View, the desk, or herdr\033[0m\n' "${PWD##*/}"
  printf '\033]0;%s: %s · %s\007' "$(hostname -s)" "$cmd" "${PWD##*/}"   # attach passes no titles through; name the tab (tabnamer reads it)
  herdr terminal attach "$term"
  printf '\033[90m(that herdr line just means the session ended or this tab let go of it · this tab is a plain shell again)\033[0m\n'
}
# `function name`, not `name()`: with an alias of that name, the second is an error in every new window
function claude { _gv_in_herdr claude "$@"; }
function codex { _gv_in_herdr codex "$@"; }
function opencode { _gv_in_herdr opencode "$@"; }

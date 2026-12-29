# herdr-auto: never think about herdr again.
#  Terminal opens as a plain shell (herdr is never opened on its own).
#  claude / codex / opencode typed in any plain shell start inside herdr (a new workspace in that folder), so God
#     View and the desk can always see and drive them, and THIS tab shows just that one session
#     (`herdr terminal attach`): no herdr chrome, and no other window changes.
#  Why not plain `herdr`: herdr has one shared view per computer, so every full herdr window shows the same
#     focused workspace; a second one is only a mirror, and a new agent would flip them all.
#  Closing this tab leaves the agent running in herdr (God View, the desk, or `herdr` to see them all).
#  When the agent exits, its herdr workspace closes and this tab is a plain shell again.
# Inside herdr (HERDR_ENV=1) nothing changes. Skip it once: GV_PLAIN=1 claude ... or `command claude`.
# Turn it off: export GV_PLAIN=1 in ~/.zshrc, or delete the source line there.
[[ -o interactive ]] || return 0

_gv_herdr_ok() { command -v herdr >/dev/null && herdr status server 2>/dev/null | grep -q 'status: running'; }

_gv_in_herdr() {
  local cmd=$1; shift
  if [[ -n $HERDR_ENV || -n $GV_PLAIN || ! -t 0 || ! -t 1 ]] || ! _gv_herdr_ok; then
    command "$cmd" "$@"; return
  fi
  local out pane term
  out=$(herdr workspace create --cwd "$PWD" --label "${PWD:t}" 2>/dev/null)          # not --focus: leave every herdr window alone
  pane=$(print -r -- "$out" | grep -o '"pane_id":"[^"]*"' | head -1 | cut -d'"' -f4)
  term=$(print -r -- "$out" | grep -o '"terminal_id":"[^"]*"' | head -1 | cut -d'"' -f4)
  if [[ -z $pane || -z $term ]]; then command "$cmd" "$@"; return; fi
  # when the agent ends, its last screen stays until Return (or 10 min), so an answer like "No, exit" or "Update now" is visible
  herdr pane run "$pane" "clear; $cmd ${(j: :)${(q)@}}; print; print -n -- '[$cmd ended · press Return to close]'; read -r -t 600; exit" >/dev/null 2>&1
  print -P "%F{8}started in herdr (${PWD:t}) · closing this tab keeps it running · see all: God View, the desk, or herdr%f"
  print -n -- "\e]0;${HOST%%.*}: $cmd · ${PWD:t}\a"            # attach passes no titles through; name the tab (tabnamer reads it)
  herdr terminal attach "$term"
  print -P "%F{8}(that herdr line just means the session ended or this tab let go of it · this tab is a plain shell again)%f"
}
# `function name`, not `name()`: with an alias of that name, the second is an error in every new window
function claude { _gv_in_herdr claude "$@"; }
function codex { _gv_in_herdr codex "$@"; }
function opencode { _gv_in_herdr opencode "$@"; }

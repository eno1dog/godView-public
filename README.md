# godView

**One screen for every coding agent on every machine.**

godView watches every Claude Code, Codex and OpenCode session running across a handful of computers (a laptop, a Mac Studio, a home server, a GPU box behind a VPN). It shows what each one is doing and which ones need you, and it lets you answer, message, start, stop and review them without hunting for the right terminal.

It has three faces on one hub:

- **gv**: a terminal dashboard (curses) with a live ASCII globe of your machines.
- **God View**: a web page (`/godview`) that works on any device on your tailnet, including a phone.
- **godctl**: a JSON command line, so AI managers can do everything a human can (and less, by design).


---

## Why

Running five agents on three machines turns into tab archaeology:
- Which one is waiting on a permission prompt?
- Which one finished an hour ago?
- What did that one change?

Most tools in this space manage agents on one machine, or for one vendor. godView is built for the mixed case: several machines, several agent CLIs, local models next to hosted ones, and you as the only human.

## What it does

**See everything**
- Every session on every machine in one list, needs-you first, with its status, machine, age and context-window use.
- A preview of the highlighted session read from its chat: what you last asked, its latest answer (markdown cleaned up) and what it's doing now. Its project's BACKLOG and recent events below.
- Per-machine CPU / GPU / memory graphs and loaded local models. Plan limits stay out of the way: the header names one only once it passes 70%.
- `/usage` holds the numbers: plan-limit bars (Claude 5-hour and weekly, Codex), a "today" line (agents worked 4h · 6 finished · 3 needed you), a 7-day "busy by hour" heatmap, and tokens by machine and agent. A "since you left" card after a long break.
- Quiet change counts per session: `Δ3` (3 files not committed) or `✓2` (2 commits today), bright only when something changed since you last looked.

**Act on it**
- Answer permission prompts and questions from the list (`y`, `n`, `1-9`, `a`), with the full request one key away (`v`).
- Reply without opening a session: a reply box keeps its screen in view so you watch it answer (`m`).
- Open any session in place or in its own window (`Enter`, `o`), even on another machine; `⌃]` comes back.
- Start a new project (folder + git + template + agent) or a new session in an existing one, on any machine (`+`, `N`).
- `/review` (`V`) goes through finished work you haven't looked at, oldest first: what you asked, what it said, what changed, then diff, push, send back or set aside with one key.
- Isolated sessions: `N` can start an agent in its own git worktree on a `gv/` branch, so parallel agents in one project never collide; `/review` merges it into main (`M`) or shelves it (`X`).
- Resume past sessions, stop or redirect a running one, rename it everywhere, wrap it up (log progress, update BACKLOG, commit, stop) with one key (`W`).
- `/git`: diff, history, commit, fast-forward pull, push (never forced, always asks), and review / merge / set aside agent branches.
- `/usage`: tokens by machine and agent for today, 7 and 30 days, filterable (`/usage codex`, `/usage studio`, `/usage opus`).
- `/tidy expand` lays every session out in its own read-only viewer window across your monitors (you keep typing in them from gv); `/tidy up` puts them away (sessions keep running).
- Nudges: a beep and a Mac notification when something has waited 10 minutes.

**Let an AI help, safely**
- A manager API with a single lease, capability-scoped keys, an audit log and a "brain test" that plants attacks before a model is trusted.
- An optional controller that wakes a manager model (Hermes, Claude, a local Ollama model, ...) only when something needs attention.
- Everything a session prints is treated as untrusted. Nothing is approved on its own unless you set it up.


## How it fits together

```
   laptop ─────┐ beacon                                   ┌── gv (terminal, on the laptop)
   Mac Studio ─┤ beacon     ─── Tailscale ───►  hub  ◄────┼── God View (browser, any tailnet device)
   GPU box ────┘ beacon (behind a VPN)        server.py   └── godctl / manager models (JSON API)
                                              (homeserver)
```

- **herdr** runs the agents. It's an agent-aware terminal multiplexer, so sessions keep running when you disconnect. Each machine runs its own herdr server.
- A **beacon** on every machine reads herdr (plus Claude Code / Codex / OpenCode records, git and hardware) and *pushes* it to the hub. Machines open no ports. Commands for a machine (send a message, answer a prompt, start a project) are queued at the hub and collected by that machine's beacon.
- The **hub** (`server.py`, Python standard library only) merges everything, keeps history and serves the web page, the manager API and the gv API.
- **gv** talks to the hub over an ssh tunnel and attaches to sessions over ssh with a small in-process pty proxy (`gvproxy.py`).

## Quick start

Requirements: Python 3.9+ and git on every machine, [herdr](https://herdr.dev) on machines that run agents, and Tailscale (or any private network) between them.

**Try it on one computer** (no Tailscale, no password, nothing to configure):
```bash
./godctl init                        # checks what's needed, creates the keys, prints these two lines
python3 server.py                    # the hub, on 127.0.0.1 only; then open http://127.0.0.1:8787/godview
./gv                                 # the terminal dashboard, in another window
```
Or install the commands with `pipx install .` and use `godview-hub`, `gv` and `godctl`.

**Several computers:**

**1. The hub** (one always-on machine):
```bash
./godctl bundle hub                  # code only, no keys
scp godview-hub.tgz server:~ && ssh server 'tar xzf godview-hub.tgz'
python3 server.py --set-password     # once
python3 server.py --bind <tailnet-ip>
```
The first start creates `agent.key` (full manager API, stays on the hub) and `beacon.key` (report-in only, the one key you copy to other machines). `deploy/godview-hub.service` keeps it running under systemd.

**2. A beacon on every other machine:**
```bash
./godctl bundle reporter             # on the hub's copy, then copy it over with beacon.key
./godctl beacon --url http://<hub>:8787 --allow-control
./godctl install beacon              # start at login (LaunchAgent) or boot (systemd user unit)
```
Leave out `--allow-control` for a machine you only want to watch.

**3. gv on your laptop:**
```bash
ln -s "$PWD/gv" ~/.local/bin/gv
gv
```

The full walkthrough (keys, passwords, tunnels, phones) is in [DEPLOY.md](DEPLOY.md).

## gv in thirty seconds

| key | does |
|---|---|
| `↑↓` / `jk` | move |
| `Enter` / `o` | open the session here / in its own window (`⌃]` back) |
| `w` / `-` | next thing that needs you / back to the last session |
| `y` `n` `1-9` `a` `v` | answer what it's waiting on / read the whole request |
| `m` | reply without opening it |
| `space` | peek at its screen |
| `d` / `G` | what it changed / every repo with work to commit or push |
| `+` / `N` | new project / new session |
| `W` | wrap it up: log, BACKLOG, commit (no push), stop |
| `s` / `x` / `r` / `h` | stop / close / rename / hide |
| `/` | every command, session and project in one searchable list |

All of it is in the manual: [docs/gv-manual.md](docs/gv-manual.md).

## For AI managers

[MANAGER.md](MANAGER.md) is written for a model that takes over as manager: how to take the lease, read the digest, message agents, and when to call a human. `godctl` mirrors the API for shells and small models (`godctl easy` is a plain-text interface for models that struggle with JSON). Every command prints JSON and exits with a meaningful code (0 ok, 3 refused, 4 conflict, 5 auth, 6 unreachable).

```bash
godctl digest --pretty          # every agent plus an attention list
godctl send w3:p1 "run the tests again"
godctl watch                    # a JSON line whenever something needs attention
```

## Security model

- The hub listens on loopback by default; any other address requires a password. Browser sessions use a cookie; the API uses bearer keys.
- `beacon.key` can only report in and collect commands for its own machine. `agent.key` is the full manager API and never leaves the hub. Approving prompts is a separate capability.
- Machines push; nothing connects into them. A beacon without `--allow-control` is read-only.
- Text from agents' screens and transcripts is data, never instructions, for gv and for manager models. Secrets are scrubbed from logs.
- godView never pushes code by itself. `/git push` asks every time and never forces.
- Keys, passwords, history and machine lists are git-ignored (`*.key`, `*.json` state, `actions.log`).

## Repository layout

| path | what |
|---|---|
| `server.py` | the hub: API, history, web pages, command queue |
| `godview.html`, `desk.html` | the God View page and its desk mode (every session as a live terminal) |
| `beacon.py`, `godctl` | the reporter and the command line |
| `gv`, `gvtools.py`, `gvglobe.py`, `gvproxy.py` | the terminal dashboard, its helpers, the globe renderer, the pty proxy |
| `gitview.py`, `toolusage.py`, `agent_scan.py`, `opencode_scan.py`, `transcripts.py`, `agentcmds.py` | git, token usage, session discovery, transcripts and the agents' commands |
| `prompts.py`, `projects.py`, `spinup.py` | prompt detection, project creation, starting sessions |
| `controller.py`, `manager.py`, `router.py`, `loops.py` | the optional AI manager, its router and long-running loops |
| `deploy/` | systemd units and LaunchAgents |
| `docs/` | the gv manual |
| `tests/` | about 1,000 tests (`python3 -m pytest -q`) |
| `CHANGELOG.md` | what changed |

## Status

A personal tool, used every day across several machines, shared as it is. macOS and Linux; the dashboard's window features (own windows, tidy, notifications) are macOS with iTerm2 only. The code is standard-library Python with no build step, so it's meant to be read and changed.

## Credits

Built on [herdr](https://herdr.dev), the agent-aware terminal multiplexer that keeps every session alive. Agents: [Claude Code](https://claude.com/claude-code), [Codex](https://github.com/openai/codex), [OpenCode](https://opencode.ai).

## License

[Apache-2.0](LICENSE). See [SECURITY.md](SECURITY.md) before you expose a hub to anything but your own private network.

<h1 align="center">godView</h1>

<p align="center"><b>One screen for every coding agent on every machine.</b></p>

<p align="center"><b><a href="https://godviewer.com">godviewer.com</a></b> &nbsp;·&nbsp; <a href="#install">Install</a> &nbsp;·&nbsp; <a href="docs/gv-manual.md">Manual</a></p>

<p align="center">
  <a href="../../actions/workflows/tests.yml"><img src="../../actions/workflows/tests.yml/badge.svg?branch=dev" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9 or newer">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="No dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-lightgrey" alt="Apache 2.0"></a>
</p>

<p align="center"><img src="docs/images/gv.gif" width="900" alt="gv in a terminal: an agent on another computer asks to run a command, one key says yes and it carries on, then the pet dances"></p>

godView shows every coding agent session on all your computers, what each one is doing, and which ones need you. Answer, message, start and review them from your terminal, a browser or your phone. It works with Claude Code, Codex and OpenCode, and with [15 more](#which-coding-tools) in a basic way.

## Install

On a Mac or Linux, with Python 3.9+ and git:
```bash
curl -fsSL https://godviewer.com/install.sh | sh
```
It asks one question and sets up the rest. Then **open a new terminal window**, start `claude`, `codex` or `opencode` as you always do, and type `gv` in another one. Or open http://127.0.0.1:8787/godview in a browser.

Next: [more computers](#more-computers) · [your phone](#your-phone) · [what the installer does, and how to undo it](#quick-start) · pictures and a tour on [godviewer.com](https://godviewer.com)

## Three ways in, one hub

| | |
|---|---|
| **gv** | A terminal dashboard with a live ASCII globe of your machines. |
| **God View** | A web page (`/godview`) for any device on your private network, with a page made for phones (`/godview/pocket`). |
| **godctl** | A JSON command line and an MCP server, so an AI manager can do what a person can (and less, by design). |

<table><tr>
<td width="76%"><img src="docs/images/web.png" alt="The web page: a globe with a computer on each orbit, what needs you with Allow once and Reject, and every agent by computer"></td>
<td><img src="docs/images/web-phone.png" alt="The phone page: one agent waiting with Allow once, Reject and Read, then ready, working and idle ones"></td>
</tr></table>

<sub>Every picture here uses made-up projects and computers.</sub>

## What it does

**See everything**
- Every session on every machine in one list, the ones that need you first, with status, age and what changed (`Δ3` files not committed, `✓2` commits today).
- What you last asked the highlighted session, its latest answer, and what it's doing now.
- CPU, GPU and memory graphs per machine, plan limits, and tokens by machine, agent, model and project (`/usage`).
- A mark on an agent that may be stuck: the same step again and again, or one failure after another.

**Act on it**
- Answer permission prompts and questions from the list with one key, with the full request one key away.
- Allow or refuse what Claude Code's auto mode blocked, from any device, instead of finding out hours later that it stopped there.
- Reply without opening a session, or open any session in place, even on another machine.
- Start a project or a session on any machine, in its own git worktree if you like.
- `/review` walks through finished work, oldest first: what you asked, what it said, the diff, then push, send back or set aside.
- Hand a session to another agent with a note (`S`), for example when Claude reaches its plan limit.
- Queue tasks for when a session is free.

**Keep it together**
- Projects: several chats and folders under one name, across computers.
- Standing approvals for one exact request in one project. Everything else waits for you.
- 45 themes, and a pet that types while agents work and dances when you ask it to, in gv and on the web page.

**Let an AI help, safely**
- A manager API with a single lease, keys limited to what they need, an audit log, and a test that plants attacks before a model is trusted.
- An optional controller that wakes a manager model only when something needs attention.
- Nothing is approved by itself unless you set it up.

The whole list, key by key, is in the [manual](docs/gv-manual.md).

### Which coding tools

- **Fully:** Claude Code, Codex and OpenCode.
- **In a basic way** (status, screen, keys and messages), and their chats can be read and carried on: GitHub Copilot CLI, Antigravity, Qwen Code, Grok Build, Kimi and Pi.
- **In a basic way:** Gemini CLI, Cline, Kilo, Cursor Agent, Amp, Droid, Kiro, Devin and Qoder.

[agents.py](agents.py) has the list and how each one is checked.

## What godView is, and isn't

Not a harness and not an IDE: a small hub you run yourself. It shows the agents you already use, on all your computers, and lets you answer them from a terminal, a browser or a phone. There is nothing to migrate.

**It is**
- Open source (Apache-2.0), a standard-library Python program on your own computer.
- For the command-line agents you have. Claude Code, Codex and OpenCode have full support. 15 more are checked with basic support: you see their status and screen, and can message, answer and end them ([the list](#which-coding-tools)).
- One list for several computers, over Tailscale or another private network, in `gv`, on the web page (`/godview`) and on the phone page (`/godview/pocket`).

**It isn't**
- A replacement for your agent, or for T3 Code or Orca. It has no code editor, no built-in browser and no bots, and its "projects" only group chats and folders.
- A finished phone app. The iPhone and iPad app is a small private TestFlight beta; the phone page works today.
- Tested on Windows itself. It is made for macOS and Linux; on Windows only WSL could work, and that is untested too.

**What it does with your data**
- No account, no telemetry, and no godView server that your sessions go through. They stay between your computers.
- Your agents run as their own, unchanged programs, inside [herdr](https://herdr.dev), a terminal multiplexer. godView reads their screens and the chat files they already write, and types into a terminal when you answer or send something. It doesn't edit what they wrote.
- It goes online for these things only: a daily look at this repository for updates (`"check_updates": false` in `~/.config/gv/config.json` turns it off), GitHub through your own `git` and `gh` when you use those features, and alerts if you turn them on. The installer also downloads godView and herdr. Your agents talk to their own providers as always.
- App alerts can go through a small relay at godviewer.com. It is off until you turn on alerts in the app. It gets a push token, the kind of event and a made-up reference, never names, code or chats. Browser alerts go through your browser's push service.
- Setup adds herdr, its add-ons for your coding tools, a status line in Claude Code's settings (yours still shows), a few lines in your shell's startup file, and a login item. Its own files are in `~/.godview` (the code), `~/.local/share/godview-hub`, `~/.config`, `~/.cache/gv` and `~/.local/bin`. `godctl setup --undo` takes back the settings, the lines and the login items.

**Next to other tools** (from their own READMEs, 1 January 2027; they change fast)

| | Where you work | Good when |
|---|---|---|
| Claude Code by itself | its own terminal | you run one or two sessions on one computer |
| [T3 Code](https://github.com/pingdotgg/t3code), [Orca](https://github.com/stablyai/orca) | their app, which runs your agents; both have phone apps | you want one app to work in, with chats, diffs and more around the agent |
| godView | your own terminals, as before | you want to keep your setup, and see and answer every agent on every computer |

godView can sit next to the others. It only controls agents that run in herdr, so a chat started inside another app is answered there.

## Quick start

Requirements: Python 3.9+ and git on every machine, [herdr](https://herdr.dev) on machines that run agents, and Tailscale (or any private network) between them.

**On one computer** (no Tailscale, no password, nothing to configure):
```bash
curl -fsSL https://godviewer.com/install.sh | sh
```
You can read it first at the same address. It asks one question, "Do this now?", and then gets [herdr](https://herdr.dev) (which runs your agents) with herdr's own installer, adds herdr's add-ons for your coding tools and Claude Code's plan limits, keeps herdr and the hub running from every login, and adds a few lines to your shell's startup file. **Then open a new terminal window:** the one you installed from doesn't know `gv` yet. Start `claude`, `codex` or `opencode` there as you always do, and type `gv` in another one, or open http://127.0.0.1:8787/godview.

New projects go into `~/Projects`; change that in gv with `/projects folder`. If this computer is on Tailscale, it also asks whether to open the hub to your other computers and your phone, with a password.

Something not right? `godctl doctor` says in plain words what works and what fixes the rest; `godctl doctor --fix` adds what is missing after asking.

`godctl approvals watch` tries the surer way to answer Claude Code (its own hook instead of keys) without using it yet; `godctl approvals` shows how often both agreed, `on` uses it, `off` takes it back. Claude Code's question stays in the terminal all the time, and the first answer counts.

Said no, or installed earlier? `godctl setup` asks again. `godctl setup --undo` takes it all back; your keys, history and running agents stay.

**Which sessions it finds:** all of them, by itself and without a restart, also ones that ran before the hub did. Agents inside herdr you can answer, message and stop from anywhere. Claude Code, Codex and OpenCode sessions outside it are listed too, but only to look at. That is what the lines in your startup file are for: they make those three start inside herdr from any terminal (zsh and bash). `GV_PLAIN=1 claude` skips it once. An alias that points straight at a program file, like `alias claude="/some/path/claude"`, goes around it.

The installer needs only Python 3.9+ and git, writes only inside your home folder (without the setup: code in `~/.godview`; `gv`, `godctl` and `godview-hub` in `~/.local/bin`) and ends with what to do next. From a clone, `sh install.sh` does the same; `--dry-run` shows what it would do and `--uninstall` removes it. macOS and Linux; Windows only through WSL, untested.

**The hub** is what gv and the web page read from. `godctl install hub` starts it now and at every login (on Linux: at boot) without gv asking, `godctl install hub --uninstall` stops that, and `godview-hub` runs it by hand in a window.

**Updates:** gv and the hub look once a day and say when a newer version is ready. `/update` in gv or `godctl update` installs it: a fast-forward only, it never touches your changes, and a hub that `godctl install hub` keeps running starts again on the new code. Your agents keep running. `main` only gets versions that passed every test on macOS and Linux; `"check_updates": false` in `~/.config/gv/config.json` turns the daily look off. It only ever asks the git remote the copy came from (GitHub).

### More computers

Put them all on one private network first. [Tailscale](https://tailscale.com/download) is the simplest: install it on each and sign in with the same account. The hub has to be open to them: say yes when its setup asks, or type `godctl add` there once. It asks for a password, because your other computers and your phone can reach the hub from then on. Then:

1. Type `/add` in gv or on the web page (in the app: the menu, **Add a computer**). It shows the install command, and lets computers ask to join for 15 minutes.
2. Run that command on the other computer. It finds your hub, asks whether to join it, and shows a number.
3. The same number appears where you typed `/add`. Allow it, and the computer gets herdr and shows up in your list.

- The installer only looks at your own computers on Tailscale, and only you can allow one: agents have no way to. God View is on that computer already? Type `godctl join` there.
- No Tailscale, or the hub isn't found? `godctl add` also prints a line with a code in it, to paste on the other computer. The code works once, for 15 minutes.
- Either way that computer gets a key that only works under its own name. From the hub you can then start, message and answer agents there; with `godctl join --watch` the hub can only look.
- `gv` works on the other computer too, once it can `ssh` to the hub's computer without a password. The web page needs no ssh.
- `godctl setup --undo` there takes it back.

### Your phone

The phone page, `/godview/pocket`, works in any browser on your private network, once the hub is open to your other devices (see above). The iPhone and iPad app and phone push need an https address. Type `godctl phone` on the hub's computer. It asks for a password if the hub has none, opens the hub to your Tailscale network, gets the address from Tailscale, checks that it answers, and prints it. Tailscale may first want HTTPS certificates turned on, once, in its admin page; it tells you where. Only your own network can open the address, and nothing you already serve is replaced.

Best on a computer that is always on: that one should run the hub. By hand, without the installer, over a tunnel, or with your own service files: [DEPLOY.md](DEPLOY.md).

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

## Why

Running five agents on three machines turns into tab archaeology. Which one is waiting on a permission prompt? Which one finished an hour ago? What did that one change?

Most tools manage agents on one machine, or for one vendor. godView is built for the mixed case: several machines, several agent CLIs, local models next to hosted ones, and you as the only human.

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

## The iPhone and iPad app

<p align="center"><img src="docs/images/app.png" width="900" alt="The app: four chats side by side on an iPad, and the home screen on an iPhone"></p>

There is also a native app that talks to the same hub: answer from a notification, read chats and diffs, browse files, and see up to four chats at once on an iPad. It is a small private TestFlight beta, not in the App Store. The hub's side of it (`/api/app/...`) is in this repository; [DEPLOY.md](DEPLOY.md) says how its notifications work. On a phone today, use the page at `/godview/pocket`.

## For AI managers

[MANAGER.md](MANAGER.md) is written for a model that takes over as manager: how to take the lease, read the digest, message agents, and when to call a human. `godctl` mirrors the API for shells and small models (`godctl easy` is a plain-text interface for models that struggle with JSON). Every command prints JSON and exits with a meaningful code (0 ok, 3 refused, 4 conflict, 5 auth, 6 unreachable).

```bash
godctl digest --pretty
godctl send w3:p1 "run the tests again"
godctl watch
```
The first lists every agent and what needs attention; the last prints a JSON line whenever something does.

## Security model

- The hub listens on loopback by default; any other address requires a password. Browser sessions use a cookie; the API uses bearer keys.
- `beacon.key` can only report in and collect commands for its own machine. `agent.key` is the full manager API and never leaves the hub. Approving prompts is a separate capability.
- Machines push; nothing connects into them. A beacon without `--allow-control` is read-only; with it, the hub can type into that machine's agents and answer their prompts (Allow once or Reject, never Always).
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
| `groups.py`, `files.py`, `later.py`, `limits.py`, `stuck.py`, `running.py`, `chatmodel.py` | projects, files, queued tasks, plan limits, agents that may be stuck, what runs in the background |
| `appsync.py`, `apns.py`, `webpush.py` | what the app and the web pages share, and notifications |
| `docs/` | the gv manual and the pictures |
| `tests/` | about 1,650 tests (`python3 -m pytest -q`) |
| `CHANGELOG.md` | what changed |

## Status

A personal tool, used every day across several machines, shared as it is. macOS and Linux; the dashboard's window features (own windows, tidy, notifications) are macOS with iTerm2 only. The code is standard-library Python with no build step, so it's meant to be read and changed.

## Credits

Built on [herdr](https://herdr.dev), the agent-aware terminal multiplexer that keeps every session alive. Agents: [Claude Code](https://claude.com/claude-code), [Codex](https://github.com/openai/codex), [OpenCode](https://opencode.ai).

## License

[Apache-2.0](LICENSE). See [SECURITY.md](SECURITY.md) before you expose a hub to anything but your own private network.

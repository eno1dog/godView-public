# gv: the central manager

Updated 2026-12-29. One screen for every coding agent on every machine: see what each is doing, answer what's waiting, start new work, and jump into any session. This manual covers everything gv does, how it fits together.

## 1. What gv is

`gv` is a terminal program on the laptop. It lists every Claude, Codex and OpenCode session on all your machines, with the ones that need you at the top. From that list you answer approvals and questions, open a session in the same window (or its own), start new projects, resume old sessions, and check that everything is healthy.

| Machine | Short name | Role |
|---|---|---|
| office-laptop | laptop | where you sit; gv runs here |
| mac-studio | studio | the big box: most long-running agents, local models |
| homeserver | tserver | runs the God View hub that everything reports to |
| horizon-llm | hori | a GPU box behind a VPN |

(These four are examples; yours come from what reports to your hub.)

A project is a folder on one machine. gv always says which machine a session runs on, and opening or starting something happens on that machine.

## 2. How it fits together

| Part | What it does | Where |
|---|---|---|
| herdr | keeps every agent running in a persistent terminal (workspaces and panes), so closing a window never stops an agent | every machine |
| Reporters (beacons) | read each machine's herdr every few seconds and send the hub what each agent is doing, including any waiting request, parsed in full | every machine |
| God View hub | the one place that knows everything; every action goes through it, with the same rules for gv and the God View page | homeserver, port 8787 |
| gv | this program: the hub's view, in your terminal | laptop |
| gvproxy | sits between you and an opened session; it owns the "come back" keys, so no agent can swallow them | laptop (part of gv) |
| God View page | the same data in the browser, with the globe, the desk (a wall of live terminals) and chat | any browser |
| tabnamer (optional, not included) | your own helper that names and colours terminal tabs; gv only switches it on and off (`tabnamer_label`) | laptop |

Principles that hold everywhere:

- Nothing bypasses the hub. gv reaches it over its own ssh link and uses the same token as the God View page.
- An answer is only sent if the request on screen is still the one you read. Each waiting request carries a fingerprint, and the hub and the reporter both check it before typing anything. If it changed, nothing is sent and you're told to look again.
- Nothing is pushed to git and nothing is deleted without you asking. Closing a session keeps its conversation in history.

## 3. The screen

- **Top line:** how many sessions are working, how many need you, and how many problems (press H).
- **The list:** one row per session. Icon, name, agent letter (C Claude, X Codex, O OpenCode, H Hermes), machine, time since it last did something, and either its context use (ctx 45%) or, if it is waiting on you, what it's asking.
- **Machines:** one line per machine: reporting or not, how many agents are working / idle, which agents are installed, and the first thing wrong (e.g. the work VPN). Plan limits are in /usage; the header names one once it passes 70% (e.g. `claude 5h 82%`).
- **Right side (or below, in a tall window):** the globe. Your machines orbit it; the camera swings to the machine of the highlighted session. Press space to swap the globe for the session's latest screen (peek).
- **A waiting session, when highlighted:** its whole request is shown in full above the keys: the command, the reason, the files, every option.
- **Bottom line:** the keys that make sense right now.

| Icon | Means |
|---|---|
| ! | waiting on you (approval or question); its time is red |
| ● | working |
| ○ | idle |
| ✓ | done |
| • (left of the icon) | new since you looked: it finished, went idle or started waiting. Highlighting it for a moment, peeking or opening it clears the dot |
| +N asleep | sessions with no activity for 24 hours, folded away (tab shows them) |

ctx is how full the session's context is: amber from 70%, red from 85%. That's the time for `/compact` or a fresh session. It is read off the session's own screen (Claude's status line, Codex's footer); OpenCode doesn't show it.

## 4. Every key

| Key | Does |
|---|---|
| ↑ ↓ (or j k) | move |
| w | the next thing that needs you: the request that has waited longest, then the next; after those, sessions with something new (•) |
| - | back into the session you were last in |
| enter | open the session here. ⌃] comes back (⌃b then q, d or x also work) |
| o | open it in its own window (snaps into a free LG corner) |
| / | every command, session and project in one search, like ⌘K in God View |
| + | new project: a name, Enter, then Enter (m / a change machine / agent), then pick the folder: ls, cd, tab, Enter here |
| N | new session in an existing project (the highlighted session's project folders come first) |
| W | end the highlighted session: it wraps up, stops and its terminal closes |
| E | force end: stop it now, after showing what will happen |
| y / n | yes / no to the highlighted approval, once its full text has been on screen for a moment (or you read it with v). After an answer the highlight moves to the next request waiting on you, so three are y y y. n means nothing else, anywhere |
| 1–9 / t | pick an answer to a question / type your own |
| v | read the whole request and the bottom of its screen, scrolling |
| a | more answer choices (e.g. "always allow") |
| space | peek at its latest screen |
| d | what it changed: what isn't committed yet (coloured diff) and what it committed today, on its own machine · space pages, g/G top/end |
| s | stop it (sends Esc) |
| m | **reply** without opening it: a box with its screen (live) and a line to type; Enter sends and the box stays so you watch it answer; esc closes. Refused while it waits on a yes/no request (use y / n / a) |
| x | close it (asks first; the conversation stays in history) |
| r | rename it: the name shows everywhere (gv, God View, tabs), on any machine |
| O | pop out every waiting session, each in its own window |
| R | resume a past session on any machine |
| G | git: every repo on every machine with changes, unpushed commits or upstream work |
| f | filter the list (exact matches first) |
| h | hide the session from the list (h again on it brings it back; a hidden one that starts waiting on you still shows) |
| tab | show everything: hidden (◌), background (⚙) and asleep sessions; tab again goes back |
| H | health |
| g | open God View in the browser |
| ? | this list |
| q | quit |

## 5. The / commands

Type a few letters and Enter. Commands whose names start with what you typed come first; sessions and projects are in the same list (enter on a session opens it; enter on a project starts a session there with your last agent).

| Group | Commands |
|---|---|
| The highlighted session | open, window, peek, message, stop, redirect (stop, then new instructions), approve, reject, answer, read request, changes, close |
| Many sessions | pop out waiting, all (message every session that isn't waiting on you; asks first), close asleep (asks first) |
| Starting work | new project, new session, resume, pin project |
| Moving around | next (w), back (-), rename (r) |
| Seeing | filter, asleep, health, git, keys |
| Hub and browser | godview, pocket (the phone page), desk, manager (pause / resume the AI manager), rules (standing approvals: list, add, remove), vpn (open the Horizon sign-in) |
| Desk (iTerm) | tidy, ssh (a shell on any of your machines in a new window: /ssh studio, or pick one; the old /studio, /tserver, /hori still work), mux, tabs (reset names and colours) |
| Settings | /settings: every on/off switch in one list (session note, nudges, aurora, opening animation, globe style, big banner, autosnap, tidy follow, login); ⏎ flips one and the list stays open. Typing a switch's name in / (e.g. /aurora) flips it straight away |
| | quit |

## 6. From the shell

| Command | Does |
|---|---|
| `gv` | the list |
| `gv new NAME` | make a project (folder + git) with an agent and open it here. Add `--on studio` (laptop, studio, tserver, hori) and `--with codex` (claude, codex, opencode); without them it uses your last choices |
| `gv .` | open the agent already working in this folder, or start one here |
| `gv --check` | print the health check |
| `gv --wait` | keep trying the hub for up to 3 minutes before giving up (used at login) |

## 7. Answering safely

- Highlight a waiting session. The whole request is shown before you press anything. v gives the full text and its screen, scrolling.
- Approvals (Claude, Codex, OpenCode, including Codex's "trust this folder"): y yes, n no, a for the other choices (e.g. always allow).
- Questions (Claude's multiple-choice questions, and the ones Codex asks while it keeps working): 1–9 picks an option; t types your own answer.
- gv sends the answer only if the request is still the one shown. If the agent moved on, nothing is typed.
- Typed answers are limited to 500 characters and sent as text, never as keys.
- **Standing approvals (/rules):** per-project rules you create yourself. Each rule names a project folder and the exact request text (the prompt's own summary, e.g. `pytest -q` for a Bash prompt; never a generic label, a question or a folder-trust screen). `/rules` lists them and ⏎ removes the chosen one; `/rules add PROJECT REQUEST` adds one (with no arguments it asks for both); `/rules remove <id|project request>` removes one, or picks from the list. The **hub** checks each rule against the exact prompt text before auto-answering, never gv alone, and only ever answers **Allow once** (never "Allow always"). Every firing is in the audit log (`rule_fired`), and a row names the rule that fired for five minutes after. There are no default rules: nothing is auto-approved until you add one. Rules live in `rules.json` on the hub, and the same list is on the phone page.

## 8. Opening sessions

- **enter** takes over this window with the session. **⌃]** is one key back to the list; the bar along the bottom reminds you. The session keeps running when you leave. The bar also names the sessions waiting on you (amber) and the ones that **finished and you haven't opened since** (green, `✓ 2 ready: …`), so you notice a session you were just chatting with is done; **⌃\** jumps to the next of them.
- **W end, E force end:** **W** asks the highlighted session (after a confirmation card) to wrap up: a dated PROGRESS.md entry, BACKLOG.md updated, its work committed (never pushed). It then waits until the agent has stopped and closes its terminal, so the session leaves the list. It is refused on a plain terminal and on an agent that is waiting on you (answer it first). **E** ends it now, whatever it is doing: it first shows what it will do and asks, then presses Esc and Ctrl+C, closes the terminal and stops what is left. It only acts on the session that was shown. The same two are in the God View page and the app. **/wrap all** does the same for every session you tick (all are ticked to start; space toggles, ⏎ sends). Each wrapped session's row then shows how it went: `wrapping…`, `wrapped · 2 to push`, `wrapped ✓`, or `stopped · no commit` in red. **/wrap status** lists them all, and **p** there pushes the repos with commits to push (current branch, never forced, after a confirmation).
- **Since you left:** when you open gv after 4+ hours away (or the next day), a card says how long agents worked, how many finished (and which), how many times something needed you, and what's waiting now. Any key closes it; w jumps straight to what's waiting.
- **Nudges:** a session that has waited 10 minutes gets a beep and a Mac notification, then again every 20 minutes while it keeps waiting. The header count and the banner blink with how long it's waited, and the bar inside sessions shows the wait too. /settings → "nudges" turns the notification off (the beep and blinking stay).
- **The opening:** when gv starts, the planet comes together from flying characters while the name works itself out, in your theme and at the size of your window (from 40 x 14). It takes about a second and a half, the list loads meanwhile, and any key ends it and still does what it does. Off: /settings, or `GV_NO_OPENING=1` for one start.
- **The art:** at the top of the space under the list, **the time** in big half-block digits with **ALL CLEAR** beside it (or **1 NEEDS YOU** in red with who it is). The **today** line and the busy heatmap are in /usage. On the globe, each machine has a **link** to the hub (homeserver): a bright dotted arc while it reports, a dot running along it each time a report lands, dim when it has gone quiet, red dashes once it's been silent 90 s. The planet is **solid shading** (land in dense characters, sea light), lit from where the **sun** really is right now: the sun sits off to that side, the side of the Earth where it's night is dark with **city lights**, and the **moon** shows in tonight's real phase. It turns slowly; when something needs you, it turns that machine toward you and a red ring keeps opening around it. A thin outline marks the planet's edge, solid on the day side and dotted on the night side. /settings → **aurora** adds northern and southern lights: a rippling green and purple glow on the ground around each pole (brightest on the night side), with curtains above it; /settings → **globe style** switches back to the older braille dots. A **pet** sits in the globe's corner: asleep when nothing runs (yawning after midnight), typing while agents work, cheering for a few seconds when a session finishes, waving a flag when something needs you. **/pet** opens one list: its card, every pet (locked ones say the level that unlocks them), or off; `/pet cat` picks one directly. On start, a scan sweeps the planet and the machines check in one by one (✓ answering, ✗ asleep). /settings → "big banner" turns the clock off and on.
- **Its screen now, formatted:** the highlighted session's screen without the agent's frame lines, blank runs squeezed, long lines wrapped: your prompts in the accent colour, tool calls amber, added lines green, removed red, errors red, results like "done" or "passed" green, bullets as •, and the agent's thinking and status footer dimmed.
- **Background sessions fold away by themselves:** a session running outside herdr that nobody named, or that works in a hidden folder (like ~/.forumagent, where ForumAgent's own runs work), is automation, so it goes into "+N background" (tab shows them, marked ⚙). One that starts waiting on you shows anyway. h on a background one keeps it in the list (h again folds it back).
- **The dashboard, besides the list:** each row ends in a **timeline strip** of its last 3 hours (▆ amber working, ▆ red waiting on you, ▁ idle; blank = not known yet), "last 3h … now" over it. The hub keeps that history for every session on every machine and saves it, so it survives restarts. Under the list: **a preview of the highlighted session**, read from its chat: `you` and what you last asked (two lines), the agent's latest answer with markdown cleaned up (headings, bullets and code look right; long answers end in "… N more lines"), and while it works a `now` line from its screen (⏺ Edit(gv), ✶ Thinking…). It refreshes every 8 s while the session works. A session waiting on you shows its real screen instead, as do sessions with no chat to read (a plain shell, OpenCode before it saves one), minus the input box, footer and tips. /settings → "chat preview" turns it off; space (peek) always shows the real terminal. Then **its BACKLOG · now** (the Now section of BACKLOG.md in its folder, plus the newest PROGRESS.md entry; projects made from the template have these), and **recent** (who finished, who needs you, who got an answer, with how long ago). On the right: the globe, then each machine's CPU / GPU / memory, the homeserver included. 
- **Inside a session:** Inside a session, a one-line **bar** along the bottom shows the way back and what's waiting ("⌃] back to gv · 2 waiting: Ledger (studio), Greeting (studio) · in gv: w goes to it, - comes back here"), in your theme's colors. The session gets one row less, so the bar never covers it. /settings → "session note" switches between the bar, the small corner note, or nothing. Only ⌃] is gv's inside a session: every other key belongs to the agent, so the actions (w, y, -) are one ⌃] away.
- **The loop:** ⌃] back to gv, **w** to the next waiting request, **y** to approve, **-** straight back into your session.
- Inside a session, iTerm's orange cursor-line band is off: the agent's own highlight (OpenCode's blue bar, Claude's ❯) is the one that counts. It comes back when you leave.
- **o** opens it in its own window instead, so you can watch several. At the desk it snaps into a free LG corner.
- **One window per session.** If it is already open somewhere else, gv asks "Take it over here?". Yes moves it here; the other window says another window took it and lets go.
- **gv inside a herdr pane.** Enter on a laptop session switches herdr's view to that session's workspace (ctrl+b b, then gv's workspace, comes back). Sessions on other machines open in place over ssh. Nothing gv starts is refused as "nested herdr".
- **Remote sessions** open over ssh on their own machine; ⌃] cleans up the remote side too.

## 9. Starting and resuming work

- **+ new project:** a **new project** card opens in the middle of the screen. Type a name (letters, digits, space, . _ -), Enter; the card then shows name, machine and agent (m / a change them), Enter again to pick the folder. gv makes the folder with git and the project template (below) on the chosen machine, commits it, starts the agent, and opens it. Machines that can't start an agent right now (not reporting, or e.g. hori while its VPN wants a sign-in) aren't offered.
- **Where it goes:** after Enter on the machine line, a small shell on that machine picks the folder. **ls** lists folders, **cd** moves (cd .., cd ~, or just type a folder name), **tab** completes folder names (twice-ambiguous shows the choices, like zsh), ↑ brings back earlier lines, **Enter on an empty line** makes the project here. The line under the prompt always says the full path it will make. **mkdir** <name> plans a folder that isn't there yet. It starts in the folder you used last on that machine (the first time: the folder chosen for that machine, else ~/Projects), so Enter, Enter, Enter is still the fast path. Esc goes back to the machine line. It only reads folder names; nothing is created until that last Enter. Projects must live inside your home folder, not in hidden or system folders.
- **Themes:** / → "theme" lists the same themes as the God View web page (Black, Matrix, Amber, Dracula, Nord, Solarized, Gruvbox, Tokyo Night, Catppuccin, …, light ones too). Moving through the list previews each one live; Enter keeps it, Esc goes back. Black is gv's own look on your terminal's background; the others fill the background with the theme's color. gv reads the list from the web page's own theme file, so a theme added there shows up in gv too.
- **Where new projects go:** `godctl setup` asks once per computer. Change it with / → **projects folder**, or with **always here** on the God View page. `+`, `N` and the God View page start there, and you can still pick another folder for one project.
- **Moving or renaming a project's folder:** / → **move project**. Pick the project, keep or change its name, pick the folder. gv shows what will happen and asks. It never moves over something that exists, onto another disk, or while a terminal is open in that folder; git worktrees and the projects you made in God View follow. Earlier Claude chats can still be read, but `claude --resume` looks for them in the old folder.
- **Project template:** Every new project (+ or `gv new`) starts from the **project template** in `~/.config/gv/template/`: README.md, AGENTS.md (the working rules: read PROGRESS and BACKLOG first, log progress before stopping, never commit secrets or push), CLAUDE.md (points Claude at AGENTS.md, so Claude, Codex and OpenCode follow the same rules), BACKLOG.md (Now / Next / Later / Done), PROGRESS.md (a dated log, newest first), IDEAS.md and a .gitignore that keeps .env and keys out. They're plain files: edit them, add your own (folders too), delete what you don't want. `{{name}}`, `{{date}}`, `{{machine}}` and `{{agent}}` get filled in. Open the folder from / → "project template", or `gv template` prints where it is. The files go with the request, so every machine gets the same template, and they land in a first commit ("Start from the template"). A machine with no git name/email set gets the files without the commit.
- **N new session:** pick a project (★ pinned, then recently used, then by last commit; each with "2 changed · 1 to push"), the agent, and its brain (model).
- **Plan limits:** starting Claude or Codex when its 5-hour or weekly use is past 80% asks first, and says when it resets.
- **R resume:** every past session the hub knows (Claude, Codex, OpenCode, any machine), titled ones first. It opens in a new workspace in its folder on its machine. A session that lived in your home folder will ask Claude's "trust this folder?" first; that one is yours to answer.
- **Projects:** a project is a name with several chats and folders (for example the app chat, the private repo and the public repo), kept by the hub so gv and the app agree. The list shows a heading per project and keeps its chats together. **/project** puts the highlighted session in one, starts one from its folder, or takes it out. A chat also belongs to a project when its folder (or a git worktree of it) is one of the project's folders.
- **First time on a computer:** when no hub runs, gv offers `godctl setup`: herdr, the hub at every login, and agents that start inside herdr from any terminal. `godctl setup --undo` takes it back. Another computer: `/add` shows the command to run there. That computer asks to join and shows a number; the same number appears in gv, and `y` allows it. If gv says other computers can't reach the hub yet, type `godctl add` once on the hub's computer; that also prints a line with a code, for when the hub isn't found.
- **/update** checks the git remote this copy came from for a newer godView, shows what is new, and installs it after you press ⏎ (a fast-forward only: it refuses if you have uncommitted changes or your own commits). gv then reopens itself, and so does a hub that `godctl install hub` keeps running; restart any other hub yourself. Your agents keep running. The same from the shell: `godctl update --check`, `godctl update`.

## 10. Keeping an eye on things

- **Something new needs you:** gv beeps once and its tab turns red with "!2 need you".
- **Asleep:** a session with no activity for 24 hours folds away. It is still running; "close asleep" in / closes them all after one question, and R brings any back.
- **Plan limits:** Claude's (from your status line, which keeps the last reading of each window) and Codex's (from its own logs, on the laptop and the Studio), 5-hour and weekly, as bars at the top of /usage. Each Codex account is named by its owner (`codex_owner` below), and a reading that can't be had right now shows the last one with its age. A window that has already reset reads 0%. Red past 80%. The dash header names any past 70%.
- **Health (H):** every machine reporting, herdr and agents installed, the work VPN (enter on it opens the sign-in), the AI manager, plan limits, auto-snap and gv-at-login. A machine silent for 90 seconds is "not reporting" (asleep, off, or its reporter stopped). God View uses the same 90 seconds.
- **Ready:** a session that finished and you haven't opened since shows a green ✓, a green name and a **ready** chip, sits right under the ones waiting on you, and counts in the header ("2 ready"). Opening it or replying (m) clears it. `w` visits waiting requests first, then ready sessions.
- **One key to what needs you: ⌃\\** (Control + backslash). Inside any session it jumps to the next thing waiting on you; press it again for the next one, and once nothing else needs you it brings you back to the chat you started in. ⌃b w still works, with or without Control held for the w.
- **Hop between sessions without the list:** inside a session, **⌃b w** jumps straight to the next thing that needs you (the oldest waiting request, then a ready session) and **⌃b -** jumps back to the session you came from. So: working in a chat, something needs you, ⌃b w, approve it there, ⌃b -, you're back. **⌃]** still goes to the list. This works in popped-out windows too (o, O): there ⌃b w opens the next session in that same window and ⌃b - goes back. Keys typed on the way out (like ⌃]'s key-release codes) are thrown away, so they can't land in gv as commands or answers.
- **Resume, or continue in another agent:** the resume list shows each session's folder first, so typing `stockTrade` finds all of its sessions whatever agent ran them (Claude sessions are otherwise named by their first message). After you pick one, gv asks which agent continues it: the same one picks up its own history; another one (say OpenCode → Claude) starts a new session in the same folder, after you pick its brain, with a brief written from the old session's chat (first ask, latest asks, last words). The old session is left as it was. For a session that's running now, the same thing is S (switch agent).
- **/later (l)** queues a task for the highlighted session. It's sent when the session is free (idle or done, never while it waits on you), one at a time, so you can leave it a short list. `»` on a row and "N queued" in its SCREEN header show what's waiting. `/later <task>` adds one, `/later clear` empties the queue. The hub keeps the queue and sends from it, so it goes on with gv closed, and the app shows the same one. A task whose session ended, or whose place another session took, stays and isn't sent: `(that session ended)` behind it says so, until you clear it or that same session is back. After `/later clear` keep gv open until it says the hub has confirmed it: cleared while the hub is away, a task can still go out until gv has told it. With an older hub, gv sends them itself, only while it's running.
- **Timeline (T)** shows the session's day in order: status changes for the last 3 hours (started, needs you, got its answer, finished), your prompts and its answers from its transcript, and the commits in its repo today.
- **Switch agent (S, /switch or /handoff)** gives the session's task to another agent, for example when Claude is near its limit. Pick the agent (or type `/switch codex`) and it starts right away in the same folder. gv writes and sends the handoff note itself: where it worked, what it was first asked, the latest requests, its last words, what changed in the folder. It only asks first when the old agent is still working or waiting on you (two agents could edit the same files), when its conversation can't be read, when it works in your home folder, or when the new agent is near its plan limit. If the new agent opens with a question of its own (Codex asking about an update, or whether to trust the folder), it can't take the note yet: answer the question, then press m on it, and the note is in the message box ready to send. The old session stays until you wrap it up or close it.
- **Focus (F)** hides everything except what needs you and a big clock; the answer keys still work. F again leaves.
- **The same pet everywhere.** The web page shows it beside the planet, and the app in its list: same name, level, hat, mood and moves. Click it on the web page for a move; `/pet` there hides or shows it.
- **The pet reacts:** it dances when a commit lands in a session's repo, hides its eyes when a failing test or a crash shows up on a session's screen, and falls asleep after an hour with nothing going on.
- **Your pet grows up.** It earns XP from using gv: +5 when a session finishes while gv is open, +3 for answering a request (+2 more within 2 minutes), +2 per reply, +10 per wrap-up, +15 per new project, and +10 for the first open of each day plus +2 per day of streak (up to +20). Levels follow a slow curve (level 10 in about two weeks, 20 in about two months) with titles (hatchling → apprentice → helper → shift lead → foreman → overseer → legend → mythic), hats (party hat at 3, top hat 7, crown 12, halo 20, star crown 30) and three pets to unlock (fox at 5, axolotl at 10, dragon at 20). A level-up cheers and sparkles. **/pet** → card: level bar, streak, what's next, what earned what. **/pet name Biscuit** names it. gv also sends the pet (pick, name, level, hat) to the hub, so a read-only display such as the Pi kiosk on your desk shows the same one, with its mood from the hub. **/idle** (or **/idle on**) puts those displays on their idle screen, and they wake by themselves when you're back: your next reply or answer anywhere in God View, or a key in gv, a minute or more later. **/idle off** (or **/idle** again) wakes them now, **/idle 2h** also wakes them after two hours, and **/idle lock** keeps them idle until /idle off.
- **Sections** under the list each have a coloured label (SCREEN, BACKLOG, RECENT, MACHINES) so they're easy to tell apart. **Peek** (space) gets its own framed column on the right with a PEEK label, coloured lines that wrap, and the other panels stay on the left.
- **/git** picks a repo (busy ones first) and then what to do: diff, log (Enter on a commit shows it), commit (asks for a message, then confirms), pull (fast-forward only), push (confirms, never forced) or branches (an agent's branch: read it, merge into main with no push, or set it aside). Typed forms act on the highlighted session's repo: `/git status` (same as G), `/git diff`, `/git log`, `/git commit fix the thing`, `/git pull`, `/git push`, `/git branches`, `/git help`.
- **/tidy** snaps terminal windows into the LG spots (only windows already on the LG). **/tidy expand** opens every running session (not asleep, not hidden, not already popped out) in its own **read-only viewer** window, each placed in a free spot: the LG's corners and middle first (top-left stays gv's), then the Dell as a 3 x 2 grid. It asks first and never moves windows you already have. The viewers show a live copy of each session's screen (redrawn about twice a second, long lines cut at the window edge) and never attach to it, so you still open and type in any of them from gv on the main screen, with no take-over question, while the viewer keeps showing it. q, esc or ⌃] closes a viewer. o and O still open real, typeable windows. A viewer whose session waits on you turns red (header and iTerm tab) until it's answered. **/tidy follow** keeps it up by itself: every 10 s each new active session gets a viewer in a free spot, and viewers of ended sessions close themselves; /tidy follow again (or /tidy up) stops it. **/tidy up** closes only the windows gv popped out (each one leaves its session with ⌃], so the sessions keep running) and snaps the rest.
- **Changes, without approving anything:** each row can show a small count after ctx. **Δ3** = 3 files not committed yet; **✓2** = everything committed, 2 commits today. It's dim normally and **bright when something changed since you last looked** (pressing d, or opening the session, counts as looking). The panel under the list says it in words ("3 files not committed +120 −14 · 2 commits today · d reads them · NEW"). Nothing ever waits on you: it's there when you want to check. Sessions started in a home folder show no count (there's no repo to compare).
- **/review (V)** goes through the sessions that finished and haven't been looked at (the green ✓ ready ones), oldest first. Each shows what you last asked, the agent's final answer (markdown cleaned up) and what changed: files not committed and commits to push. Keys: **d** diff, **p** push (only when it has commits to push; asks, current branch, never forced), **W** wrap up (when files aren't committed), **m** send it back with a note, **x** set aside, **s** skip for now, **⏎** open it. Sending, pushing, setting aside or opening takes it out of the queue; it comes back when it finishes again.
- **Isolated sessions.** /settings → "isolate new sessions" (or the palette's "new isolated session") makes **N** start the session in its own git worktree: a `gv/<agent>-<time>` branch off main, in `~/gv-worktrees/<repo>-<agent>-<time>` (a `.worktreeinclude` file in the project, written like `.gitignore`, names ignored files such as `.env` to copy along; Claude Code reads the same file) on that machine. Several agents can then work in one project without touching each other or your own uncommitted edits (the worktree starts from main, so those aren't in it). Only git projects; a folder without git starts as usual. In /review such a session shows its branch and how many commits main doesn't have yet, and two more keys: **M** merges the branch into main in the main checkout (a merge commit, not pushed, branch kept) and **X** shelves it (renamed `set-aside/…`, nothing lost, its worktree folder removed). Both refuse while the worktree has uncommitted changes: **W** first. The same branches are under /git → branches and in the God View inbox. Another machine needs its reporter updated (`godctl bundle reporter`) before it can make one; gv says so.
- **Branches of agents** are those that begin with `gv/`, `assistant/`, `claude/`, `codex/`, `copilot/`, `cursor/` or `devin/`. Only these can be reviewed, merged and sent as a pull request here. More beginnings go into `~/.config/godview/branch-prefixes`, one per line.
- **/limit** stops the highlighted agent after so much work (90m, 2h; off takes it away) and tells you. Only working time counts, for the chat it has now.
- In **/review** a line says whether tests ran after the agent's last edit and passed. It comes from its steps, not from what it says; when a step can't show it, the line says so.
- Chats can be read for Claude Code, Codex, OpenCode, Antigravity, Copilot, Qwen Code, Grok, Kimi and Pi (Pi needs herdr's own Pi extension; Grok shows its terminal instead once you open a second chat in it). When God View isn't sure which chat a terminal shows, it shows the terminal instead. Past chats of all of these can be carried on.
- A tool that waits for you to sign in or to trust a folder counts as needing you: Amp, Cline, Cursor, Devin, Droid, Gemini CLI, Grok, Kimi, Kiro and Qoder. So does Devin when it asks before a command. Answer it in its terminal.
- **/usage** opens with plan-limit bars (5-hour and weekly, when each resets), today's line (agents worked · finished · needed you) and the 7-day busy heatmap, then shows tokens (input + output; cache reads apart) by machine and agent for today, 7 and 30 days, a 14-day spark line, and top models and projects. Add a word to narrow it: `/usage claude`, `/usage codex`, `/usage opencode` (that agent's limits and tokens), `/usage studio`, `/usage opus`, `/usage stockTrade` (a model or project word shows the machines and agents that used it). Tokens only, no dollars. Codex records that are compressed can't be read, so Codex can be undercounted (it says so).
- **On your phone:** open `/godview/pocket`. It is a phone-first page in gv's spirit: waiting → ready → working → idle, a row per session (status, project, machine, age, what it's asking), a strip of gv's keys at the bottom of your thumb (w, y, n, a, v, m, l, W, s), and tap a row for **Read** (its screen, formatted), **Chat** or **Terminal** (with a touch key bar; locked while the session waits on you unless you unlock it for that request). Approvals and questions show the exact request and ask to confirm; quick start and **+ new project** are the same as the God View page. The phone page also has **phone push** setup and **standing rules**. **Press and hold** a row (right-click on a computer) for its options, with a haptic tick on phones: open, mark as seen (ready ones), and **hide on this phone** / unhide. Hiding only tidies that phone's list: the session keeps running and gv and God View still show it. A hidden session that starts waiting on you shows anyway. "N hidden · show" at the bottom of the list brings them back into view. The tick uses vibration on Android and the system switch tick on iPhone (iOS 18+); elsewhere it's silent. **Voice:** a 🎙 button beside the chat box and in the new-task box turns speech into text with the phone's own recognizer (tap again to stop). It only fills the box and never sends by itself, so you read it, fix it, then tap send. The button hides where the browser has no speech recognition; the keyboard's dictation key still works there. On the sign-in page **Keep me signed in** is on by default, so the phone stays signed in for months (renewed while used, kept across hub restarts); **sign out** forgets the device. A notification tapped on a phone opens the pocket page.
- **Blocked by auto mode:** when Claude Code's own check blocks something it can't do without, the session counts as waiting, with the command and the reason. **y** lets Claude try once more, **n** refuses. No rule and no "allow all" ever answers it. If a block shows no such question, tell Claude in a message to do exactly that action, or send it `/permissions` and answer what comes up.
- **d** before approving shows what a session has already changed. **G** shows every repo with work not yet committed or pushed.

## 11. Windows and the desk

- With the Dell and the vertical LG connected, new terminal windows snap into the LG corners and God View into the middle band. gv's window fits whichever display it's on: the LG's top-left corner (whatever was there moves to a free one), the left third of the Dell or any ultrawide, the whole laptop screen, or the left half of another big display. It happens when gv opens (at the desk: the LG corner), when you drag it to another display (once you let go), and on `tidy`. Unplugging moves it to the laptop at full size; re-docking puts it back. Resizing it yourself on the same display is kept.
- `tidy` (or tidy in /) puts every window back in its place; /settings → autosnap stops or restarts snapping.
- When tasks are queued with /later and nothing else is being said, the status line reads **» N queued**. With an older hub it adds **gv must stay open to send them**: then they go from gv, so quitting gv holds them until it's back.
- gv opens in its own iTerm window when you log in, and waits for the network. Quitting gv leaves a shell in that window. Turn this off with login in /.

## 12. When something's off

| Symptom | Fix |
|---|---|
| A machine "not reporting" | It's asleep or off, or its reporter stopped. Wake it; on the Studio `ssh my-studio launchctl kickstart -k gui/$(id -u)/com.godview.beacon` |
| hori shows "work VPN: waiting for your sign-in" | h, then enter on that row: sign in in the browser |
| "hub unreachable" | Network or the homeserver is down. gv reconnects by itself on the next refresh; `gv --check` tells you more |
| "This session is open in another window" | Say y to take it over here, or go to that window |
| An answer says "the request changed" | The agent moved on. Look at it again and answer the new request |
| Leftover characters after resizing | Shouldn't happen any more (gv repaints after every resize and every few seconds). If it does, a screenshot helps |
| Tab names or colours stuck | tabs in /, or `launchctl kickstart -k gui/$(id -u)/com.example.tabnamer` |
| ctx missing on a row | That agent doesn't show it on screen (OpenCode), or its status line is hidden |

## 13. Where things live

| What | Where |
|---|---|
| gv command | `~/.local/bin/gv` (link to this repository) |
| gv settings and memory (last machine and agent, pins, recent) | `~/.config/gv/config.json`, `~/.config/gv/state.json` |
| Status for the tab, limits cache | `~/.cache/gv/` |
| gv at login | `~/Library/LaunchAgents/<autostart_label>.plist` |
| The hub | `~/godview` on its computer, service `godview-hub` |

## Settings in ~/.config/gv/config.json

Everything about your own machines goes in this file. Without it, gv looks for a hub on this computer.

| key | what |
|---|---|
| `hub_ssh` | ssh host of the hub's computer; leave it out when the hub runs here |
| `hub_web` | the God View address `g` opens |
| `hub_name` | the hub's name until it has answered |
| `short`, `ssh` | nicknames and ssh hosts, by machine name |
| `skip`, `order` | machines to leave out, and the order to list the others in |
| `codex_limits` | other machines whose Codex plan limits to show |
| `check_updates` | Looks once a day for a newer godView and shows `update ready · /update` in the header; the hub does the same and says so on the web page. It asks only the git remote this copy came from. Default on; `false` turns both off |
| `codex_owner` | whose Codex account each reading is: `{"": "Ann", "studio": "Bo"}` (the empty name is this computer); shows as `codex·Ann` |
| `connect` | words in `/` that open a window running that shell command |
| `autostart_label`, `tabnamer_label` | names of the LaunchAgents for gv at login and for tab names |

```json
{"hub_ssh": "hub", "hub_web": "http://<hub-ip>:8787/godview",
 "short": {"mac-studio": "studio"}, "ssh": {"mac-studio": "studio.local"}, "order": ["mac-studio", "hub"]}
```

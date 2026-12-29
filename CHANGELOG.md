# Changelog

## Unreleased

- OpenCode 2.5 counts as working while it works, and as finished when it is, so its "finished" alert arrives. herdr doesn't know the new words on its screen and called it idle all along; the hub and the reporters now read when a turn begins and ends from OpenCode's own records.
- App: a new agent that asks something first (such as whether to trust the folder) is answered with a button in Chat, and the first message or handoff note then goes by itself.
- Switching to another agent, or starting one, works for a chat that runs in the home folder itself. Nothing is written there (no git, no files), and Claude's trust question is left to you.
- Questions checked against the real Claude Code, Codex and OpenCode, and fixed: OpenCode 2.5's question dialog is read as it is really drawn (before, it said "waiting" with nothing to answer); questions where several answers may be picked can be answered everywhere, with your own words added (`choice: "options"` with `indexes`); the last page of several questions is sent by itself once all are answered; Claude's plan approval shows the plan and its own choices, and takes what to change; Codex's "Update available" screen can be answered.
- A Claude that shows a question herdr calls idle counts as waiting, so it alerts, and a message can't land in it.
- Before Enter confirms an answer, the screen is looked at once more: a missed arrow key is made up for, and if the screen doesn't follow, nothing is confirmed.
- Alerts about an agent that waits on you are marked time-sensitive for the app, so they also arrive during a Focus. Everything else stays an ordinary alert.
- App: the iPad's empty screen is a live mission control: every agent is a light beside its computer on the globe (tap it to open it), working agents show the last lines of their terminals, a finished one sends a comet, and plan limits are one strip.
- The pet only asks for you when an agent waits on an answer. Before, it also did while one had simply been working for a long time.
- A message sent from one device leaves the box on every other device. Before, it stayed there when the hub had restarted since it was typed, when the sender was put away right after sending, or when the other device was asleep with words still to pass on; a page opened with old words could even bring them back everywhere. The hub now empties the draft itself when a message arrives, and remembers (without the words) that it was emptied.
- A reporter that restarts no longer makes every chat on its computer look just as old as the reporter: the hub keeps the real ages, also over its own restart.
- **Allow all once** leaves out what looks like it deletes, sends or changes something for good, on every screen; those are answered one by one.
- App: Return on a real keyboard sends the message and stays in the box; Shift+Return is a new line. Dictation is about twice as fast after you stop, and Send tapped twice while it writes sends once. Projects in the list fold away. Snoozing a name nobody has snoozes nobody.
- "While you were away" is shared: news put away on one device stays away on every device. The hub keeps an `away` time in its shared state, set only through the app's `/api/app/sync` (merged with max, clamped to now, never through the browser pages), and returns it in that sync's `shared`. The app hides anything from before the later of its own time and the hub's until you come back. Optional, so an older hub or app still works.
- App: Siri and Shortcuts — "What needs me" (says who is waiting and how many are working without opening the app), "Open next", "Start a task" and "Snooze" — and `godview://next`, `godview://agent?id=`, `godview://new?text=` and `godview://snooze?name=&hours=&id=` links.
- App: hardware Return on an iPad keyboard reaches whatever text field has the keyboard again. The terminal's Return shortcut now exists only while no text field is focused, so it no longer catches Return before the command field (or the chat) sees it; in the terminal command field Return sends the typed command with Enter, or a plain Enter when empty.
- App: chat polish — day and time separators, long tool and step runs folded into one compact "ran N steps" chip, code blocks with a language header, copy button and horizontal scroll, tap a sent photo to zoom, and find in chat (`⌘F` or the More menu). Keyboard-first iPad (also trackpad): `⌘K` command palette, `⌘1`–`4` panes or tabs, `J`/`K` or arrows between agents, `←`/`→` pane or tab, `Esc` back, `⌘F` find, `⌘/` shortcuts; one Browse menu and breadcrumb bar on iPad, one More menu on the phone; settings in tabs (Alerts, Look, Limits, Dictation, Devices, Account). An answer from before you left no longer jumps to "show earlier" when a model uses many steps.
- OpenCode 2.5 permissions and question dialogs: the hub now reads its `△ Permission required` prompt (Allow once / Always allow / Reject, including the two-option layout) and OpenCode's own question form, which before showed as no prompt at all in the app. "Always allow" on screen is normalised to "Allow always" so every client labels it alike.
- Presence strip on every screen: the web page, gv's MACHINES panel, the phone page and the app show each computer with the same rule (the hub's own computer online; a reporter heard from in the last 30s online, up to 90s lagging, after that stale; `--allow-control` off is marked view only). gv's health check reports lagging computers as a warning instead of online.
- Decide once: **allow all once** answers several waiting approvals in one go from the web inbox (`ALL`), the phone page (`allow all once`), gv (`Y` and the command palette) and the app. It only includes plain approvals that offer Allow once and Reject with a readable highlight, never questions, folder-trust prompts or Always allow; a confirm lists each one, the hub re-checks every prompt's signature and highlight before pressing any key, and anything changed is left for you (new hub op `permission_all`). The phone also gets **end all ready**, which asks before ending each finished session one at a time (never forces one).
- Half-written chat drafts follow you between gv, the phone page, the web page and the app: the hub keeps them in `/api/shared` (`drafts`), each shows where it came from, a draft typed on one screen is adopted on the others when it is newer, and sending or clearing it clears it everywhere. Pending uploads stay local until the hub has them.
- The pet explains itself: a `why` line (from its mood, how many sessions are blocked or working) and a care journal of what happened (awards, levels, streaks, pet changes) are kept in gv, shown on `/pet`, carried in the pet digest to the app and displays, and kept to the newest 40 in gv (20 in the hub profile).
- Questions Codex asks while it goes on working can be read and answered everywhere: with one of its options or your own words. Before, they only said "waiting". The hub opens the question, checks it is the one you answered, and goes back to the message box. The chat shows the question and your answer as words.
- Several Codex chats in one folder are told apart by their names, so each shows its own conversation.
- The hub no longer logs an error each time a phone hangs up.
- README with pictures, all of made-up projects.
- The pet has twelve moves (dance, disco, moonwalk, spin, flip, juggle, magic, party, love, wave, sneeze, look), for every pet and hat (`petmoves.py`). `/dance` in gv or a button in the app starts one, and gv, the app and displays play it from the same moment (`POST /api/pet/move`, `pet_show`). It dances for a commit and a new level, and an idle pet does something small by itself every few minutes.
- gv: projects (several chats and folders under one name, kept by the hub, the same in the app). The list shows a heading per project and keeps its chats together; `/project` puts the highlighted session in one, starts one or takes it out; `N` offers the highlighted session's project folders first. An older hub without projects is left as it was.
- Projects: a name, its folders on any computer, and the chats about it, kept by the hub so every screen shows the same (`GET`/`POST /api/groups`). A chat belongs to the project whose folder it works in, also from a git worktree of it, unless somebody put it elsewhere. Folders that look like one project are suggested.
- Files on every computer that reports (`/api/files`): look, make a folder, move, rename, put in the computer's own bin, and copy to another computer. Only inside the home folder; hidden files, system folders and files that look like keys stay closed; nothing is overwritten. Looking needs a reporter with `--allow-control`, changing one with `--allow-create`, and both need the reporter to be updated.
- An agent that may be stuck is marked, and announced once: the same step again and again, one failure after another, or nothing new for a long time. New alert event `stuck`.
- Chats say whether a step failed (`bad`, left out when that is not known), never what it printed.
- 22 more themes for gv and the web page (45 in all), added after Synthwave 84. Ids are saved in settings, so they stay fixed.
- gv: a plan-limit reading that can't be had right now (a computer asleep, a slow ssh) shows the last one, with its age growing, and not "?".
- Plan limits: the hub counts the time left on from gv's last report, and a window that ended meanwhile reads 0%, so the app and other displays stay right while gv is closed.
- Plan limits: gv's `codex_owner` setting names whose Codex account each reading is (`codex·Ann`, `codex·Bo`), so two accounts are never mixed up. A Claude 5-hour or weekly reading whose window has already reset now shows 0% and not its old value.
- Sites: opening one no longer says "only a device on your Tailscale network can open it" when the app reaches the hub through Tailscale Serve. The hub now takes the device's own address from the proxy's `X-Forwarded-For` (only on a loopback connection), and a service without `tailscale` on its PATH finds it in the usual install folders.
- The live status names each agent's id too, so a tap on its row opens it.
- Tasks for a set time: `/api/app/later` takes `at` (seconds since 1970). The task goes at that time or as soon as the session is free after it.
- Plan limits (`limits.py`): the hub sees when Claude Code or Codex stopped at a plan limit and when it ends. If you turn it on in the app (off by default), a session that doesn't carry on by itself gets one message after the reset. Claude Code mostly waits by itself; then nothing is sent, and neither when you cancelled its wait.
- Pictures (`pictures.py`, `/api/app/pictures`, `/api/app/picture`): the app shows screenshots and other pictures an agent made: those in its project folder, and those its own record names. Read-only, needs `--allow-control`.
- **End** and **Force end** (`ending.py`). End (`W` in gv, `end_agent`) asks an agent to wrap up (log progress, update the backlog, commit, never push), waits until it has stopped, then closes its terminal and takes it off the lists; it never closes an agent waiting on a permission prompt or a plain terminal, and gives up after five minutes. Force end (`E` in gv, `force_end_agent`) presses Esc and Ctrl+C, closes the terminal and stops any process left in it, in two steps: the first call only says what it would do and returns a `sign`; the second must carry that sign and only goes ahead if the pane still runs the same agent. Needs `--allow-control` on other computers. The old wrap-up is part of End (`/wrap all` and `/wrap status` still wrap up without closing).
- Names are per session: renaming one of two sessions in the same workspace no longer renames the other (`rename_session` keeps the name per pane; an older hub still renames the workspace).
- gv: **S** (or `/switch codex`) switches a session to another agent, which starts right away with a handoff note. gv asks first only when the old one is still busy or its conversation can't be read. `/handoff` does the same. A new agent that opens with a question of its own gets the note afterwards: m has it ready.
- Home check: on a computer marked `~/.config/godview/always-on`, the hub watches power, sleep, disk space, the Claude and Codex logins and the Tailscale key, and alerts before one of them stops you (DEPLOY.md).
- Undo: the app can take back an agent's last turn, through Claude's /rewind and OpenCode's /undo (`undo.py`). It shows what would go back before anything happens.
- Pull requests: the app lists your open ones with their checks and can merge one, through the `gh` a computer is signed in with (`pulls.py`).
- Search: words in what was said in any Claude Code, Codex or OpenCode session, running or ended, on every computer (`chatsearch.py`, `/api/app/search`). It reads the agents' own records each time; nothing is indexed or copied.
- Sites: the app lists the web sites being built on your computers and opens one through a door on the Tailscale address that lets in only the device that asked, and closes when unused (`sites.py`, needs `--allow-control`).
- Snooze: a session leaves the app's list until a time you pick, on every device. It is back at once when it needs you.
- Sign-in for apps: each phone gets its own token, which can be listed and revoked (`/api/app/login`, `/api/app/devices`, `/api/app/revoke`).
- Notifications for the iPhone app, sent straight from the hub to Apple with your own developer key (`apns.json`, see DEPLOY.md). Each phone chooses its own events; the limits and quiet hours are shared with the web push.
- Chat shows messages sent to Claude Code while it was working.
- Chat finds a Claude Code session that was started before herdr's hook was installed.
- A request can be answered from its notification: the app fetches it from the hub, so its text still never goes to Apple.
- `GET /api/app/sync` waits for a change, so every phone and tablet shows it at once. Devices share what you have read, what you hid and half-written messages. Answers to the app are compressed.
- Alert "finished": an agent that worked for a while and stays done tells your phone, with its own hourly limit. The app shows the answer itself, read from the hub. Not sent while you have that agent open in the app, or while a loop runs it.
- A message sent again after a lost connection is never typed twice, also while the first try is still on its way.
- `/api/chat?before=` reads the messages before a given one, as far back as the record goes. The computer the agent runs on needs this version too.
- `POST /api/app/photo?pane=`: a photo from the app is put on the computer the agent runs on (`~/.cache/godview/photos`, for two weeks) and the message names its path. That computer's reporter needs this version too.
- `POST /api/app/live`: the hub keeps the app's live status on the Lock Screen current: who waits, who works, who just finished. Names only, as in the alerts.
- `GET /api/app/home`: the pet, plan limits and counts, for the iPhone and iPad app and its widget.
- While you use the app on one device, approvals and finished work ring only there. If you put it down and something still waits, your other devices hear a minute later.
- `GET /api/app/hello` tells an app that this is a God View hub, whether it takes sign-ins and, once signed in, what it can do.
- `GET /api/app/sync` also says when each computer last spoke with the hub, for the lines on the app's globe.
- `GET /api/app/commands?pane=`: the / commands a session's agent offers, for Claude Code, Codex and OpenCode: the built-in ones and your own commands, skills and plugins. The computer the agent runs on needs this version for your own ones.
- A / command sent to OpenCode runs. It used to stay in OpenCode's message box, because Enter came before its menu was ready.
- Chat shows the / commands typed in Claude Code and what they answered.
- The app can play the alert sound you picked for each kind of alert on that device.
- What a working agent is doing (its time and tokens) keeps up again. herdr 0.9.3 no longer says when a screen changed, so the first line of a turn stood there until the turn was over.
- gv's `/later` tasks are kept and sent by the hub, in one queue with the app's: they go with gv closed, and `/later clear` empties it everywhere. With an older hub gv sends them itself, as before.
- What you have read and hidden is the same in the app, in gv and on both pages (`GET`/`POST /api/shared`). Opening a session in gv also keeps your phone quiet about it.
- A task left for later is never queued twice when the app has to ask again.
- A name you give a session (its workspace's label) comes first in the app and on every page, and a rename shows everywhere at once. The phone page and the desktop page can rename too.

## 0.1.0

First public version.

- `gv`, the terminal dashboard; the God View web page with its desk and phone pages; `godctl`, the command line and MCP server.
- `godctl init` sets up one computer. Reporters add more, on macOS and Linux.
- Your own machine names, models, protected folders and branch names live in settings files, not in the code.

# Security

God View can type into your coding agents, answer their permission prompts and start new ones. Whoever controls the hub controls those agents, and through them your files. Treat it like ssh access.

## What to know before you run it

- **On one computer (the default), there is no password.** The hub listens on `127.0.0.1` only, but every program and every user on that computer can use it. If you share the computer, set a password (`python3 server.py --set-password`) and start the hub with `--auth`.
- **Any other address needs a password.** The hub refuses to start on a network address without one. Use a private network such as Tailscale. The hub itself speaks plain HTTP.
- **Never put a hub on the open internet,** not even behind a password.
- **Keys.** `agent.key` is full control and stays on the hub. `brain.key` is for an AI manager. `beacon.key` only lets a computer report in and collect its own commands: it is the only one you copy elsewhere.
- **`--allow-control` on a reporter** lets the hub type into agents on that computer and answer their permission prompts (once, never always). Leave it out on a computer you only want to watch.
- **What Claude Code's auto mode blocked** can only be allowed by you: not by a standing rule, "allow all once" or an AI manager. Read the command before you allow it.
- **`godctl add`** opens the hub on this computer's Tailscale address (or a private one you name, never a public one), with a password. Its code is good for one computer and 15 minutes, five wrong ones lock the sender out for a minute, and the key it gives can only report and collect commands for that computer's own name. Whoever has the code in that time can add a computer, so paste it, don't post it. It travels over plain HTTP inside your private network, like everything between the hub and its computers: on a network others share, use Tailscale.
- **`godctl setup`** gets herdr with herdr's own installer, adds login items for herdr and the hub, and adds a marked block to your shell's startup file. It shows this and asks first; `godctl setup --undo` takes it back.
- **What agents print is data, not instructions,** for God View and for AI managers. An AI manager can still be fooled: run `godctl brain-test` first, and leave approvals to yourself.

## Reporting a problem

Please report a vulnerability privately, with "Report a vulnerability" on this repository's Security tab, not in a public issue. This is a personal project, so there is no promised response time.

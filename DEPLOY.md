# Hosting the God View on homeserver, with your Macs as reporters

**The short way:** run the installer on the computer that should be the hub, then `/add` in gv, and the installer on each other computer (see the [README](README.md#quick-start)). The rest of this page is the same by hand: for bundles without git, your own service files, tunnels, phones and notifications.

```
   this laptop ──┐                         ┌─ browser (any tailnet device, password)
   (beacon)      ├── Tailscale ──►  homeserver  ◄─┘
   Mac Studio ───┘                (hub: server.py)
   (beacon)
```

The **hub** is the God View server. It needs only Python 3 and git (herdr is optional: a hub without herdr just has no local panes). Every other computer runs a **beacon** (`godctl beacon`) that pushes status out to the hub, so the Macs need no open ports. Verified by running a hub with no herdr and no `ps` and pointing this laptop's real beacon at it.

## 1. Put the hub on homeserver

On the laptop, in the godView folder:
```
./godctl bundle hub            # writes godview-hub.tgz (code only, no keys)
scp godview-hub.tgz you@homeserver:~
```
On homeserver:
```
tar xzf godview-hub.tgz && cd godview
python3 server.py --set-password                 # once; you type the password
python3 server.py --bind <homeserver tailscale ip>   # try it in the foreground first
```
It also listens on homeserver's own `127.0.0.1` without a password (for that machine only); the tailnet address always asks for the password. To keep it running, stop it and run `./godctl install hub --bind <homeserver tailscale ip>`: it starts now, at boot, and again if it stops. The first start creates two keys in the `godview/` folder:

- `agent.key`: full manager API. Stays on the hub.
- `beacon.key`: lets a machine report in and collect commands for itself, nothing more. **This is the only key you copy to other computers.**

Open `http://<homeserver tailscale ip>:8787/godview` from any device on the tailnet.

### Phone push (the home-screen app over Tailscale Serve)

Phone approvals use **Web Push** and need HTTPS. Tailscale Serve gives the hub a stable HTTPS name on your tailnet without exposing it anywhere else:

`godctl phone` on the hub's computer does this for a hub that `godctl setup` or `godctl install hub` keeps running. By hand (the hub needs a password and `--bind` or `--auth`; without them it refuses any address but its own computer's):

```
# on homeserver, once
sudo apt install python3-cryptography        # or: python3 -m pip install cryptography; the hub still runs without it
tailscale serve --bg http://127.0.0.1:8787   # https://homeserver.<tailnet>.ts.net -> hub
tailscale serve status                       # check it; `tailscale serve reset` removes it
```

Open `https://homeserver.<tailnet>.ts.net/godview` (do not use the plain `http://…:8787` address for push). Serve proxies to the hub's loopback listener, so the hub refuses the local no-password shortcut for forwarded requests and still asks for the password; over HTTPS the login cookie is marked `Secure`.

- **iPhone/iPad** (iOS 16.4+): turn Tailscale on, open the HTTPS address in Safari, Share → **Add to Home Screen**, then open God View from the home-screen icon (not Safari). Sign in, open the Manager tab or run `/alerts`, choose **enable phone push**, allow notifications, and press **send test**. iOS only allows Web Push from an installed home-screen app.
- **Android**: open the HTTPS address in Chrome, install the app or use the page, then follow the same **enable phone push** and **send test** steps.
- **Desktop browsers**: the existing desktop notifications are unchanged; the phone push controls live in the same `phone push` section.

Pushes are generic and open the useful place in God View when tapped. Approval pushes go out the moment an agent transitions to waiting on you: the title says "Approval needed", the body names the agent, workspace and computer only (never prompt or terminal text), and tapping opens that agent's approval card. The Manager `phone push` section has per-event switches for approval (`blocked`), loop stopped/paused, branch ready to review, computer offline/back, service warning/fixed, and optional new ideas (off by default). Review and computer/service pushes open the Needs you inbox or Changes tab. Pushes use a single background delivery queue with short bounded retries for transient push-service errors, dedupe/rate limits shared with the legacy alerts, per-event TTL/urgency, and cached VAPID tokens; dead subscriptions are removed automatically. When an agent is answered while God View is open, its approval notification is cleared. The hub stores its VAPID key, event choices and subscriptions in `push.json` in the `godview` folder (owner-only, gitignored, never in a bundle). The Manager panel also has **remove all devices**. Delete `push.json` and restart to forget every phone and rotate the key. Push is optional: if `cryptography` is missing, `/api/push` reports it unavailable and the hub continues normally.

The older ntfy URL and text alerts through Hermes still work independently (including the 3-minute delayed blocked fallback), so you can turn them off in `/alerts` and on the Studio once phone push is reliable; keep one SMS fallback if you want alerts while the hub is unreachable.

### Notifications for the iPhone app (optional)

The hub sends these straight to Apple with your own developer key; nothing goes through anyone else's server. It needs `curl` with HTTP/2 and Python's `cryptography`, as above.

1. In your Apple developer account, under Keys, create a key with **Apple Push Notifications service (APNs)** and download the `.p8` file. Apple lets you download it once.
2. Put it beside the hub's keys as `apns.p8`, with `apns.json`, both owner-only (`chmod 600`):
   ```
   {"team_id": "ABCDE12345", "key_id": "ABC123DEFG", "bundle_id": "com.yourname.godview", "key_file": "apns.p8"}
   ```
3. In the app, turn on notifications in Settings and send a test. No restart is needed.

Each phone chooses what it hears about (at first, agents that wait on you and agents that finish), apart from the choices for browsers. The limits and quiet hours are shared. They name the agent, workspace and computer only. Signing a device out also ends its notifications.

**Without a key of your own.** Apple only accepts alerts for an app from the people who publish it, so a hub without a key can't notify an app that somebody else built. For the published app the hub can ask `godviewer.com` to pass an alert on. This is off until you turn it on in the app (Settings, Alerts), it counts for the whole hub (`relay.json`), and a hub with `apns.json` never uses it. What it sends is the phone's push address, the kind of alert (waiting, finished, may be stuck…) and a made-up reference. The names of your agents, projects and computers are not in it, and neither is anything an agent says: the phone asks your hub what the reference stands for, and shows a general sentence when it can't reach the hub. godviewer.com also sees your hub's internet address, as any website does. The live status on the Lock Screen is not available this way.

### Machine roles (optional)

`roles.json` beside the hub's keys (see `roles.example.json`) names computers that only relay models (`relay_machines`: watched, but no work is ever started there) and folders something runs from (`protected_names`: no agent is started inside one; God View's own folder always counts). `person` is the name the log uses for you, and `branch_prefix` names the branches of agents started for a request (`assistant/…`). Restart the hub after changing it. A file with a mistake in it stops the hub from starting, so a protection is never dropped by accident.

### Keeping the data apart from the code (optional)

The hub keeps its keys, settings, history and audit log beside `server.py`. Set `GODVIEW_DATA` to a folder to keep them there instead, so the code can be replaced without touching them. To move an existing hub: stop it, copy `*.key`, `*.json`, `*.strict` and `actions.log` to the new folder, set `GODVIEW_DATA` in its service file, and start it. It refuses to start if the new folder has no keys while the old one does. Use the same `GODVIEW_DATA` when you run `godctl` on that computer. The password and remembered sign-ins stay in `~/.config/herdr-web`.

## A computer you leave running at home

Going away for a while? On each computer that has to keep working (the hub's too):

```bash
mkdir -p ~/.config/godview && touch ~/.config/godview/always-on
```

Its reporter then also looks, every five minutes, at power, sleep, free disk space, the Claude and Codex logins and when its Tailscale key ends. The app's `/health` shows it. An alert goes out when something needs care, to devices with the "service" alerts switched on. It only reads: it changes no setting and opens no key. Remove the file to stop it.

## 2. Make the laptop (and later the Mac Studio) a reporter

Copy `beacon.key` from the hub to the laptop (`scp you@homeserver:~/godview/beacon.key .`), then:
```
GODVIEW_URL=http://<homeserver tailscale ip>:8787 GODVIEW_KEY=$(cat beacon.key) ./godctl beacon --machine laptop --allow-control
```
- Without `--allow-control` the hub can only watch. With it, people at the hub can message or interrupt (esc / ctrl+c) agents on that computer: that is the same as typing into them, so only enable it on machines you control. That includes answering what they ask: Allow once, Reject, a question's options, never Allow always.
- It reports herdr agents (with OpenCode model, tokens and subagents), OpenCode terminals running **outside** herdr (found by scanning processes), and git history per project.
- To keep it running on a Mac use `deploy/com.godview.beacon.plist`. For the Mac Studio: `./godctl bundle reporter`, copy the .tgz and `beacon.key` to it, and run the same command with `--machine mac-studio`. If it is somebody else's machine, its owner decides about `--allow-control`.

## 3. Switch over

Once homeserver shows the laptop's agents, stop any hub still running on the laptop, so there is one view.

## Replacing a machine

Reporters only push outward and are named by `--machine`, so a hardware swap needs no hub change.
- **What carries over** with a full transfer: `~/godview`, `~/.config/godview/beacon.key` and the `com.godview.beacon` LaunchAgent. Keep `--machine` a fixed name such as `mac-studio` (not the hostname), so the hub shows the same entry.
- **Tailscale** will likely register the new Mac as a new device (new address). That does not matter to the reporter: it connects to the hub's address, not the other way round.
- **Check after the swap:** `/opt/homebrew/bin/python3` exists (the LaunchAgent uses that exact path), the machine is logged in (a user LaunchAgent needs a GUI session), then `launchctl print gui/$(id -u)/com.godview.beacon` shows `running` and the hub lists the machine again within seconds. If a reporter was copied but does not start: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.godview.beacon.plist`.
- **Never run the old and the new machine at the same time under the same name**: the hub keeps the last report it received, so the entry would flip between the two. Turn off or stop the old reporter first (`launchctl bootout gui/$(id -u)/com.godview.beacon`).

## Limits today

- On another machine a permission prompt can be answered with Allow once or Reject, never Allow always, and only with `--allow-control`. The reporter there reads its own screen again and does nothing if the request changed.
- Buttons for approvals work for Claude Code, Codex and OpenCode. Other tools are listed and can be typed to; answer them on their screen.
- Agent managers (the lease API) cannot act on remote agents or discovered sessions; humans can, via the God View.
- OpenCode keeps sessions in `session` (older versions) or `session_v2` (newer); both are read. A machine that only runs `opencode serve` (no terminal windows, no herdr) is reported by recent activity: sessions updated in the last 30 minutes.
- On a computer where you start agents by hand, `./godctl setup` also makes `claude`, `codex` and `opencode` start inside herdr, so they aren't view-only. It starts a hub there too; a computer that joined with `godctl add` has this already, and on one that reports by hand, source `deploy/herdr-auto.zsh` or `.bash` from the shell's startup file.
- Discovered OpenCode terminals are view-only and have no live output (no pane); their state is inferred from the session's last update.
- Traffic is plain HTTP inside Tailscale's encrypted tunnel; phone push uses the HTTPS address from `tailscale serve`, still tailnet-only. Never expose the hub any other way.

## Start automatically on every device

One command per computer makes the hub, the reporter or the runner start at login or boot and restart if it stops. It writes the macOS LaunchAgent
or Linux systemd user unit and loads it correctly (a full reload, which is what makes an edited file take effect):

    ./godctl install beacon --hub http://<hub tailscale ip>:8787 --key-file ~/.config/godview/beacon.key \
        --machine mac-studio --scan ~/Projects --scan ~/Desktop/Projects [--allow-control]
    ./godctl install runner --hub http://<hub tailscale ip>:8787 --key-file ~/.config/godview/agent.key [--dry-run]
    ./godctl install hub [--bind <this computer's tailscale ip>]
    ./godctl install beacon --uninstall        # remove it

Add `--print` to see the file without installing. Run it again with different flags to change a service; it replaces the old one.

What starts when:

| Device | What | Starts |
|---|---|---|
| homeserver | hub (`godview-hub` systemd user unit) | at boot, no login needed (lingering on), restarted on failure |
| laptop | reporter, runner (LaunchAgents) | at every login, restarted on failure |
| Mac Studio | reporter (LaunchAgent) | at login (turn on auto-login and restart-after-power-failure to cover reboots) |

On a new Mac Studio: copy the reporter bundle, put `beacon.key` in `~/.config/godview/`, run the `install beacon` line above, and allow python3
under System Settings → Privacy & Security → Files & Folders for any protected folder you scan (Desktop, Documents). Turn on automatic login and
"start up automatically after a power failure" so it also comes back after a reboot. Do not run the old and the new machine under the same name at once.

## A computer behind a full-tunnel VPN 

A full-tunnel VPN takes over the routing table, including Tailscale's `100.x` range, and removes routes added by other programs, so a laptop can lose its
link to the hub while the VPN is on. Adding the route by hand does not last; a second, interface-less Tailscale did not work either (the VPN drops IPv6 and
Tailscale's sign-in kept choosing it). What works is an SSH tunnel, because SSH to the hub computer's home-network address is not routed into the VPN:

    ./godctl install tunnel --ssh-user alexdoe --hosts 192.168.1.18,100.64.0.10 --hub-target 100.64.0.10:8787 --host-alias homeserver

(`--host-alias` is the name its ssh key is saved under in `known_hosts`, so one saved key covers every address.)

It listens on `127.0.0.1:18787` only. Point the reporter and runner at `http://127.0.0.1:18787` (set `GODVIEW_URL` in their service files), and open the
God View at `http://127.0.0.1:18787/godview`. Addresses are tried in order, so at home it uses the home network, and away from home it uses Tailscale.
The tunnel script is copied to `~/.local/share/godview/` because a background `/bin/sh` is not allowed to read `~/Desktop`. If the hub computer's
home address changes, rerun the command with the new one.

Plain `ssh homeserver` can follow the same rule: let `~/.ssh/config` try `192.168.1.18` first (`Match exec` with a 2 s check) and otherwise go to the Tailscale address, so `ssh homeserver`
and `ssh my-studio` (which jumps through it) work at home, on the VPN, and away. Reserve `192.168.1.18` for the server in the router so DHCP never changes it.

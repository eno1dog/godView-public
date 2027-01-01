"""What the phone and tablet app keeps the same on every device, and how a device hears at once that something changed.

Shared: which agents you have looked at and when, which you hid or snoozed, and messages you have half written. What you read,
hid and snoozed is kept in one owner-only file. Half-written messages stay in memory: they are gone after a hub restart, and never logged,
and are kept the same for the app, the pages and gv. Only that one was emptied is kept in the file, so a device that slept through
a restart still hears that its words were sent.
"""
import json
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path

MAX_ITEMS = 500
MAX_DRAFTS = 50
DRAFT_MAX = 20_000
DRAFT_TTL = 7 * 86400
EMPTIED_TTL = 30 * 86400
OPENED_TTL = 7 * 86400
SNOOZE_MAX = 60 * 86400


class SyncError(ValueError):
    pass


def _pane(x):
    if not isinstance(x, str) or not 0 < len(x) <= 200 or not x.isprintable():
        raise SyncError("bad agent id")
    return x


def _when(x, now):
    """A time from a device, never later than now: one wrong clock must not mark future work as read."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise SyncError("bad time")
    try:
        v = float(x)
    except (OverflowError, ValueError):
        raise SyncError("bad time")
    if not math.isfinite(v) or v < 0:
        raise SyncError("bad time")
    return min(v, now)


def _group(changes, key, limit):
    d = {} if changes.get(key) is None else changes[key]
    if not isinstance(d, dict) or len(d) > limit:
        raise SyncError(f"bad {key}")
    return d


def _newest(d, limit, by):
    return dict(sorted(d.items(), key=by)[-limit:])


class Shared:
    def __init__(self, path=None):
        self.path, self._lock = Path(path) if path else None, threading.Lock()
        self.rev = 0
        self._cleared, self._opened, self._hidden, self._drafts = 0.0, {}, {}, {}
        self._sent = {}                                  # agent id -> {"text", "t"}: the last message that reached it, in memory only
        self._away = 0.0                                 # up to when the news was last put away on any device
        self._undone = {}                                # session id -> [[from, to], ...] in ms: said, and then taken back
        self.carry_on = False                            # when a plan limit ends, agents that stopped at it go on by themselves
        self._snoozed = {}                               # agent id -> {"until", "folder"}: out of the list till then, unless it needs you
        self._pinned = {}                                # agent id -> its folder: on top of the list, in the order they were pinned
        if self.path:
            self._load()

    def _load(self):
        try:
            d = json.loads(self.path.read_text())
            self._cleared = float(d["cleared"])
            self._opened = {str(k): float(v) for k, v in d["opened"].items()}
            self._hidden = {str(k): str(v) for k, v in d["hidden"].items()}
            self._away = float(d.get("away") or 0)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._cleared, self._opened, self._hidden, self._away = 0.0, {}, {}, 0.0
            return
        self.carry_on = d.get("carry_on") is True
        try:
            gone = {str(k): {"text": "", "by": v["by"] and str(v["by"]), "rev": 1, "t": float(v["t"])} for k, v in d.get("emptied", {}).items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            gone = {}
        self._drafts, self.rev = gone, 1 if gone else 0
        try:                                             # not in a file from before snoozing
            self._snoozed = {str(k): {"until": float(v["until"]), "folder": str(v["folder"])} for k, v in d.get("snoozed", {}).items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            self._snoozed = {}
        p = d.get("pinned")
        self._pinned = {str(k): str(v) for k, v in p.items()} if isinstance(p, dict) else {}
        try:
            self._undone = {str(k): [[float(a), float(b)] for a, b in v] for k, v in d.get("undone", {}).items()}
        except (ValueError, TypeError, AttributeError):
            self._undone = {}

    def _save_locked(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"cleared": self._cleared, "opened": self._opened, "hidden": self._hidden, "snoozed": self._snoozed, "pinned": self._pinned, "undone": self._undone, "carry_on": self.carry_on, "away": self._away,
                           "emptied": {k: {"by": v["by"], "t": v["t"]} for k, v in self._drafts.items() if not v["text"]}}, f)
            os.replace(tmp, self.path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise

    def merge(self, changes, device, now):
        """Take in one device's changes. Read marks only move forward; for the rest the last change wins. Nothing is
        taken if any part of it is wrong."""
        if not isinstance(changes, dict):
            raise SyncError("bad changes")
        opened = {_pane(k): _when(v, now) for k, v in _group(changes, "opened", MAX_ITEMS).items()}
        cleared = _when(changes.get("cleared") or 0, now)
        away = _when(changes.get("away") or 0, now)
        hidden = {_pane(k): v for k, v in _group(changes, "hidden", MAX_ITEMS).items()}
        if not all(v is None or isinstance(v, str) and len(v) <= 1000 for v in hidden.values()):
            raise SyncError("bad hidden")
        pinned = {_pane(k): v for k, v in _group(changes, "pinned", MAX_ITEMS).items()}
        if not all(v is None or isinstance(v, str) and len(v) <= 1000 for v in pinned.values()):
            raise SyncError("bad pinned")
        snoozed = {_pane(k): v for k, v in _group(changes, "snoozed", MAX_ITEMS).items()}
        for v in snoozed.values():
            if v is not None and not (isinstance(v, dict) and isinstance(v.get("folder"), str) and len(v["folder"]) <= 1000 and not isinstance(v.get("until"), bool)
                                      and isinstance(v.get("until"), (int, float)) and 0 <= v["until"] <= now + SNOOZE_MAX):
                raise SyncError("bad snoozed")
        carry = changes.get("carry_on")
        if carry is not None and not isinstance(carry, bool):
            raise SyncError("bad carry_on")
        drafts = {_pane(k): v for k, v in _group(changes, "drafts", MAX_DRAFTS).items()}
        if not all(isinstance(v, str) and len(v) <= DRAFT_MAX for v in drafts.values()):
            raise SyncError("bad drafts")
        raw_typed = changes.get("typed")                # agent id -> when its words were last changed there
        typed = {}
        if isinstance(raw_typed, dict):                 # an app from before this sends no map (or "no"): ignored
            for k, v in raw_typed.items():
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise SyncError("bad typed")
                try:
                    at = float(v)
                except (OverflowError, ValueError):
                    raise SyncError("bad typed")
                if not math.isfinite(at) or at < 0:
                    raise SyncError("bad typed")
                typed[_pane(k)] = min(at, now)
        with self._lock:
            late = {}
            for k, v in drafts.items():                  # words a sleeping device still had to pass on, but that were sent since
                sent, at = self._sent.get(k), typed.get(k)
                if v and sent and isinstance(at, (int, float)) and at <= sent["t"] and sent["text"].startswith(v.strip()):
                    late[k] = ""                         # said again, to that device too
            old = self._cleared, self._opened, self._hidden, self._snoozed, self.carry_on, self._away, list(self._pinned.items())
            self.carry_on = self.carry_on if carry is None else carry
            self._cleared = max(self._cleared, cleared)
            self._away = max(self._away, away)
            self._opened = {k: v for k, v in {**self._opened, **{k: max(v, self._opened.get(k, 0)) for k, v in opened.items()}}.items() if now - v < OPENED_TTL}
            self._opened = _newest(self._opened, MAX_ITEMS, lambda kv: kv[1])
            rest = {k: v for k, v in self._hidden.items() if k not in hidden}
            self._hidden = dict(list({**rest, **{k: v for k, v in hidden.items() if v is not None}}.items())[-MAX_ITEMS:])
            pins = {k: v for k, v in {**self._pinned, **pinned}.items() if v is not None}      # one that is pinned already keeps its place
            self._pinned = dict(list(pins.items())[-MAX_ITEMS:])
            naps = {**self._snoozed, **{k: v and {"until": float(v["until"]), "folder": v["folder"]} for k, v in snoozed.items()}}
            self._snoozed = _newest({k: v for k, v in naps.items() if v and v["until"] > now}, MAX_ITEMS, lambda kv: kv[1]["until"])
            kept = old != (self._cleared, self._opened, self._hidden, self._snoozed, self.carry_on, self._away, list(self._pinned.items()))
            if kept:
                try:
                    self._save_locked()
                except OSError:
                    self._cleared, self._opened, self._hidden, self._snoozed, self.carry_on, self._away, pins = old
                    self._pinned = dict(pins)
                    raise
            # one that was emptied counts even if nothing was known of it: another device may have the words from before a restart
            new = {k: v for k, v in drafts.items() if k not in late and (k not in self._drafts or v != self._drafts[k]["text"])}
            if kept or new or late:
                self.rev += 1
            self._write_locked(late, None, now)
            self._write_locked(new, device, now)
            return self.rev

    def _write_locked(self, new, device, now):
        was = {k for k, v in self._drafts.items() if not v["text"]}
        for k, v in new.items():
            self._drafts[k] = {"text": v, "by": device, "rev": self.rev, "t": now}      # an emptied one is kept too, so it empties elsewhere
        self._drafts = _newest({k: v for k, v in self._drafts.items() if now - v["t"] < (DRAFT_TTL if v["text"] else EMPTIED_TTL)}, MAX_DRAFTS, lambda kv: (kv[1]["rev"], kv[1]["t"]))
        if was != {k for k, v in self._drafts.items() if not v["text"]}:
            try:
                self._save_locked()
            except OSError:
                pass                                     # it still holds until the next restart

    def sent(self, pane, text, began, now):
        """A message reached an agent, from wherever. Its half-written copy goes on every device, also if the one that sent it was put
        away before it could say so. Not what was begun after it was sent, and not words that are something else."""
        text = str(text or "").strip()
        with self._lock:
            self._sent[pane] = {"text": text, "t": began}
            self._sent = _newest(self._sent, MAX_DRAFTS, lambda kv: kv[1]["t"])
            d = self._drafts.get(pane)
            if not d or not d["text"].strip() or d["t"] > began or not text.startswith(d["text"].strip()):
                return False
            self.rev += 1
            self._write_locked({pane: ""}, None, now)
            return True

    def take_back(self, session, start, end):
        """What was said in a session between these times (ms) doesn't count any more."""
        with self._lock:
            spans = [*self._undone.pop(session, []), [float(start), float(end)]][-40:]
            self._undone = dict(list({**self._undone, session: spans}.items())[-MAX_ITEMS:])
            self.rev += 1
            self._save_locked()

    def undone(self, session):
        with self._lock:
            return [list(x) for x in self._undone.get(session, [])]

    def forget(self, pane):
        """An agent was ended: nothing kept about its pane id (hidden, snoozed, opened, half-written message) may reach the next one that gets the id."""
        with self._lock:
            had = any(pane in d for d in (self._hidden, self._opened, self._snoozed, self._pinned, self._drafts))
            for d in (self._hidden, self._opened, self._snoozed, self._pinned, self._drafts):
                d.pop(pane, None)
            if had:
                self.rev += 1
                try:
                    self._save_locked()
                except OSError:
                    pass
        return had

    def touch(self):
        """Something else every device should hear about has changed."""
        with self._lock:
            self.rev += 1

    def is_snoozed(self, pane, now, folder=""):
        """If the folder changed, a new session has reused the id."""
        with self._lock:
            nap = self._snoozed.get(pane)
        return bool(nap and nap["until"] > now and (not folder or not nap["folder"] or nap["folder"] == folder))

    def view(self):
        with self._lock:
            return {"rev": self.rev, "cleared": self._cleared, "away": self._away, "opened": dict(self._opened), "hidden": dict(self._hidden),
                    "snoozed": {k: dict(v) for k, v in self._snoozed.items()}, "carry_on": self.carry_on,
                    "pinned": dict(self._pinned), "pin_order": list(self._pinned),
                    "drafts": {k: {x: v[x] for x in ("text", "by", "rev")} for k, v in self._drafts.items()}}


def signature(panes, prompts=None, names=None):
    """What a list of agents shows that is worth telling a device about at once. Many agents put a moving spinner in
    front of their title, so only its words count. `names`: the workspaces, whose labels are the names people give."""
    out, label = [], {w.get("workspace_id"): str(w.get("label") or "") for w in names or [] if isinstance(w, dict)}
    for p in panes or []:
        if isinstance(p, dict) and p.get("agent_status"):
            out.append((str(p.get("pane_id")), str(p.get("agent_status")), re.sub(r"^\W+", "", str(p.get("terminal_title") or p.get("title") or "")),
                        p.get("revision") if p.get("agent_status") == "blocked" else None, label.get(p.get("workspace_id"), ""), tuple(j["id"] for j in p.get("running") or [])))
    return tuple(sorted(out, key=repr)), tuple(sorted((k, str(v.get("sig"))) for k, v in (prompts or {}).items()))


class Named:
    """The names people set through the hub, by workspace, so that one counts even when it only repeats the folder."""
    LIMIT = 300

    def __init__(self, path=None):
        self.path, self._lock, self._of = Path(path) if path else None, threading.Lock(), {}
        try:
            self._of = {str(k): str(v) for k, v in json.loads(self.path.read_text()).items()} if self.path else {}
        except (OSError, ValueError, AttributeError):
            pass

    def set(self, workspace, label):
        with self._lock:
            self._of.pop(workspace, None)
            self._of = dict([*self._of.items(), (workspace, " ".join(str(label).split()))][-self.LIMIT:])
            if not self.path:
                return
            tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
            try:
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                    json.dump(self._of, f)
                os.replace(tmp, self.path)
            except OSError:                               # the name itself is set: only this note about it is lost with a restart
                tmp.unlink(missing_ok=True)

    def forget(self, key):
        """A name that belonged to a pane that is gone: the id may be reused, the name must not be."""
        with self._lock:
            if key not in self._of:
                return False
            del self._of[key]
            if self.path:
                tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
                try:
                    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                        json.dump(self._of, f)
                    os.replace(tmp, self.path)
                except OSError:
                    tmp.unlink(missing_ok=True)
            return True

    def view(self):
        with self._lock:
            return dict(self._of)


class Front:
    """Which devices have the app in front of somebody right now, so that an alert rings only there."""
    SEEN_S = 15                  # a device in use asks at least every ten seconds
    TOUCH_S = 180                # left lying open counts as put down after this long without a touch

    def __init__(self):
        self._lock, self._of = threading.Lock(), {}      # device id -> (last heard, last touched)

    def seen(self, device, idle, now):
        """`idle`: seconds since somebody touched it."""
        with self._lock:
            self._of[device] = (now, now - max(0.0, idle))

    def left(self, device):
        with self._lock:
            self._of.pop(device, None)

    def devices(self, now):
        with self._lock:
            return {d for d, (heard, touched) in self._of.items() if now - heard <= self.SEEN_S and now - touched <= self.TOUCH_S}

    def touched(self, now):
        """When any device was last touched, as far as is known."""
        with self._lock:
            return max((t for _, t in self._of.values()), default=0.0)


class Live:
    """A tag that changes when any agent does. However many devices wait, the computers are looked at once per `every`
    seconds, and never while nobody waits."""

    def __init__(self, look, shared, every=0.4, clock=time.monotonic, sleep=time.sleep):
        self.look, self.shared, self.every, self.clock, self.sleep = look, shared, every, clock, sleep
        self._boot, self._lock = secrets.token_hex(4), threading.Lock()
        self._at, self._sig, self._n, self._acts, self._looking = None, None, 0, 0, False

    def acted(self):
        """Someone just did something from a device or a page: the others should look now."""
        with self._lock:
            self._acts += 1

    def agents(self):
        with self._lock:
            tag = f"{self._boot}.{self._n}.{self._acts}"
            mine = not self._looking and (self._at is None or self.clock() - self._at >= self.every)
            if mine:
                self._looking = True
            else:
                return tag
        sig = None
        try:
            sig = self.look()                              # never under the lock: waiters must not queue behind a slow look
        finally:
            with self._lock:
                self._looking = False
                self._at = self.clock()
                if sig is not None and sig != self._sig:          # None: this look failed, which is not news
                    self._sig, self._n = sig, self._n + 1
                tag = f"{self._boot}.{self._n}.{self._acts}"
        return tag

    def wait(self, agents, rev, seconds):
        """The current (agents, rev), as soon as either differs from what the device has, or after `seconds`."""
        end = self.clock() + seconds
        while True:
            now = self.agents(), f"{self._boot}.{self.shared.rev}"
            if now != (agents, rev) or self.clock() >= end:
                return now
            self.sleep(max(0.01, min(self.every, end - self.clock())))

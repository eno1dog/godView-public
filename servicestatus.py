"""Small status notes that other tools on a computer leave for the God View. Standard library only.

A tool (for example the work VPN helper on the agent VM) writes ~/.cache/godview/service-<name>.json every minute or so:
    {"name": "work VPN", "state": "ok" | "warn" | "bad" | "info", "text": "up 11h · signs out in about 13h", "url": "http://…/sign-in", "t": 1794940000}
The reporter sends them with its status; the hub shows them in the Changes tab and raises an alert when one turns warn or bad. A note that has not
been refreshed for ten minutes is shown as stale, so a dead helper is noticed too.
"""
import json
import re
import time
from pathlib import Path

DIR = Path.home() / ".cache" / "godview"
STATES = ("ok", "warn", "bad", "info")
STALE_S = 600
MAX_NOTES = 16


def collect(directory=None, now=None):
    """The notes in the folder, as plain bounded dicts (unreadable or oversized files are skipped)."""
    now = now if now is not None else time.time()
    out = []
    try:
        files = sorted(Path(directory or DIR).glob("service-*.json"))[:MAX_NOTES * 2]
    except OSError:
        return []
    for f in files:
        try:
            if f.stat().st_size > 4000:
                continue
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        row = clean_note(d, now)
        if row:
            out.append(row)
    return out[:MAX_NOTES]


def clean_note(d, now=None):
    """One note forced into bounded plain values, or None. `age` is how old it is; past STALE_S it counts as stale."""
    now = now if now is not None else time.time()
    try:
        name = " ".join(str(d["name"]).split())[:40]
        if not name:
            return None
        url = str(d.get("url") or "")
        t = float(d.get("t") or 0)
        age = max(0, int(now - t)) if t else STALE_S + 1
        state = d.get("state") if d.get("state") in STATES else "info"
        text = " ".join(str(d.get("text") or "").split())[:140]
        if age > STALE_S and state != "bad":
            state, text = "warn", f"no update for {age // 60} min" + (f" (last: {text})" if text else "")
        return {"name": name, "state": state, "text": text, "age": age,
                "url": url[:300] if re.match(r"^https?://[^\s<>\"']+$", url) else ""}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def clean_report(rows):
    """Notes pushed by a reporter, re-validated on the hub."""
    out = []
    for r in (rows if isinstance(rows, list) else [])[:MAX_NOTES]:
        c = clean_note(dict(r, t=time.time() - int(r.get("age") or 0)) if isinstance(r, dict) else None)
        if c:
            c["age"] = max(0, min(int(r.get("age") or 0), 10**7))
            out.append(c)
    return out

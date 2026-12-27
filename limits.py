"""When a plan limit ends, read from what the agent itself says on its screen.

Claude Code:  You've hit your session limit · resets 3:45pm          (also "resets Mon 12:00am", or a zone in brackets)
Codex:        You've hit your usage limit. ... try again at 3:40 PM.  (another day: "at Dec 14th, 2026 9:00 AM.")

Claude Code mostly waits and carries on by itself ("Continuing automatically at 3:45pm"). look() says so, and then nobody else should. When a
person cancelled that wait, or its menu is open, there is nothing to do here either.

The time is read on the computer the agent runs on, in its time zone. It only counts when it is the last thing the agent said:
a chat about limits is not a limit. Standard library only."""
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MOST_S = 8.5 * 86400                    # nothing resets later than in about a week
AFTER = 8                               # lines that may follow it: the agent's own input box and status line
HIT = re.compile(r"^(?:You['’]ve hit your (?:[A-Za-z0-9-]+ )?limit|Usage limit reached · limit resets)\b")
ITSELF = re.compile(r"^Continuing (?:automatically at|shortly)\b")
LEAVE = re.compile(r"^(?:Automatic continue cancelled|Usage limit reset\b)|Wait here, then continue automatically")
WHEN = re.compile(r"(?:resets(?: at| on)?|try again (?:at|on)) (?:(?P<day>Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,? (?:at )?|"
                  r"(?P<month>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* (?P<date>\d{1,2})(?:st|nd|rd|th)?(?:,? (?P<year>\d{4}))?,? (?:at )?)?"
                  r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))? ?(?P<half>am|pm)\b(?: \((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+-]+)*)\))?", re.I)
DAYS, MONTHS = "mon tue wed thu fri sat sun".split(), "jan feb mar apr may jun jul aug sep oct nov dec".split()


def _bare(line):
    return re.sub(r"\s+", " ", line.strip(" \t\xa0│┃|╭╮╰╯─━═⎿└├●⏺•■▪◆*⚠!✗✕›»")).strip()


def when(text, began):
    """The time in `text` as seconds since 1970, counted from `began` (when it was said), or None."""
    m = WHEN.search(text)
    if not m or not 1 <= int(m["h"]) <= 12 or int(m["m"] or 0) > 59:
        return None
    zone = None
    if m["zone"]:
        try:
            zone = ZoneInfo(m["zone"])
        except (KeyError, ValueError, OSError):
            return None
    start = datetime.fromtimestamp(began, zone)
    t = start.replace(hour=int(m["h"]) % 12 + (12 if m["half"].lower() == "pm" else 0), minute=int(m["m"] or 0), second=0, microsecond=0)
    floor = start.replace(second=0, microsecond=0)
    try:
        if m["month"]:
            t = t.replace(year=int(m["year"] or start.year), month=MONTHS.index(m["month"].lower()) + 1, day=int(m["date"]))
            if not m["year"] and t < floor - timedelta(days=180):
                t = t.replace(year=t.year + 1)
        elif m["day"]:
            t += timedelta(days=(DAYS.index(m["day"].lower()) - t.weekday()) % 7)
            t += timedelta(days=7) if t < floor else timedelta()
        elif t < floor:
            t += timedelta(days=1)
    except ValueError:                                        # February 30
        return None
    out = t.timestamp()
    return out if began - 60 <= out <= began + MOST_S else None


def look(lines, began):
    """{"until", "auto": it carries on by itself} for an agent that stopped at a limit, or None."""
    rows = [_bare(str(x)) for x in lines or []]
    t = until(lines, began)
    return None if t is None or any(LEAVE.search(r) for r in rows) else {"until": t, "auto": any(ITSELF.match(r) for r in rows)}


def until(lines, began):
    """When the limit ends that the agent stopped at, or None. `lines`: the end of its screen; `began`: since when it is quiet."""
    rows = [x for x in (_bare(str(x)) for x in lines or []) if x]
    for i in range(len(rows) - 1, -1, -1):
        if HIT.match(rows[i]):
            text = " ".join(rows[i:i + 4])                    # a narrow terminal breaks it over several lines
            m = WHEN.search(text)
            if not m:
                return None
            used, n = 0, 0
            while used < m.end() and i + n < len(rows):
                used += len(rows[i + n]) + 1
                n += 1
            return when(text, began) if len(rows) - i - n <= AFTER else None
    return None

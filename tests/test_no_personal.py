"""Finds personal details in the tracked files before anything is made public.

General patterns (addresses, phone numbers, emails, home folders) are listed here. Real names and numbers are read from
private/personal-terms.txt, which git ignores, so this file never publishes what it protects. Pictures need a person to look.

    python3 tests/test_no_personal.py            the to-do list, file by file
    python3 tests/test_no_personal.py --lines    every line (long; shows the details themselves)
"""
import re
import subprocess
import sys
import warnings
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TERMS = ROOT / "private" / "personal-terms.txt"
STRICT = True
# Never part of the public copy, so not on the to-do list.
PRIVATE_LIST = ROOT / "private-files.txt"
STAYS_PRIVATE = tuple(w for w in PRIVATE_LIST.read_text().split("\n") if w and w[0] != "#") if PRIVATE_LIST.exists() else ()
PICTURES = (".png", ".ico", ".jpg", ".gif")
MADE_UP = ("100.64.0.", "192.168.1.", "+1555555")          # addresses and numbers used in examples and tests
PUBLISHED = ("Liam@liam-meck.com",)                        # the contact address its owner chose to publish: only exactly this
MADE_UP_HOMES = {"me", "you", "user", "agent", "runner", "shared"}

PATTERNS = {
    "private address": re.compile(r"(?<![\d.])(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}(?:\.\d{1,3})?(?![\d.])"),
    "tailnet name": re.compile(r"\b[a-z0-9-]+\.tail[0-9a-f]{4,}\.ts\.net\b", re.I),
    "phone number": re.compile(r"\+1\d{10}\b|\(\d{3}\) ?\d{3}-\d{4}\b"),
    "email": re.compile(r"\b[\w.+-]+@(?!(?:[\w-]+\.)*example\.(?:com|org|net)\b|github\.com\b|ntfy\.sh\b|web\.push\b|x\.org\b)[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|edu|io|dev|me)\b", re.I),
    "key": re.compile(r"(?:key|token|secret|password)[\"']?\s*[=:]\s*[\"']?(?!0123456789abcdef)[0-9a-f]{32,}\b", re.I),
    "home folder": re.compile(r"/(?:Users|home)/([A-Za-z][\w.-]+)"),
}


def private_terms():
    if not TERMS.exists():
        return None
    words = [w.strip() for w in TERMS.read_text().splitlines() if w.strip() and not w.startswith("#")]
    # not inside a longer word, but do match before a dash, an underscore or a possessive s, and after +1
    return re.compile(r"(?<![a-z])(?:%s)(?:s(?=-))?(?![a-z])" % "|".join(sorted(map(re.escape, words), key=len, reverse=True)), re.I)


def find(text, terms=None):
    """[(line number, kind, the text found)]"""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for whole in PUBLISHED:
            line = re.sub(r"(?<![\w.+-])" + re.escape(whole) + r"(?![\w-]|\.\w)", "", line)
        for kind, rx in PATTERNS.items():
            for m in rx.finditer(line):
                if m[0].startswith(MADE_UP):
                    continue
                if kind == "home folder" and (len(m[1]) <= 2 or m[1].lower() in MADE_UP_HOMES):
                    continue
                out.append((n, kind, m[0]))
        if terms:
            # "will" is mostly the ordinary word: only the capitalised name in the middle of a sentence counts
            out += [(n, "private name", m[0]) for m in terms.finditer(line)
                    if m[0].lower() != "will" or (m[0] == "Will" and re.search(r"[a-z,|(] ?$", line[:m.start()]))]
    return out


def scan():
    """({file: hits}, [pictures]) for every tracked file that could become public."""
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
    terms, hits, pictures = private_terms(), {}, []
    for f in filter(None, files):
        if any(f == p or (p.endswith("/") and f.startswith(p)) for p in STAYS_PRIVATE) or not (ROOT / f).is_file():
            continue
        if f.endswith(PICTURES):
            pictures.append(f)
            continue
        got = find((ROOT / f).read_text(errors="replace"), terms)
        got += [(0, "file name", m[0]) for m in (terms.finditer(f) if terms else ())]
        if got:
            hits[f] = got
    return hits, pictures


def test_it_catches_planted_details_and_leaves_made_up_ones():
    # put together here so this file has none of them itself
    bad = ["http://" + "192.168" + ".0.7:80", "100." + "101.1.2", "box.tail" + "ab12cd.ts.net", "+1" + "8005550100", "me@" + "gmail.com",
           "/Users/" + "jsmith/x", "API_KEY=" + "9f" * 16]
    for b in bad:
        assert find(b), b
    mine = PUBLISHED[0]
    assert not find("write to " + mine + ".")
    for near in ("x" + mine, mine + ".org", mine.replace("@", "2@")):       # nothing that only looks like it
        assert find(near), near
    for ok in ("127.0.0.1", "100.1.2.3", "a@example.com", "git@github.com", "/Users/me/x", "/home/u", "com.godview.beacon", "1.10.2.3"):
        assert not find(ok), ok


def test_no_personal_details_in_public_files():
    hits, _ = scan()
    if STRICT:
        assert not hits, "personal details in: " + ", ".join(sorted(hits))
    elif hits:
        warnings.warn(f"{sum(map(len, hits.values()))} personal details in {len(hits)} files: python3 tests/test_no_personal.py")


if __name__ == "__main__":
    hits, pictures = scan()
    if not TERMS.exists():
        print("private/personal-terms.txt is missing: real names were NOT checked\n")
    for f, got in sorted(hits.items(), key=lambda x: -len(x[1])):
        print(f"{len(got):4}  {f}  ({', '.join(f'{k} {n}' for k, n in Counter(k for _, k, _ in got).most_common())})")
        if "--lines" in sys.argv:
            for n, kind, what in got:
                print(f"        {n}: {kind}: {what}")
    print(f"\n{sum(map(len, hits.values()))} personal details in {len(hits)} files")
    print("look at these pictures yourself: " + ", ".join(pictures))
    sys.exit(bool(hits))

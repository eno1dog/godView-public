"""Pictures an agent made, for the app: screenshots, charts, drawings.

Only for a session that runs here, and only two kinds of files: pictures in the project folder that session works in, and pictures whose
path stands in that session's own record, if they belong to this user and lie in the home folder or a temporary one. They are made smaller
before they travel when this computer has a tool for it. Read-only, nothing is changed. Standard library only."""
import base64
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import time

KINDS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
SKIP = {"node_modules", ".git", ".venv", "venv", "dist", "build", "target", "__pycache__", "DerivedData", "Pods", ".next", ".cache", "vendor"}
MOST, RECENT_S, DEEP, LOOKED = 24, 3 * 86400, 5, 20000
SOURCE_MAX, MAX = 40_000_000, 3_000_000                       # what is read, and what is sent
PART = 42_000                                                  # bytes in one answer: a reporter's answer is at most 60,000 characters
TAIL = 3_000_000
SIDE = 1600
PATH = re.compile(rb"(?<![\w/])(/[^\s\"'`<>|\\*?:]{1,300}\.(?:png|jpe?g|gif|webp))(?![\w])", re.I)
_ok = {}                                                       # real path -> until when it may be asked for


def kind(head):
    return ("image/jpeg" if head.startswith(b"\xff\xd8\xff") else "image/png" if head.startswith(b"\x89PNG\r\n\x1a\n") else "image/gif" if head[:6] in (b"GIF87a", b"GIF89a")
            else "image/webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else None)


def _within(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _stat(path):
    """(size, mtime) of an ordinary picture of this user, or None."""
    try:
        s = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return (s.st_size, s.st_mtime) if stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and 0 < s.st_size <= SOURCE_MAX else None


def in_folder(folder, home=None, now=None):
    """The pictures changed lately in a project folder. The home folder itself, or anything above it, is not a project."""
    home, now, folder = os.path.realpath(home or os.path.expanduser("~")), time.time() if now is None else now, os.path.realpath(folder) if folder else ""
    if not folder or _within(home, folder) or not os.path.isdir(folder):
        return []
    out, looked = [], 0
    for at, dirs, files in os.walk(folder):
        deep = at[len(folder):].count(os.sep)
        dirs[:] = [] if deep >= DEEP else [d for d in dirs if d not in SKIP and not d.startswith(".")]
        looked += len(files)
        for f in files:
            if os.path.splitext(f)[1].lower() in KINDS:
                p = os.path.join(at, f)
                s = _stat(p)
                if s and now - s[1] <= RECENT_S:
                    out.append((p, *s))
        if looked > LOOKED:
            break
    return out


def in_record(record, home=None):
    """The pictures named in the end of a session's record, by their whole path."""
    if not record:
        return []
    try:
        with open(record, "rb") as f:
            f.seek(max(0, os.path.getsize(record) - TAIL))
            data = f.read(TAIL)
    except OSError:
        return []
    roots = [os.path.realpath(home or os.path.expanduser("~")), *{os.path.realpath(x) for x in ("/tmp", tempfile.gettempdir())}]
    out = []
    for raw in dict.fromkeys(reversed(PATH.findall(data))):      # the last ones named first
        p = os.path.realpath(raw.decode("utf-8", "replace"))
        s = _stat(p) if os.path.splitext(p)[1].lower() in KINDS and any(_within(p, r) for r in roots) else None
        if s:
            out.append((p, *s))
        if len(out) >= MOST:
            break
    return out


def listing(folder, record, home=None, now=None):
    now = time.time() if now is None else now
    found = {}
    for p, size, at in in_record(record, home) + in_folder(folder, home, now):
        found.setdefault(p, {"path": p, "name": os.path.basename(p), "size": size, "time": at})
    all_ = sorted(found.values(), key=lambda x: -x["time"])[:MOST]
    for k in [k for k, t in list(_ok.items()) if t < now]:
        _ok.pop(k, None)
    _ok.update({x["path"]: now + 3600 for x in all_})
    return {"pictures": all_}


def _smaller(path, out):
    """A JPEG of at most SIDE points, made by what this computer has. False when it has nothing."""
    for cmd in (["/usr/bin/sips", "-Z", str(SIDE), "-s", "format", "jpeg", "-s", "formatOptions", "75", path, "--out", out],
                ["magick", path + "[0]", "-auto-orient", "-resize", f"{SIDE}x{SIDE}>", "-quality", "78", "jpg:" + out],
                ["convert", path + "[0]", "-auto-orient", "-resize", f"{SIDE}x{SIDE}>", "-quality", "78", "jpg:" + out],
                ["ffmpeg", "-v", "error", "-y", "-i", path, "-frames:v", "1", "-vf", f"scale='min({SIDE},iw)':-2", "-f", "mjpeg", out]):
        try:
            if subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0 and os.path.getsize(out) > 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


def _ready(path, home=None):
    """The file to send for a picture: itself when it is small, or a smaller copy, kept for a while. (path, why not)"""
    size, at = _stat(path) or (0, 0)
    if not size:
        return None, "that picture isn't there any more"
    if size <= 400_000:
        return path, ""
    folder = os.path.join(home or os.path.expanduser("~"), ".cache", "godview", "pictures")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    out = os.path.join(folder, hashlib.sha256(f"{path}\n{size}\n{at}".encode()).hexdigest()[:32] + ".jpg")
    if not os.path.exists(out):
        for f in os.listdir(folder):                          # our own old ones
            p = os.path.join(folder, f)
            if time.time() - os.lstat(p).st_mtime > 3 * 86400:
                os.unlink(p)
        fd, part = tempfile.mkstemp(suffix=".jpg", dir=folder)
        os.close(fd)
        if not _smaller(path, part):
            os.unlink(part)
            return (path, "") if size <= MAX else (None, "that picture is too large to send, and this computer has nothing to make it smaller")
        os.replace(part, out)
    return out, ""


def part(path, at, folder, record, home=None, now=None):
    """One piece of a picture: (ok, {size, type, data}) or (False, why)."""
    now = time.time() if now is None else now
    if not isinstance(path, str) or not isinstance(at, int) or isinstance(at, bool) or at < 0:
        return False, "bad request"
    path = os.path.realpath(os.path.join(folder or "/", path))
    if _ok.get(path, 0) < now:
        listing(folder, record, home, now)
        if _ok.get(path, 0) < now:
            return False, "that isn't a picture from this session"
    try:
        real, why = _ready(path, home)
        if not real:
            return False, why
        with open(real, "rb") as f:
            what = kind(f.read(16))
            f.seek(at)
            data = f.read(PART)
        if not what:
            return False, "that isn't a picture"
        return True, {"size": os.path.getsize(real), "type": what, "data": base64.b64encode(data).decode()}
    except OSError as e:
        return False, f"that picture can't be read: {e.strerror}"

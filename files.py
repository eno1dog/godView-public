"""Browse and tidy the files of this computer, for the app: list, look, make a folder, move, rename, put in the bin, and send to another computer.

Everything stays inside the home folder. Hidden things, system folders and files that look like keys or passwords are not shown and can't be
asked for, also not through a link. Nothing is ever overwritten and nothing is ever deleted: the bin is the computer's own. Standard library only."""
import base64
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from urllib.parse import quote

import pictures
import transcripts

ANSWER_MAX = 56_000                                             # what a reporter can say at once, as JSON
MOST, TEXT_MAX, SEND_MAX, PART = 400, 48_000, 20_000_000, pictures.PART
CLOSED = {"library", "applications", "node_modules", "__pycache__", "venv", "site-packages"}
SECRET = re.compile(r"(?i)(\.(key|pem|p8|p12|pfx|keychain(-db)?|kdbx|ovpn|strict|jks|asc|gpg)$|^(id_[a-z0-9_]+|credentials?|secrets?|passwords?|tokens?)(\.\w+)?$|^(push|auth|notify|app_devices|sessions|service[-_]?account)[\w-]*\.json$|\.env(\.|$)|^env\.)")


class FileError(Exception):
    """A request that is refused, worded for the person who made it."""


def hidden(name):
    return name.startswith(".") or name.lower() in CLOSED or bool(SECRET.search(name))


def place(path, home=None, new=False):
    """The real path, if it may be used. `new`: the last part doesn't exist yet."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    if not isinstance(path, str) or not path.strip() or "\x00" in path or len(path) > 2000:
        raise FileError("pick a file or folder")
    p = home + path[1:] if path == "~" or path.startswith("~/") else path
    if not os.path.isabs(p):
        raise FileError("pick a file or folder")
    p = os.path.normpath(p)
    p = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p)) if new else os.path.realpath(p)
    if p != home and not p.startswith(home + os.sep):
        raise FileError("only what is in the home folder can be opened")
    if any(hidden(x) for x in os.path.relpath(p, home).split(os.sep) if x != "."):
        raise FileError("hidden files, system folders and files that look like keys stay closed")
    if new and os.path.lexists(p):
        raise FileError(f"there is already something called {os.path.basename(p)} there")
    if not new and not os.path.exists(p):
        raise FileError("that isn't there any more")
    return p


def shown(p, home=None):
    home = os.path.realpath(home or os.path.expanduser("~"))
    return "~" + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def listing(path, home=None):
    p = place(path or "~", home)
    if not os.path.isdir(p):
        raise FileError("that is a file, not a folder")
    rows, closed = [], 0
    try:
        for e in os.scandir(p):
            if hidden(e.name):
                closed += 1
                continue
            try:
                s = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode):            # links are left out: they may lead anywhere
                rows.append({"name": e.name[:255], "dir": stat.S_ISDIR(s.st_mode), "size": 0 if stat.S_ISDIR(s.st_mode) else s.st_size, "time": int(s.st_mtime)})
    except OSError as e:
        raise FileError(f"that folder can't be read: {e.strerror}") from None
    rows.sort(key=lambda r: (not r["dir"], r["name"].lower()))
    home_ = os.path.realpath(home or os.path.expanduser("~"))
    n = min(len(rows), MOST)
    while n and len(json.dumps(rows[:n])) > ANSWER_MAX - 5000:
        n = n * 3 // 4
    return {"path": p, "shown": shown(p, home), "parent": os.path.dirname(p) if p != home_ else None, "items": rows[:n], "more": len(rows) - n,
            "closed": closed, "is_repo": os.path.exists(os.path.join(p, ".git"))}


def _file(path, home):
    p = place(path, home)
    if not os.path.isfile(p):
        raise FileError("that is a folder")
    return p


def text(path, home=None):
    """The beginning of a text file. What looks like a password in it is masked, as in the chats."""
    p = _file(path, home)
    try:
        with open(p, "rb") as f:
            data = f.read(TEXT_MAX + 1)
    except OSError as e:
        raise FileError(f"that file can't be read: {e.strerror}") from None
    if b"\0" in data:
        return {"text": None, "size": os.path.getsize(p), "cut": False}
    cut = len(data) > TEXT_MAX
    words = data[:TEXT_MAX].decode("utf-8", "ignore" if cut else "replace")
    words = transcripts.redact(words)
    while len(json.dumps(words)) > ANSWER_MAX:                  # signs outside plain English take up to twelve times the room
        words, cut = words[:len(words) * 3 // 4], True
    return {"text": words, "size": os.path.getsize(p), "cut": cut}


def part(path, at, home=None):
    """One piece of a file, for looking at it on a phone or sending it to another computer."""
    p = _file(path, home)
    if not isinstance(at, int) or isinstance(at, bool) or at < 0:
        raise FileError("bad request")
    size = os.path.getsize(p)
    if size > SEND_MAX:
        raise FileError(f"that file is too large to send ({size // 1_000_000} MB, at most {SEND_MAX // 1_000_000})")
    try:
        with open(p, "rb") as f:
            f.seek(at)
            return {"size": size, "time": os.path.getmtime(p), "data": base64.b64encode(f.read(PART)).decode()}
    except OSError as e:
        raise FileError(f"that file can't be read: {e.strerror}") from None


def _name(x):
    if not isinstance(x, str) or not x.strip() or len(x) > 200 or "/" in x or not x.isprintable() or x != x.strip() or hidden(x):
        raise FileError("that name can't be used")
    return x


def mkdir(folder, name, home=None):
    p = place(os.path.join(place(folder, home), _name(name)), home, new=True)
    os.mkdir(p)
    return {"path": p}


def move(path, folder, name, home=None):
    """Into another folder, under another name, or both."""
    p, home_ = place(path, home), os.path.realpath(home or os.path.expanduser("~"))
    if p == home_ or os.path.dirname(p) == home_ and os.path.isdir(p) and os.path.basename(p) in ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public"):
        raise FileError("that folder belongs to the computer: it stays where it is")
    to = place(folder, home) if folder else os.path.dirname(p)
    if not os.path.isdir(to):
        raise FileError("that is not a folder")
    if to == p or to.startswith(p + os.sep):
        raise FileError("a folder can't go into itself")
    new = place(os.path.join(to, _name(name or os.path.basename(p))), home, new=True)
    os.rename(p, new)
    return {"path": new, "was": p}


def trash(path, home=None, platform=sys.platform):
    """Into the computer's own bin, from where it can be put back."""
    p, home_ = place(path, home), os.path.realpath(home or os.path.expanduser("~"))
    if os.path.dirname(p) == home_ and os.path.isdir(p) or p == home_:
        raise FileError("a whole folder of the home folder can't be thrown away from here")
    if os.path.isdir(p) and os.path.exists(os.path.join(p, ".git")):
        raise FileError("that is a whole project with its history: throw it away on the computer itself")
    mac = platform == "darwin"
    folder = os.path.join(home_, ".Trash") if mac else os.path.join(home_, ".local", "share", "Trash", "files")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    name, new = os.path.basename(p), os.path.join(folder, os.path.basename(p))
    if os.path.lexists(new):
        base, ext = os.path.splitext(name)
        name = f"{base} {time.strftime('%H.%M.%S')} {secrets.token_hex(2)}{ext}"
        new = os.path.join(folder, name)
    info = None
    if not mac:                                                 # what lets a Linux desktop put it back
        info = os.path.join(home_, ".local", "share", "Trash", "info")
        os.makedirs(info, mode=0o700, exist_ok=True)
        info = os.path.join(info, name + ".trashinfo")
        with open(info, "x") as f:
            f.write(f"[Trash Info]\nPath={quote(p)}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    try:
        os.rename(p, new)
    except OSError:
        if info:
            try:
                os.unlink(info)
            except OSError:
                pass
        raise
    return {"was": p, "name": name}


_coming = {}                                                    # id -> (half-written file, where it goes, when)
_coming_lock = threading.Lock()


def _unlink_quiet(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def receive(fid, at, data, folder, name, last, home=None):
    """One piece of a file from another computer. It only gets its name once it is whole."""
    if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", fid) or not isinstance(at, int) or isinstance(at, bool) or at < 0:
        raise FileError("bad request")
    raw = base64.b64decode(data or "", validate=True)
    if at + len(raw) > SEND_MAX:
        raise FileError("the file didn't arrive in order, try again")
    with _coming_lock:
        now = time.time()
        for k, (tmp, _, t) in list(_coming.items()):
            if k != fid and now - t > 600:
                _coming.pop(k, None)
                _unlink_quiet(tmp)
        if at == 0:
            to = place(os.path.join(place(folder, home), _name(name)), home, new=True)
            old = _coming.pop(fid, None)
            if old:
                _unlink_quiet(old[0])
            tmp = os.path.join(os.path.dirname(to), f".gv-{secrets.token_hex(6)}.part")
            os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            _coming[fid] = (tmp, to, now)
        if fid not in _coming:
            raise FileError("the file didn't arrive in order, try again")
        tmp, to, _ = _coming[fid]
        try:
            size = os.path.getsize(tmp)
        except OSError:
            _coming.pop(fid, None)
            _unlink_quiet(tmp)
            raise FileError("the file didn't arrive in order, try again") from None
        if size != at:
            _coming.pop(fid, None)
            _unlink_quiet(tmp)
            raise FileError("the file didn't arrive in order, try again")
        try:
            with open(tmp, "ab") as f:
                f.write(raw)
        except OSError:
            _coming.pop(fid, None)
            _unlink_quiet(tmp)
            raise
        _coming[fid] = (tmp, to, time.time())
        if last:
            _coming.pop(fid, None)
            try:
                os.link(tmp, to)                                # fails if something took the name meanwhile
            except FileExistsError:
                _unlink_quiet(tmp)
                raise FileError(f"there is already something called {os.path.basename(to)} there") from None
            except OSError:
                _unlink_quiet(tmp)
                raise
            _unlink_quiet(tmp)
            try:
                os.chmod(to, 0o644)
            except OSError:
                pass
            return {"path": to}
        return {"at": at + len(raw)}


LOOK, CHANGE = {"file_list", "file_text", "file_part"}, {"file_mkdir", "file_move", "file_trash", "file_put"}


def run(op, a, home=None):
    """(ok, answer or why not) for one request."""
    try:
        return True, {"file_list": lambda: listing(a.get("path"), home), "file_text": lambda: text(a.get("path"), home), "file_part": lambda: part(a.get("path"), a.get("at"), home),
                      "file_mkdir": lambda: mkdir(a.get("folder"), a.get("name"), home), "file_move": lambda: move(a.get("path"), a.get("folder"), a.get("name"), home),
                      "file_trash": lambda: trash(a.get("path"), home),
                      "file_put": lambda: receive(a.get("id"), a.get("at"), a.get("data"), a.get("folder"), a.get("name"), a.get("last") is True, home)}[op]()
    except FileError as e:
        return False, str(e)
    except (OSError, ValueError, TypeError) as e:
        return False, f"that didn't work: {getattr(e, 'strerror', None) or 'unreadable request'}"

"""Projects as people think of them: a name, the folders it lives in (on any computer), and the chats about it.

One list, kept by the hub in an owner-only file, so gv, the pages and the app always show the same. A chat belongs to a project because
somebody put it there, or else because it works in one of the project's folders, or in a git worktree of one. The API calls these
"groups": /api/projects and projects.py already mean a folder on a computer. Standard library only."""
import json
import os
import re
import secrets
import threading
from pathlib import Path

MOST, FOLDERS, CHATS, NAME_MAX = 60, 20, 500, 60
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")


class GroupError(ValueError):
    pass


def _name(x):
    s = " ".join(str(x or "").split()) if isinstance(x, str) else ""
    if not s or len(s) > NAME_MAX or not s.isprintable():
        raise GroupError(f"a project's name is 1-{NAME_MAX} ordinary characters")
    return s


def _folders(items):
    if not isinstance(items, list) or len(items) > FOLDERS:
        raise GroupError(f"a project has at most {FOLDERS} folders")
    out = []
    for x in items:
        m, p = (x.get("machine"), x.get("path")) if isinstance(x, dict) else (None, None)
        if not isinstance(m, str) or not isinstance(p, str) or len(m) > 60 or not p.startswith("/") or len(p) > 1000 or not (m + p).isprintable() or ".." in p.split("/"):
            raise GroupError("a folder is a computer and a whole path")
        f = {"machine": m, "path": p.rstrip("/")}
        if f["path"].count("/") < 3:
            raise GroupError("that folder is too large to be a project")      # /home/me would claim every chat
        if f not in out:
            out.append(f)
    return out


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def main_folder(cwd, home=None):
    """The checkout a linked git worktree belongs to, or "". Only reads the small `.git` file git leaves in one."""
    home, at = os.path.realpath(home or os.path.expanduser("~")), str(cwd or "")
    for _ in range(12):
        if not inside(at, home) or at == home:
            return ""
        git = os.path.join(at, ".git")
        if os.path.isdir(git):
            return ""
        try:
            with open(git) as f:
                m = re.match(r"gitdir: (/.{1,900})/\.git/worktrees/[^/\n]+\s*$", f.read(1000))
            return m[1] if m else ""
        except OSError:
            at = os.path.dirname(at)
    return ""


def stem(folder):
    """The first word of a folder's name, what its siblings share: godView-public and godView-ios give godview. "" if it says too little."""
    words = _WORDS.findall(os.path.basename(folder))
    first = "".join(words[:2] if len(words[0]) < 4 and len(words) > 1 else words[:1]).lower() if words else ""
    return first if len(first) >= 5 else ""


def suggest(known, groups):
    """Folders that look like one project and are in none yet. `known`: [(machine, path)]."""
    taken = [(f["machine"], f["path"]) for g in groups for f in g["folders"]]
    by = {}
    for m, p in dict.fromkeys(known):
        if stem(p) and p.count("/") >= 3 and not any(m == tm and inside(p, tp) for tm, tp in taken):
            by.setdefault(stem(p), []).append({"machine": m, "path": p})
    out = []
    for word, folders in by.items():
        tops = [f for f in folders if not any(f is not o and f["machine"] == o["machine"] and f["path"] != o["path"] and inside(f["path"], o["path"]) for o in folders)]
        if len({os.path.basename(f["path"]) for f in tops}) >= 2:
            shortest = min((os.path.basename(f["path"]) for f in tops), key=len)
            words = _WORDS.findall(shortest)
            name = next((" ".join(words[:n]) for n in range(1, len(words) + 1) if len("".join(words[:n])) >= len(word)), shortest)
            out.append({"name": name[:1].upper() + name[1:], "folders": tops[:FOLDERS]})
    return sorted(out, key=lambda x: -len(x["folders"]))[:6]


class Groups:
    def __init__(self, path=None, changed=lambda: None):
        self.path, self.changed, self._lock = Path(path) if path else None, changed, threading.Lock()
        self._groups, self._chats = [], {}                  # chats: pane id -> {"group": id or None (taken out), "folder"}
        try:
            d = json.loads(self.path.read_text()) if self.path else {}
            for g in d.get("groups") or []:
                self._groups.append({"id": str(g["id"]), "name": _name(g["name"]), "folders": _folders(g["folders"])})
            self._chats = {str(k): {"group": v.get("group"), "folder": str(v.get("folder") or "")} for k, v in (d.get("chats") or {}).items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _set(self, groups, chats):
        """Save first: what isn't on disk didn't happen."""
        chats = dict(list(chats.items())[-CHATS:])
        if self.path:
            tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
            try:
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                    json.dump({"groups": groups, "chats": chats}, f)
                os.replace(tmp, self.path)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
        self._groups, self._chats = groups, chats

    def save(self, gid, name, folders):
        name, folders = _name(name), _folders(folders)
        with self._lock:
            if any(g["name"].lower() == name.lower() and g["id"] != gid for g in self._groups):
                raise GroupError("there is a project with that name already")
            if gid:
                if not any(g["id"] == gid for g in self._groups):
                    raise GroupError("that project is gone")
                groups = [{"id": gid, "name": name, "folders": folders} if g["id"] == gid else g for g in self._groups]
            else:
                if len(self._groups) >= MOST:
                    raise GroupError(f"at most {MOST} projects")
                gid = "g" + secrets.token_hex(4)
                groups = [*self._groups, {"id": gid, "name": name, "folders": folders}]
            self._set(groups, self._chats)
        self.changed()
        return gid

    def delete(self, gid):
        """Forgets the project. Its folders and chats stay as they are."""
        with self._lock:
            if not any(g["id"] == gid for g in self._groups):
                raise GroupError("that project is gone")
            self._set([g for g in self._groups if g["id"] != gid], {k: v for k, v in self._chats.items() if v["group"] != gid})
        self.changed()

    def put(self, pane, gid, folder):
        """Put a chat in a project, or take it out (None)."""
        with self._lock:
            if gid is not None and not any(g["id"] == gid for g in self._groups):
                raise GroupError("that project is gone")
            self._set(self._groups, {**{k: v for k, v in self._chats.items() if k != pane}, pane: {"group": gid, "folder": folder}})
        self.changed()

    def moved(self, machine, old, new):
        """A folder on that computer has another place now: every project that had it, or one inside it, follows."""
        there = lambda p: new + p[len(old):] if inside(p, old) else p                      # noqa: E731
        with self._lock:
            groups = [{**g, "folders": [{**f, "path": there(f["path"])} if f["machine"] == machine else f for f in g["folders"]]} for g in self._groups]
            if groups == self._groups:
                return False
            self._set(groups, self._chats)
        self.changed()
        return True

    def forget(self, pane):
        with self._lock:
            if pane not in self._chats:
                return
            try:
                self._set(self._groups, {k: v for k, v in self._chats.items() if k != pane})
            except OSError:
                self._chats.pop(pane, None)

    def view(self, panes):
        """`panes`: [{"id", "machine", "cwd", "main"}] of everything open. A hand-made choice counts while the chat's folder is the same: pane ids are used again."""
        with self._lock:
            groups, chats = [dict(g, folders=list(g["folders"])) for g in self._groups], dict(self._chats)
        by, of, mine = {g["id"]: g for g in groups}, {}, {g["id"]: [] for g in groups}
        for p in panes:
            said = chats.get(p["id"])
            if said and (not said["folder"] or said["folder"] == p["cwd"]):
                gid = said["group"]
            else:
                hits = [(len(f["path"]), g["id"]) for g in groups for f in g["folders"] for at in (p["cwd"], p.get("main") or "")
                        if f["machine"] == p["machine"] and at and inside(at, f["path"])]
                gid = max(hits)[1] if hits else None
            if gid in by:
                of[p["id"]] = {"id": gid, "name": by[gid]["name"], "folders": by[gid]["folders"], "by_hand": bool(said and said["group"] == gid)}
                mine[gid].append(p["id"])
        return {"groups": [{**g, "chats": mine[g["id"]]} for g in groups], "of": of}

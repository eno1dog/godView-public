"""One task to several agents, each in its own copy of the project on its own branch, so a person can compare the results and keep one.

The hub keeps who tried what. Keeping one is the same merge as anywhere else: a merge commit on the main branch, nothing pushed. The others stay until
a person sets them aside, and even then their branches are kept. Standard library only."""
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

import projects

FEWEST, MOST, ROUNDS, TASK_MAX = 2, 4, 30, 3600
AFTER = "\n\nYou work in your own copy of the project, on your own branch. Test your work and commit it on this branch when you are done. Don't push."
STAMP = re.compile(r"-([a-z0-9]{1,12}-\d{4}-\d{6})$")


class TryError(Exception):
    pass


def _who(x):
    x = {"tool": x} if isinstance(x, str) else x
    if not isinstance(x, dict):
        raise TryError("bad request")
    tool, model = str(x.get("tool") or ""), str(x.get("model") or "")
    if tool not in projects.TOOLS or tool == "shell":
        raise TryError(f"{tool[:40] or 'nothing'} is not an agent that can be started")
    if len(model) > 120 or not model.isprintable():
        raise TryError("bad model")
    return {"tool": tool, "model": model}


class Tries:
    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        try:
            d = json.loads(self.path.read_text())
            self._all = [x for x in d if isinstance(x, dict) and isinstance(x.get("tries"), list)][:ROUNDS] if isinstance(d, list) else []
        except (OSError, ValueError):
            self._all = []
        for x in self._all:
            for t in x["tries"]:
                if t.get("state") == "starting":              # the hub stopped meanwhile: nobody knows how far it came
                    t.update(state="failed", said="the hub restarted while it was starting: look at the list of agents")

    def _save(self):
        tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(self._all, f)
        os.replace(tmp, self.path)

    def view(self):
        with self._lock:
            return json.loads(json.dumps(self._all))

    def get(self, rid, n=None):
        """A round, or one of its tries, as a copy. Raises when it is gone."""
        x = next((x for x in self.view() if x["id"] == rid), None)
        if not x:
            raise TryError("that comparison is gone")
        if n is None:
            return x
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < len(x["tries"]):
            raise TryError("bad request")
        return x["tries"][n]

    def put(self, rid, n=None, **new):
        with self._lock:
            x = next((x for x in self._all if x["id"] == rid), None)
            if x:
                (x if n is None else x["tries"][n]).update(new)
                self._save()

    def forget(self, rid):
        """Only the note of who tried what goes; agents, copies and branches stay."""
        with self._lock:
            self._all = [x for x in self._all if x["id"] != rid]
            self._save()

    def start(self, machine, path, task, who, go, sleep=time.sleep):
        """Start one agent after the other in the background. `go(machine, args, step)` makes the copy, starts one and returns (status, body)."""
        task = str(task or "").strip()
        if not task or len(task) > TASK_MAX:
            raise TryError("say what to do" if not task else f"the task is longer than {TASK_MAX} characters")
        if not isinstance(who, list) or not FEWEST <= len(who) <= MOST:
            raise TryError(f"choose {FEWEST} to {MOST} agents")
        tries = [{**_who(x), "state": "starting", "said": "", "pane": "", "worktree": "", "branch": ""} for x in who]
        x = {"id": "t" + secrets.token_hex(4), "t": time.time(), "machine": machine, "path": path, "task": task, "kept": None, "tries": tries}
        with self._lock:
            self._all = [x, *self._all][:ROUNDS]
            self._save()

        def run():
            for n, t in enumerate(tries):
                if n:
                    sleep(1.1)                                # a copy is named after the second it was made in
                try:
                    code, out = go(machine, {"mode": "existing", "path": path, "tool": t["tool"], "model": t["model"], "count": 1, "prompt": task + AFTER, "git": "none", "trust": True,
                                             "label": f"{t['tool']}: {task.splitlines()[0]}"[:40]}, lambda said, n=n: self.put(x["id"], n, said=str(said)[:300]))
                    got = out.get("result") if isinstance(out.get("result"), dict) else {}
                    tree = str(got.get("worktree") or "")
                    branch = STAMP.search(tree)
                    agents = got.get("agents") or []
                    warn = got.get("warnings") or []
                    ok = code == 200 and bool(out.get("ok"))
                    self.put(x["id"], n, state="started" if ok else "failed", said=str((warn[0] if warn else "") if ok else out.get("error") or "could not start it")[:400], worktree=tree,
                             branch="gv/" + branch.group(1) if branch else "", pane=str(agents[0].get("pane") or "") if agents else "")
                except Exception as e:                        # noqa: BLE001 - one that fails must not stop the others
                    self.put(x["id"], n, state="failed", said=f"could not start it: {type(e).__name__}")
        threading.Thread(target=run, daemon=True).start()
        return x["id"]

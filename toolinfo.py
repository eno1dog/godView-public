"""Which coding tools are installed on this computer, and which models each one offers. Standard library only; read-only.

Every model each tool on this computer can start with:
- OpenCode lists its own (`opencode models`): every provider it's set up for.
- Codex: its own model catalog (`codex debug models`, else the copy it caches in ~/.codex/models_cache.json), the model set in its
  config (and its profiles), and any other model its sessions have used.
- Claude Code has no list command: its aliases (always the newest of that kind), the current full model names, any extra models
  Claude Code was told this account has (~/.claude.json), the default in its settings, and every model its sessions have used.
Used by gv and the project popup so each tool shows its own models.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import agents

MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
CLAUDE_ALIASES = ["opus", "sonnet", "fable", "haiku"]
CLAUDE_CURRENT = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-haiku-5-5"]   # newest full names; aliases track newer ones
BINARIES = {"opencode": "opencode", "claude": "claude", "codex": "codex", "hermes": "hermes"}


def _tail(path, n=300_000):
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - n))
            return fh.read().decode("utf-8", "ignore")
    except OSError:
        return ""


def _count(regex, files, n=300_000, head=False):
    seen = {}
    for f in files:
        try:
            text = open(f, "r", errors="ignore").read(n) if head else _tail(f, n)
        except OSError:
            continue
        for m in re.findall(regex, text):
            seen[m] = seen.get(m, 0) + 1
    return [k for k, _ in sorted(seen.items(), key=lambda kv: -kv[1])]


def opencode_models(run=subprocess.run, which=shutil.which):
    if not which("opencode"):
        return []
    try:
        p = run(["opencode", "models"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for ln in p.stdout.splitlines():
        ln = ln.strip()
        if "/" in ln and MODEL_RE.match(ln):
            out.append({"id": ln, "group": ln.split("/", 1)[0]})
    return out[:200]


def claude_models(home):
    """(models, default) for Claude Code."""
    out, seen_ids = [], set()

    def add(mid, group):
        if mid and mid not in seen_ids and MODEL_RE.match(mid):
            seen_ids.add(mid)
            out.append({"id": mid, "group": group})
    default = None
    try:
        m = json.loads((home / ".claude" / "settings.json").read_text()).get("model")
        default = m if isinstance(m, str) and MODEL_RE.match(m) else None
    except (OSError, ValueError, AttributeError):
        pass
    default = os.environ.get("ANTHROPIC_MODEL") if MODEL_RE.match(os.environ.get("ANTHROPIC_MODEL") or "-") and not default else default
    for a in CLAUDE_ALIASES:
        add(a, "aliases (always the newest of that kind)")
    for m in CLAUDE_CURRENT:
        add(m, "current models")
    try:
        extra = json.loads((home / ".claude.json").read_text()).get("additionalModelOptionsCache") or []
        for x in extra:
            if isinstance(x, dict) and not x.get("disabled"):
                add(str(x.get("value") or ""), "offered to your account")
    except (OSError, ValueError, AttributeError):
        pass
    proj = home / ".claude" / "projects"
    files = sorted(proj.glob("*/*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:200] if proj.is_dir() else []
    for m in _count(r'"model":"(claude-[A-Za-z0-9._-]+)"', files, n=120_000):
        add(m, "used in your sessions")
    if default:
        add(default, "set in your Claude settings")
    return out[:60], default


def codex_catalog(home, run=subprocess.run, which=shutil.which):
    """Codex's own model list, best first: [(slug, shown?)]. From `codex debug models`, else its cached copy."""
    data = None
    if which("codex"):
        try:
            p = run(["codex", "debug", "models"], capture_output=True, text=True, timeout=20)
            data = json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            data = None
    if data is None:
        try:
            data = json.loads((home / ".codex" / "models_cache.json").read_text())
        except (OSError, ValueError):
            return []
    ms = data.get("models") if isinstance(data, dict) else data
    out = []
    for m in sorted([m for m in ms or [] if isinstance(m, dict)], key=lambda m: m.get("priority") if isinstance(m.get("priority"), int) else 999):
        slug = str(m.get("slug") or m.get("id") or "")
        if MODEL_RE.match(slug) and "review" not in slug and not slug.startswith("codex-auto"):
            out.append((slug, m.get("visibility", "list") != "hide"))
    return out


def codex_models(home, run=subprocess.run, which=shutil.which):
    out, seen_ids = [], set()

    def add(mid, group):
        if mid and mid not in seen_ids and MODEL_RE.match(mid):
            seen_ids.add(mid)
            out.append({"id": mid, "group": group})
    cfg = home / ".codex" / "config.toml"
    default = None
    try:
        text = cfg.read_text()
        m = re.search(r'(?m)^model\s*=\s*"([^"]+)"', text.split("\n[", 1)[0])     # the top-level model, before any [table]
        if m and MODEL_RE.match(m.group(1)):
            default = m.group(1)
            add(default, "set in your Codex config")
        for pm in re.findall(r'(?m)^model\s*=\s*"([^"]+)"', text):              # models in [profiles.*] too
            add(pm, "in your Codex config")
    except OSError:
        pass
    cat = codex_catalog(home, run, which)
    for slug, shown in cat:
        if shown:
            add(slug, "Codex's models")
    for slug, shown in cat:
        if not shown:
            add(slug, "Codex's older or hidden models")
    sess = home / ".codex" / "sessions"
    files = sorted(sess.glob("*/*/*/rollout-*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:80] if sess.is_dir() else []
    for m in _count(r'"model":"([A-Za-z0-9._:-]+)"', files, head=True):
        if "review" not in m and not m.startswith("codex-auto"):
            add(m, "used in your sessions")
    return out[:60], default


def opencode_default(home):
    try:
        m = json.loads((home / ".config" / "opencode" / "opencode.json").read_text()).get("model")
        return m if isinstance(m, str) and MODEL_RE.match(m) else None
    except (OSError, ValueError, AttributeError):
        return None


def detect(home=None, which=shutil.which, run=subprocess.run):
    """{tool: {installed, models: [{id, group}], default}} for opencode, claude, codex and hermes, and for any
    other tool that is installed here (which lists no models). Never raises."""
    home = Path(home) if home else Path.home()
    out = {t: {"installed": bool(which(b)), "models": [], "default": None} for t, b in BINARIES.items()}
    out.update({t: {"installed": True, "models": [], "default": None} for t in agents.startable() if t not in BINARIES and agents.find(t, which)})
    for tool, fn in (("opencode", lambda: (opencode_models(run, which), opencode_default(home))), ("claude", lambda: claude_models(home)), ("codex", lambda: codex_models(home, run, which))):
        try:
            if out[tool]["installed"]:
                out[tool]["models"], out[tool]["default"] = fn()
        except Exception:
            pass
    return out


def clean(tools):
    """Tool info pushed by a reporter, forced into bounded plain strings."""
    res = {}
    try:
        for t in [*BINARIES, *(x for x in agents.startable() if x not in BINARIES and x in tools)]:
            x = tools.get(t) or {}
            res[t] = {"installed": bool(x.get("installed")),
                      "models": [{"id": str(m["id"])[:80], "group": str(m.get("group", ""))[:50]} for m in (x.get("models") or [])[:200] if MODEL_RE.match(str(m.get("id", "")))],
                      "default": (str(x["default"])[:80] if x.get("default") and MODEL_RE.match(str(x["default"])) else None)}
    except (AttributeError, TypeError, KeyError):
        return None
    return res

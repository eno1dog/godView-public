"""Drive/pool stats a reporter sends with its status, so the God View can show a rack of the storage
server's physical drives and how hard each pool is working. Standard library only, no sudo.

The target is TrueNAS SCALE (Debian + OpenZFS): `/usr/sbin/zpool status -v` gives pool membership and
each disk's state (ONLINE / FAULTED / OFFLINE), and `/usr/sbin/zpool iostat -v` gives per-disk read/write
bandwidth in bytes per second (already a rate, so no diffing). Both run unprivileged. The zpool CLI is not
on a normal user's PATH on SCALE, so we call it by full path and fall back to PATH. A generic Linux box
without ZFS uses `/proc/diskstats` (diffed between samples) plus `lsblk`; macOS reports no rack (its disks
are covered by the hardware stats).

`collect()` is injectable (`cmds` -> {name: raw text}) so tests feed real captured output; by default it
shells out. `clean()` re-validates a pushed report on the hub, forcing every field into bounded plain
values. `sample()` is the compact per-machine history tuple for a graph.
"""
import os
import platform
import re
import subprocess
import time

ZPOOL = os.environ.get("GODVIEW_ZPOOL", "/usr/sbin/zpool")
MAX_POOLS = 32
MAX_DISKS = 64
BIG = 2**50                                  # 1 PiB: anything larger is nonsense

_DEV = re.compile(r"^(sd[a-z]|nvme[0-9]+n[0-9]+|vd[a-z]|xvd[a-z]|disk[0-9]+|c[0-9]+d[0-9]+|mmcs[0-9]+|[0-9]+:[0-9]+)$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_VDEV_TYPE = re.compile(r"^(raidz[0-9]?|mirror|stripe|log|cache|spare)-[0-9]+$", re.I)
_STATE = re.compile(r"^(ONLINE|DEGRADED|FAULTED|OFFLINE|UNAVAIL|REMAPPED|SPARE|CANTOPEN|UNKNOWN)$", re.I)


def _run(args, timeout=6):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _which_zpool():
    """The zpool binary: the configured path, then PATH. '' if OpenZFS is not installed."""
    for c in (ZPOOL, "zpool"):
        if c and os.path.exists(c):
            return c
        if shutil_which(c):
            return c
    return ""


def shutil_which(name):
    import shutil
    return shutil.which(name) or ""


def _parse_size(s):
    """'4.37M' / '837K' / '7.87K' / '2.19T' / '512' -> bytes (int); '' or '-' -> None."""
    s = (s or "").strip()
    if not s or s == "-":
        return None
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*([KMGTP]?)", s, re.I)
    if not m:
        return None
    mult = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5}[m[2].upper()]
    try:
        return max(0, int(float(m[1]) * mult))
    except ValueError:
        return None


# ---------- zpool parsing (TrueNAS / OpenZFS) ----------

def parse_status(text):
    """`zpool status -v` -> {pool_name: {state, type, disks:[{id,state}]}}, in order. Robust to indentation."""
    pools, cur, typ = {}, None, None
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("-") or s.startswith("config") or s.startswith("scan:") \
                or s.startswith("errors:") or s.startswith("dedup:") or s.startswith("NAME"):
            continue
        if s.startswith("pool:"):
            cur = None
            pools[s[5:].strip()] = {"state": "UNKNOWN", "type": None, "disks": []}
            typ = None
            continue
        if s.startswith("state:"):                       # the pool's overall state
            st = s[6:].strip()
            if cur is None and pools:
                cur = next(reversed(pools))
            if cur in pools and _STATE.match(st):
                pools[cur]["state"] = st.upper()
            continue
        if cur is None or cur not in pools:
            continue
        name = s.split()[0]
        st = s.split()[1] if len(s.split()) > 1 else "UNKNOWN"
        if _VDEV_TYPE.match(name):                        # a vdev line: raidz1-0 / mirror-0 / ...
            typ = name.split("-")[0].upper()
            continue
        if _UUID.match(name) or _DEV.match(name):         # a physical disk (a leaf of the pool)
            if _STATE.match(st):
                st = st.upper()
            else:
                st = "UNKNOWN"
            pools[cur]["disks"].append({"id": name[:40], "state": st})
            pools[cur]["type"] = typ or ("STRIPE" if len(pools[cur]["disks"]) > 1 else "SINGLE")
    return pools


def parse_iostat(text):
    """`zpool iostat -v` -> {name: {read, write, ops_r, ops_w, alloc, free, depth}}.
    Pool lines sit at depth 0; vdev/disk lines are deeper. We keep every line keyed by name."""
    out, depth = {}, 0
    for ln in (text or "").splitlines():
        if not ln.strip() or ln.strip().startswith("-"):
            continue
        if "capacity" in ln and "operations" in ln:       # the header row
            continue
        leading = len(ln) - len(ln.lstrip())
        depth = leading // 6 if leading >= 6 else 0        # each nesting level is roughly six spaces
        f = ln.split()
        if len(f) < 7:
            continue
        name = f[0]
        read = _parse_size(f[-2])
        write = _parse_size(f[-1])
        ops_r = _parse_size(f[-4]) if f[-4].lstrip("-").isdigit() else 0
        ops_w = _parse_size(f[-3]) if f[-3].lstrip("-").isdigit() else 0
        alloc = _parse_size(f[1])
        free = _parse_size(f[2])
        out[name] = {"read": read or 0, "write": write or 0, "ops_r": ops_r, "ops_w": ops_w,
                     "alloc": alloc or 0, "free": free or 0, "depth": depth}
    return out


def zpool_collect(cmds):
    """Merge `zpool status -v` (membership + state) with `zpool iostat -v` (per-disk + per-pool I/O)."""
    status = parse_status(cmds.get("status", ""))
    iostat = parse_iostat(cmds.get("iostat", ""))
    pools = []
    for name, p in status.items():
        if name in ("boot-pool",) and not p["disks"]:
            continue
        pios = iostat.get(name)
        pr = pios["read"] if pios else 0
        pw = pios["write"] if pios else 0
        alloc = pios["alloc"] if pios else 0
        free = pios["free"] if pios else 0
        size = alloc + free
        cap = round(100 * alloc / size) if size else 0
        disks = []
        for i, d in enumerate(p["disks"][:MAX_DISKS], 1):
            dio = iostat.get(d["id"])
            disks.append({"n": i, "id": d["id"], "state": d["state"],
                          "read": dio["read"] if dio else 0, "write": dio["write"] if dio else 0,
                          "ops_r": dio["ops_r"] if dio else 0, "ops_w": dio["ops_w"] if dio else 0})
        pools.append({"name": name, "type": p["type"] or ("STRIPE" if len(disks) > 1 else "SINGLE"),
                      "state": p["state"], "size": size, "alloc": alloc, "free": free, "cap": cap,
                      "read": pr, "write": pw, "disks": disks})
    pools = [p for p in pools if p["disks"] or p["size"]]
    if not pools:
        return None
    return {"platform": "zfs", "pools": pools, "t": int(time.time())}


# ---------- generic Linux (no ZFS): /proc/diskstats diffed + lsblk ----------

_DISK = {}                                            # name -> (read_sectors, write_sectors, t) for the per-disk diff


def _diskstats():
    try:
        with open("/proc/diskstats") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    out, now = {}, int(time.time())
    for ln in lines:
        f = ln.split()
        if len(f) < 14:
            continue
        name = f[2]
        if not re.match(r"^(sd[a-z]|vd[a-z]|nvme[0-9]+n[0-9]+)$", name):
            continue
        rd, wr = int(f[5]), int(f[9])
        prev = _DISK.get(name)
        if prev and now > prev[2]:
            dt = now - prev[2]
            out[name] = {"read": (rd - prev[0]) * 512 // dt, "write": (wr - prev[1]) * 512 // dt}
        _DISK[name] = (rd, wr, now)
    return out or None


def _lsblk_disks():
    """Whole-disk list from lsblk: {name: {model, size, rota}}. '' if unavailable."""
    raw = _run(["lsblk", "-d", "-o", "NAME,SIZE,ROTA,MODEL,TYPE", "disk"], timeout=4)
    out = {}
    for ln in raw.splitlines():
        f = ln.split()
        if len(f) < 5 or f[0].startswith("lsblk"):
            continue
        out[f[0]] = {"model": " ".join(f[3:]).strip()[:32], "size": _parse_size(f[1]) or 0, "rota": f[2] == "1"}
    return out


def linux_collect():
    zpool = _which_zpool()
    if zpool:
        cmds = {"status": _run([zpool, "status", "-v"], timeout=6), "iostat": _run([zpool, "iostat", "-v"], timeout=6)}
        c = zpool_collect(cmds)
        if c:
            return c
    ds = _diskstats()
    if not ds:
        return None
    disks = []
    meta = _lsblk_disks()
    for i, (name, io) in enumerate(sorted(ds.items()), 1):
        m = meta.get(name, {})
        disks.append({"n": i, "id": name, "state": "ONLINE", "read": io["read"], "write": io["write"],
                      "model": m.get("model", ""), "rota": m.get("rota", True)})
    if not disks:
        return None
    return {"platform": "diskstats", "pools": [{"name": "system", "type": "disks", "state": "ONLINE",
             "size": 0, "alloc": 0, "free": 0, "cap": 0, "read": sum(d["read"] for d in disks),
             "write": sum(d["write"] for d in disks), "disks": disks[:MAX_DISKS]}], "t": int(time.time())}


# ---------- entry point ----------

def collect(cmds=None, platform=None):
    """One sample of this computer's drives. Never raises: a platform with no rack returns None.
    `cmds` (a {name: text} map) injects pre-fetched output for tests; by default it shells out."""
    plat = platform or platform.system()
    if cmds is not None:
        return zpool_collect(cmds) if plat != "Darwin" else None
    if plat == "Darwin":
        return None                                   # macOS drives are covered by the hardware stats, not a rack
    if plat == "Linux":
        try:
            return linux_collect()
        except Exception:
            return None
    return None


# ---------- hub side ----------

def clean(d, now=None):
    """A report pushed by a reporter, forced into bounded plain values. None if it is not a dict with pools."""
    if not isinstance(d, dict):
        return None
    now = now if now is not None else time.time()
    plat = str(d.get("platform") or "")[:16]
    if plat and plat not in ("zfs", "diskstats", "truenas"):
        plat = "zfs"
    pools = []
    for p in (d.get("pools") if isinstance(d.get("pools"), list) else [])[:MAX_POOLS]:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "")[:60]
        if not name:
            continue
        disks = []
        for i, dk in enumerate((p.get("disks") if isinstance(p.get("disks"), list) else [])[:MAX_DISKS], 1):
            if not isinstance(dk, dict):
                continue
            disks.append({"n": i, "id": str(dk.get("id") or dk.get("n") or i)[:40],
                          "state": str(dk.get("state") or "UNKNOWN")[:16].upper(),
                          "read": _num(dk.get("read")) or 0, "write": _num(dk.get("write")) or 0,
                          "model": str(dk.get("model") or "")[:32], "rota": bool(dk.get("rota", True))})
        pr = _num(p.get("read")) or sum(x["read"] for x in disks)
        pw = _num(p.get("write")) or sum(x["write"] for x in disks)
        size = _num(p.get("size")) or 0
        alloc = _num(p.get("alloc")) or 0
        free = _num(p.get("free")) or max(0, size - alloc)
        cap = _num(p.get("cap"), 100)
        if cap is None:
            cap = round(100 * alloc / size) if size else 0
        pools.append({"name": name, "type": str(p.get("type") or "DISKS")[:16].upper(),
                      "state": str(p.get("state") or "UNKNOWN")[:16].upper(),
                      "size": size, "alloc": alloc, "free": free, "cap": cap,
                      "read": pr, "write": pw, "disks": disks})
    if not pools:
        return None
    return {"platform": plat or "zfs", "pools": pools, "t": min(int(now), int(_num(d.get("t"), 10**11) or now))}


def _num(v, hi=BIG):
    try:
        x = int(v)
        return None if x < 0 else min(x, hi)
    except (TypeError, ValueError, OverflowError):
        return None


def sample(h):
    """The numbers the hub keeps per report for a graph: [t, total read bytes/s, total write bytes/s]."""
    r = sum(p.get("read", 0) for p in (h or {}).get("pools", []))
    w = sum(p.get("write", 0) for p in (h or {}).get("pools", []))
    return [h["t"], int(r), int(w)]

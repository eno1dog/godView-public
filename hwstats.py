"""Hardware stats a reporter sends with its status, so the God View can show how hard a computer (above all the Mac Studio
running the local models) is working. Standard library only, no sudo.

macOS: CPU from `top`, memory from `vm_stat` + `memory_pressure`, swap from sysctl, GPU load and GPU memory from the
IOAccelerator's PerformanceStatistics (`ioreg`), loaded models from Ollama's `/api/ps`. Linux: /proc, plus `nvidia-smi` if present.
Power and temperatures need sudo on a Mac (`powermetrics`), so they are not collected.

`collect()` is slow-ish (top samples for one second): the beacon runs it in a background thread. `clean()` re-validates a
pushed report on the hub, forcing every field into bounded plain values.
"""
import json
import math
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.request

OLLAMA = os.environ.get("GODVIEW_OLLAMA", "http://127.0.0.1:11434")
MAX_MODELS = 8


def _run(args, timeout=5):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _sysctl(name):
    return _run(["sysctl", "-n", name]).strip()


def _pct(v):
    x = float(v)
    if not math.isfinite(x):
        raise ValueError("not a number")
    return round(max(0.0, min(100.0, x)), 1)


def ollama_models(base=None, opener=None):
    """Models Ollama has loaded right now: name, memory they hold, context length, when they unload. [] if Ollama is not running."""
    try:
        raw = (opener or (lambda u: urllib.request.urlopen(u, timeout=2).read()))((base or OLLAMA) + "/api/ps")
        out = []
        for m in json.loads(raw).get("models", [])[:MAX_MODELS]:
            out.append({"name": str(m.get("name") or m.get("model") or "")[:60], "vram": int(m.get("size_vram") or m.get("size") or 0),
                        "ctx": int(m.get("context_length") or 0), "quant": str((m.get("details") or {}).get("quantization_level") or "")[:16],
                        "runner": str(m.get("runner") or "")[:12], "expires": str(m.get("expires_at") or "")[:40]})
        return out
    except Exception:
        return []


# ---------- macOS ----------

def _mac_cpu():
    """CPU busy % over one second (the second `top` sample; the first is since boot)."""
    rows = re.findall(r"CPU usage:\s*([\d.]+)% user,\s*([\d.]+)% sys,\s*([\d.]+)% idle", _run(["top", "-l", "2", "-n", "0", "-s", "1"], timeout=8))
    return _pct(100 - float(rows[-1][2])) if rows else None


def _mac_mem():
    total = int(_sysctl("hw.memsize") or 0)
    vm = _run(["vm_stat"])
    page = int((re.search(r"page size of (\d+)", vm) or [0, 16384])[1])
    pages = {k.strip().strip('"'): int(v) for k, v in re.findall(r"^([^:]+):\s+(\d+)\.", vm, re.M)}
    wired = pages.get("Pages wired down", 0) * page
    used = (pages.get("Pages active", 0) + pages.get("Pages wired down", 0) + pages.get("Pages occupied by compressor", 0)) * page   # what Activity Monitor calls Memory Used, near enough
    free_pct = re.search(r"free percentage:\s*(\d+)%", _run(["memory_pressure", "-Q"]))
    swap = re.search(r"total = ([\d.]+)M\s+used = ([\d.]+)M", _sysctl("vm.swapusage"))
    return {"mem_total": total, "mem_used": min(used, total) if total else used, "mem_wired": wired,
            "pressure": _pct(100 - int(free_pct[1])) if free_pct else None,
            "swap_total": int(float(swap[1]) * 2**20) if swap else 0, "swap_used": int(float(swap[2]) * 2**20) if swap else 0}


def _mac_gpu():
    m = re.search(r'"PerformanceStatistics" = \{([^}]*)\}', _run(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"]))
    if not m:
        return {}
    s = m[1]
    util = re.search(r'"Device Utilization %"=(\d+)', s)
    inuse = re.search(r'"In use system memory"=(\d+)', s)
    return {"gpu": _pct(util[1]) if util else None, "gpu_mem": int(inuse[1]) if inuse else 0}


def _mac():
    boot = re.search(r"sec = (\d+)", _sysctl("kern.boottime"))
    d = {"chip": _sysctl("machdep.cpu.brand_string")[:40], "model": _sysctl("hw.model")[:30], "cores": int(_sysctl("hw.ncpu") or 0),
         "p_cores": int(_sysctl("hw.perflevel0.logicalcpu") or 0), "e_cores": int(_sysctl("hw.perflevel1.logicalcpu") or 0),
         "uptime": int(time.time() - int(boot[1])) if boot else 0, "cpu": _mac_cpu()}
    d.update(_mac_mem())
    d.update(_mac_gpu())
    return d


# ---------- Linux ----------

def _proc_cpu():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    return sum(v), v[3] + (v[4] if len(v) > 4 else 0)


def _linux():
    t0, i0 = _proc_cpu()
    time.sleep(1)
    t1, i1 = _proc_cpu()
    mi = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mi[k] = int(v.split()[0]) * 1024
    with open("/proc/uptime") as f:
        up = int(float(f.read().split()[0]))
    total, avail = mi.get("MemTotal", 0), mi.get("MemAvailable", 0)
    chip = ""
    try:
        with open("/proc/cpuinfo") as f:
            chip = (re.search(r"model name\s*:\s*(.+)", f.read()) or [0, ""])[1]
    except OSError:
        pass
    d = {"chip": " ".join(chip.split())[:40], "model": platform.machine()[:30], "cores": os.cpu_count() or 0, "p_cores": 0, "e_cores": 0,
         "uptime": up, "cpu": _pct(100 * (1 - (i1 - i0) / max(1, t1 - t0))),
         "mem_total": total, "mem_used": total - avail, "mem_wired": 0, "pressure": _pct(100 * (total - avail) / total) if total else None,
         "swap_total": mi.get("SwapTotal", 0), "swap_used": mi.get("SwapTotal", 0) - mi.get("SwapFree", 0)}
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"]).strip().splitlines()
        if out:
            try:
                g, mem = out[0].split(",")[:2]
                d.update(gpu=_pct(g), gpu_mem=int(float(mem)) * 2**20)
            except ValueError:
                pass
    return d


# ---------- network throughput (rx/tx in bytes per second, diffed between reports) ----------

_NET = {"t": 0, "rx": 0, "tx": 0}     # the cumulative byte counts from the last sample, and when we saw them


def _net_rate(rx, tx):
    """Bytes per second since the previous sample. {} on the very first sample (no baseline to diff against yet)."""
    t = time.time()
    out = {}
    if _NET["t"] and rx >= _NET["rx"] and tx >= _NET["tx"]:
        dt = t - _NET["t"]
        if dt > 0:
            out["net_rx"] = int((rx - _NET["rx"]) / dt)
            out["net_tx"] = int((tx - _NET["tx"]) / dt)
    _NET.update(t=t, rx=rx, tx=tx)
    return out


def _mac_net():
    """Cumulative bytes on every non-loopback interface (`netstat -ibn`), diffed into a rate. {} if it cannot be read."""
    raw = _run(["netstat", "-ibn", "-f", "inet"])
    if not raw:
        return {}
    rx = tx = 0
    for line in raw.splitlines():
        f = line.split()
        if len(f) < 10 or f[0] in ("Name", "Network") or f[0].startswith("lo"):
            continue
        try:
            rx += int(f[6]); tx += int(f[9])      # Ibytes Obytes: Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes
        except ValueError:
            continue
    return _net_rate(rx, tx)


def _linux_net():
    try:
        with open("/proc/net/dev") as f:
            raw = f.read()
    except OSError:
        return {}
    rx = tx = 0
    for line in raw.splitlines():
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        if name.strip() == "lo":
            continue
        p = rest.split()
        if len(p) < 16:
            continue
        try:
            rx += int(p[0]); tx += int(p[8])      # rxbytes txbytes: rxbytes rxpackets rxerrs rxdrop rxfifo rxframe rxmulti txbytes ...
        except ValueError:
            continue
    return _net_rate(rx, tx)


def collect():
    """One sample of this computer's hardware. Never raises: a part that cannot be read is left out."""
    try:
        d = _mac() if platform.system() == "Darwin" else _linux() if platform.system() == "Linux" else {}
    except Exception:
        d = {}
    try:
        d["load"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        pass
    try:
        du = shutil.disk_usage("/System/Volumes/Data" if os.path.isdir("/System/Volumes/Data") else "/")
        d.update(disk_total=du.total, disk_used=du.used)
    except OSError:
        pass
    try:
        d.update(_mac_net() if platform.system() == "Darwin" else _linux_net() if platform.system() == "Linux" else {})
    except Exception:
        pass
    d["models"] = ollama_models()
    d["t"] = int(time.time())
    return d


# ---------- hub side ----------

BIG = 2**50     # 1 PiB: anything larger is nonsense


def clean(d, now=None):
    """A report pushed by a reporter, forced into bounded plain values. None if it is not a dict."""
    if not isinstance(d, dict):
        return None
    now = now if now is not None else time.time()

    def num(k, hi=BIG):
        try:
            v = d.get(k)
            return None if v is None else max(0, min(int(v), hi))
        except (TypeError, ValueError, OverflowError):
            return None

    def pct(k):
        try:
            v = d.get(k)
            return None if v is None else _pct(v)
        except (TypeError, ValueError, OverflowError):
            return None

    out = {"chip": str(d.get("chip") or "")[:40], "model": str(d.get("model") or "")[:30],
           "cores": num("cores", 4096) or 0, "p_cores": num("p_cores", 4096) or 0, "e_cores": num("e_cores", 4096) or 0,
           "uptime": num("uptime", 10**9) or 0, "cpu": pct("cpu"), "gpu": pct("gpu"), "pressure": pct("pressure"),
           "mem_total": num("mem_total") or 0, "mem_used": num("mem_used") or 0, "mem_wired": num("mem_wired") or 0,
           "swap_total": num("swap_total") or 0, "swap_used": num("swap_used") or 0, "gpu_mem": num("gpu_mem") or 0,
           "disk_total": num("disk_total") or 0, "disk_used": num("disk_used") or 0,
           "net_rx": num("net_rx"), "net_tx": num("net_tx"),
           "t": min(int(now), num("t", 10**11) or int(now))}
    try:
        loads = []
        for x in (d.get("load") or [])[:3]:
            try:
                f = float(x)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(f):
                loads.append(round(max(0.0, min(f, 10000.0)), 2))
        out["load"] = loads
    except (TypeError, ValueError):
        out["load"] = []
    models = []
    for m in (d.get("models") if isinstance(d.get("models"), list) else [])[:MAX_MODELS]:
        if not isinstance(m, dict) or not str(m.get("name") or "").strip():
            continue
        try:
            models.append({"name": str(m["name"])[:60], "vram": max(0, min(int(m.get("vram") or 0), BIG)), "ctx": max(0, min(int(m.get("ctx") or 0), 10**8)),
                           "quant": str(m.get("quant") or "")[:16], "runner": str(m.get("runner") or "")[:12], "expires": str(m.get("expires") or "")[:40]})
        except (TypeError, ValueError, OverflowError):
            continue
    out["models"] = models
    return out


def sample(h):
    """The few numbers the hub keeps per report for graphs: [t, cpu, gpu, mem %, pressure, swap GiB*10]."""
    mem = round(100 * h["mem_used"] / h["mem_total"], 1) if h.get("mem_total") else None
    return [h["t"], h.get("cpu"), h.get("gpu"), mem, h.get("pressure"), round(h.get("swap_used", 0) / 2**30 * 10)]

"""Optional password login for herdr-web (standard library only).

Off by default: the server listens on 127.0.0.1 only and needs no password. Turn it on with `--auth`, or
automatically whenever you bind to anything other than loopback (`--bind 0.0.0.0`, a Tailscale address...).

    python3 server.py --set-password        # prompts twice, stores a scrypt hash in ~/.config/herdr-web/auth.json
    python3 server.py --bind 100.x.y.z      # refuses to start unless a password has been set

Nothing here sends a password anywhere: it is hashed with scrypt and compared in constant time. The connection
itself is plain HTTP, so use it over a private network or tunnel that encrypts (Tailscale, SSH, a TLS proxy).
"""
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path

SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
PBKDF2_ROUNDS = 600_000
MIN_PASSWORD = 10
SESSION_TTL = 12 * 3600          # seconds a login stays valid
REMEMBER_TTL = 180 * 24 * 3600   # "keep me signed in": half a year, renewed while used, saved across hub restarts
MAX_FAILS, WINDOW_S, LOCK_S = 5, 600, 60
MAX_DEVICES = 20                 # phones and tablets signed in with the app
DEVICE_PREFIX = "gvd_"           # an app token is recognizable, and never mistaken for an agent key
COOKIE = "hw_session"


def config_path():
    d = os.environ.get("HERDR_WEB_CONFIG_DIR") or (Path.home() / ".config" / "herdr-web")
    return Path(d) / "auth.json"


def sessions_path():
    return config_path().with_name("sessions.json")


def devices_path():
    return config_path().with_name("devices.json")


def hash_password(password, salt=None):
    salt = salt if salt is not None else secrets.token_bytes(16)
    if not hasattr(hashlib, "scrypt"):                    # Apple's own Python 3.9 is built without it
        return {"alg": "pbkdf2", "n": PBKDF2_ROUNDS, "salt": salt.hex(), "hash": hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS).hex()}
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return {"alg": "scrypt", **{k: SCRYPT[k] for k in ("n", "r", "p")}, "salt": salt.hex(), "hash": digest.hex()}


def verify_password(password, record):
    """Constant-time check of `password` against a stored record. Any malformed record is simply a failure."""
    try:
        salt = bytes.fromhex(record["salt"])
        want = bytes.fromhex(record["hash"])
        if record.get("alg") == "pbkdf2":
            return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode(), salt, record["n"], len(want)), want)
        got = hashlib.scrypt(password.encode(), salt=salt, n=record["n"], r=record["r"], p=record["p"], dklen=len(want))
    except AttributeError:                                # no scrypt in this Python, or not a record at all
        return False
    except (KeyError, ValueError, TypeError, OverflowError):
        return False
    return hmac.compare_digest(got, want)


def save_record(record, path=None):
    path = Path(path or config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # owner-only, even though it is only a hash
    with os.fdopen(fd, "w") as f:
        json.dump(record, f)


def load_record(path=None):
    try:
        rec = json.loads(Path(path or config_path()).read_text())
        return rec if isinstance(rec, dict) and "hash" in rec and "salt" in rec else None
    except (OSError, ValueError):
        return None


def _token_key(token):
    """Sessions are kept by the SHA-256 of their token, so the file on disk never holds a usable cookie."""
    return hashlib.sha256(str(token or "").encode()).hexdigest()


class Sessions:
    """Server-side login sessions. A token is random and unguessable; it expires on its own.

    With `path`, remembered sessions ("keep me signed in on this device") are saved there (hashed tokens, owner-only)
    so a phone stays signed in across hub restarts, and their life is renewed while they are used. Short sessions
    stay in memory only.
    """

    def __init__(self, ttl=SESSION_TTL, remember_ttl=REMEMBER_TTL, path=None):
        self.ttl, self.remember_ttl, self.path = ttl, remember_ttl, Path(path) if path else None
        self._tokens, self._lock = {}, threading.Lock()
        if self.path:
            self._load()

    def _load(self):
        try:
            d = json.loads(self.path.read_text())
            tokens = d.get("tokens", d) if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return
        now = time.time()
        with self._lock:
            for k, rec in (tokens.items() if isinstance(tokens, dict) else []):
                if not isinstance(rec, dict):
                    continue
                exp, created = rec.get("exp"), rec.get("created")
                if isinstance(k, str) and len(k) == 64 and isinstance(exp, (int, float)) and exp > now:
                    self._tokens[k] = {"exp": exp, "created": created if isinstance(created, (int, float)) else now, "remember": True}

    def _save_locked(self):
        """Write remembered sessions atomically, owner-only. Caller holds self._lock."""
        if not self.path:
            return
        keep = {k: v for k, v in self._tokens.items() if v.get("remember")}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"tokens": keep}, f)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def create(self, now, remember=False):
        token = secrets.token_urlsafe(32)
        key = _token_key(token)
        ttl = self.remember_ttl if remember else self.ttl
        with self._lock:
            self._tokens = {k: r for k, r in self._tokens.items() if r["exp"] > now}
            self._tokens[key] = {"exp": now + ttl, "created": now, "remember": bool(remember)}
            if remember:
                self._save_locked()
        return token

    def valid(self, token, now):
        key = _token_key(token)
        with self._lock:
            rec = self._tokens.get(key)
            if rec is None:
                return False
            if rec["exp"] <= now:
                del self._tokens[key]
                if rec.get("remember"):
                    self._save_locked()
                return False
            if rec.get("remember") and now + self.remember_ttl > rec["exp"] + 86400:
                rec["exp"] = now + self.remember_ttl                 # used again: keep the device signed in
                self._save_locked()
            return True

    def revoke(self, token):
        key = _token_key(token)
        with self._lock:
            rec = self._tokens.pop(key, None)
            if rec and rec.get("remember"):
                self._save_locked()


class DevicesFull(Exception):
    pass


class Devices:
    """Phones and tablets signed in with the app. Each has its own named token, sent as `Authorization: Bearer`,
    that can be revoked without touching the others.

    Only the SHA-256 of a token is kept (owner-only file). A device lasts REMEMBER_TTL and is renewed while it is used.
    The file remembers which password the devices signed in with: after a password change and a restart they all have
    to sign in again, which is also the way to shut out a lost phone from the hub itself.
    """

    def __init__(self, path=None, record=None, ttl=REMEMBER_TTL):
        self.path, self.ttl = Path(path) if path else None, ttl
        self._pw = _token_key((record or {}).get("hash"))
        self._devices, self._lock = {}, threading.Lock()      # hashed token -> {id, name, created, seen, push?}
        if self.path:
            self._load()

    def _load(self):
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(d, dict) or d.get("password") != self._pw or not isinstance(d.get("devices"), dict):
            return
        for k, r in d["devices"].items():
            if (len(k) == 64 and isinstance(r, dict) and all(isinstance(r.get(x), str) for x in ("id", "name"))
                    and all(isinstance(r.get(x), (int, float)) for x in ("created", "seen"))):
                self._devices[k] = {x: r[x] for x in ("id", "name", "created", "seen")}
                if isinstance(r.get("push"), dict) and all(isinstance(r["push"].get(x), str) for x in ("token", "env")):
                    self._devices[k]["push"] = {x: r["push"][x] for x in ("token", "env", "events") if x in r["push"]}
                if isinstance(r.get("live"), dict) and all(isinstance(r["live"].get(x), str) for x in ("token", "env")) and isinstance(r["live"].get("t"), (int, float)):
                    self._devices[k]["live"] = {x: r["live"][x] for x in ("token", "env", "t")}

    def _save_locked(self):
        """Write atomically, owner-only. Raises OSError: a device that can't be saved or removed must not look like it was."""
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"password": self._pw, "devices": self._devices}, f)
            os.replace(tmp, self.path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise

    def _live(self, rec, now):
        return rec["seen"] + self.ttl > now

    def create(self, name, now):
        """Sign a device in: (token, its public record). The token is shown this once and never stored."""
        name = "".join(c for c in str(name or "") if c.isprintable()).strip()[:60] or "unnamed device"
        token = DEVICE_PREFIX + secrets.token_urlsafe(32)
        key = _token_key(token)
        rec = {"id": secrets.token_hex(8), "name": name, "created": now, "seen": now}
        with self._lock:
            self._devices = {k: r for k, r in self._devices.items() if self._live(r, now)}
            if len(self._devices) >= MAX_DEVICES:
                raise DevicesFull
            self._devices[key] = rec
            try:
                self._save_locked()
            except OSError:
                del self._devices[key]
                raise
        return token, dict(rec)

    def check(self, token, now):
        """The device this token belongs to, or None."""
        if not isinstance(token, str) or not token.startswith(DEVICE_PREFIX):
            return None
        with self._lock:
            rec = self._devices.get(_token_key(token))
            if rec is None or not self._live(rec, now):
                return None
            if now - rec["seen"] > 86400:                      # used again: renew it, writing at most once a day
                rec["seen"] = now
                try:
                    self._save_locked()
                except OSError:
                    pass
            return dict(rec)

    def set_push(self, device_id, target):
        """Where to send this device's notifications ({"token", "env", "events"}), or None to stop. Kept with the sign-in, so
        signing a device out also ends its notifications. An address belongs to one device: the newest one."""
        with self._lock:
            rec = next((r for r in self._devices.values() if r["id"] == device_id), None)
            if rec is None:
                return False
            if rec.get("push") != target:
                for r in self._devices.values():
                    if r is rec or (target and (r.get("push") or {}).get("token") == target["token"]):
                        r.pop("push", None)
                if target:
                    rec["push"] = dict(target)
                self._save_locked()
            return True

    def push_targets(self, now):
        """[(device id, target)] for every signed-in device that wants notifications."""
        with self._lock:
            return [(r["id"], dict(r["push"])) for r in self._devices.values() if r.get("push") and self._live(r, now)]

    def drop_push(self, device_id, target):
        """Forget an address Apple says is gone, unless the device has given a new one since."""
        with self._lock:
            for r in self._devices.values():
                if r["id"] == device_id and (r.get("push") or {}).get("token") == target["token"]:
                    del r["push"]
                    self._save_locked()

    def set_live(self, device_id, target):
        """Where this device's Lock Screen status is updated ({"token", "env", "t": when it began}), or None once it is gone."""
        with self._lock:
            rec = next((r for r in self._devices.values() if r["id"] == device_id), None)
            if rec is None:
                return False
            if rec.get("live") != target:
                rec.pop("live", None)
                if target:
                    rec["live"] = dict(target)
                self._save_locked()
            return True

    def live_targets(self, now):
        with self._lock:
            return [(r["id"], dict(r["live"])) for r in self._devices.values() if r.get("live") and self._live(r, now)]

    def drop_live(self, device_id, target):
        """Forget it, unless the device has begun a new one since."""
        with self._lock:
            for r in self._devices.values():
                if r["id"] == device_id and (r.get("live") or {}).get("token") == target["token"]:
                    del r["live"]
                    self._save_locked()

    def list(self, now):
        """What may be shown: never a token or a push address."""
        with self._lock:
            return sorted(({**{k: v for k, v in r.items() if k not in ("push", "live")}, "notifies": "push" in r} for r in self._devices.values() if self._live(r, now)), key=lambda r: r["created"])

    def revoke(self, device_id):
        """Sign a device out by its id. It is refused from now on even if the file can't be written (that raises OSError)."""
        with self._lock:
            key = next((k for k, r in self._devices.items() if r["id"] == device_id), None)
            if key is None:
                return False
            del self._devices[key]
            self._save_locked()
            return True


class LoginLimiter:
    """After MAX_FAILS wrong passwords within WINDOW_S from one address, refuse that address for LOCK_S."""

    def __init__(self):
        self._fails, self._locked, self._lock = {}, {}, threading.Lock()

    def check(self, key, now):
        """(allowed, seconds_to_wait)"""
        with self._lock:
            until = self._locked.get(key, 0)
            if until > now:
                return False, int(until - now) + 1
            self._locked.pop(key, None)
            return True, 0

    def fail(self, key, now):
        with self._lock:
            times = [t for t in self._fails.get(key, []) if now - t < WINDOW_S] + [now]
            self._fails[key] = times
            if len(times) >= MAX_FAILS:
                self._locked[key] = now + LOCK_S
                self._fails.pop(key, None)

    def success(self, key):
        with self._lock:
            self._fails.pop(key, None)
            self._locked.pop(key, None)


def is_loopback(host):
    h = (host or "").strip("[]").lower()
    return h in ("localhost", "::1") or h.startswith("127.")


def check_bind(bind, auth_flag, has_password):
    """Why the server must refuse to start with these options, or None if they are fine."""
    needs_auth = auth_flag or not is_loopback(bind)
    if needs_auth and not has_password:
        why = "binding to a non-loopback address" if not is_loopback(bind) else "--auth"
        return (f"{why} needs a password. Run `python3 server.py --set-password` first. "
                "Anyone who can reach this server could otherwise type into your agents.")
    return None


def bearer(header):
    """The token in an `Authorization: Bearer ...` header, or None."""
    kind, _, token = (header or "").strip().partition(" ")
    return token.strip() or None if kind.lower() == "bearer" else None


def session_from_cookie(header):
    try:
        c = SimpleCookie()
        c.load(header or "")
        return c[COOKIE].value if COOKIE in c else None
    except Exception:
        return None


def set_password_interactive(path=None):
    if not sys.stdin.isatty():
        print("Run this in a terminal: the password is read without echo.", file=sys.stderr)
        return 1
    a = getpass.getpass("New God View password (10 characters or more; it isn't shown): ")
    if len(a) < MIN_PASSWORD:
        print(f"Too short: use at least {MIN_PASSWORD} characters.", file=sys.stderr)
        return 1
    if a != getpass.getpass("Repeat it: "):
        print("They don't match.", file=sys.stderr)
        return 1
    save_record(hash_password(a), path)
    print(f"Saved (hashed) to {path or config_path()}")
    return 0

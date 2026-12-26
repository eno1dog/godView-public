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
COOKIE = "hw_session"


def config_path():
    d = os.environ.get("HERDR_WEB_CONFIG_DIR") or (Path.home() / ".config" / "herdr-web")
    return Path(d) / "auth.json"


def sessions_path():
    return config_path().with_name("sessions.json")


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
    a = getpass.getpass("New herdr-web password: ")
    if len(a) < MIN_PASSWORD:
        print(f"Too short: use at least {MIN_PASSWORD} characters.", file=sys.stderr)
        return 1
    if a != getpass.getpass("Repeat it: "):
        print("They don't match.", file=sys.stderr)
        return 1
    save_record(hash_password(a), path)
    print(f"Saved (hashed) to {path or config_path()}")
    return 0

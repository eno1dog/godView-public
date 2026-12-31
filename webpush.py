"""Web Push (VAPID + aes128gcm) for the God View PWA.

Standard library + the optional `cryptography` package, imported lazily so the hub still starts and runs
without it (push simply reports itself unavailable). Keys, event choices and subscriptions live in
push.json, owner-only and gitignored. Payloads are generic: they name the agent, workspace and computer,
never prompt text or terminal contents.
"""
import base64
import hashlib
import hmac
import json
import os
import queue
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import alerts as alert_rules

MAX_SUBS = 20
RECORD_SIZE = 4096
TTL_S = 12 * 3600
VAPID_TTL_S = 12 * 3600
VAPID_SLACK_S = 300
RETRIES = 2
BACKOFF_S = (0.5, 1.5)
DEFAULT_SUBJECT = "mailto:godview@example.com"
LEGACY_SUBJECTS = {"mailto:godview@localhost"}          # Apple rejects this with 403 BadJwtToken

EVENTS = ("blocked", "finished", "stuck", "loop", "computer", "service", "idea", "review")
APP_DEFAULT_EVENTS = ("blocked", "finished", "stuck")                       # a phone with the app chooses its own; this is what its switch promises
DEFAULT_EVENTS = ("blocked", "loop", "computer", "service", "review")   # ideas and finished work are opt-in: noisy as pushes
EVENT_DELIVERY = {                                      # event -> (TTL seconds, Urgency)
    "blocked": (4 * 3600, "high"),
    "finished": (4 * 3600, "high"),
    "stuck": (2 * 3600, "high"),
    "loop": (12 * 3600, "high"),
    "computer": (6 * 3600, "high"),
    "service": (12 * 3600, "high"),
    "review": (24 * 3600, "normal"),
    "idea": (24 * 3600, "low"),
}
FINISHED_DEDUPE_S, FINISHED_PER_HOUR = 30, 40           # its own limits, so finished work never uses up the alerts for an agent waiting on you

# The push services browsers actually use. Keeping a list (instead of posting to any https URL) also keeps
# a subscription from turning the hub into an SSRF proxy for its own private network.
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "android.googleapis.com",
              "updates.push.services.mozilla.com", "notify.windows.com")


class PushError(ValueError):
    pass


HELD_EVENTS = ("blocked", "finished")      # while you use the app these only show there; the hub sends them on later if you didn't deal with them


def _clip(s, n):
    return re.sub(r"[\s\r\n\t]+", " ", str(s or "")).strip()[:n]


def _join(parts, sep=" · "):
    out = []
    for x in parts:
        if x and x not in out:
            out.append(x)
    return sep.join(out)


def _b64u_encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(s):
    if not isinstance(s, str):
        raise PushError("bad base64url value")
    s = s.strip()
    if not s or len(s) > 8192 or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", s):
        raise PushError("bad base64url value")
    try:
        raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except Exception as e:                                  # noqa: BLE001
        raise PushError("bad base64url value") from e
    if _b64u_encode(raw) != s.rstrip("="):
        raise PushError("bad base64url value")
    return raw


def _crypto():
    """Import cryptography only when push is actually used."""
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except ImportError as e:                                  # pragma: no cover - exercised via monkeypatch in tests
        raise PushError("web push needs Python's cryptography package (install it with: pip install cryptography)") from e
    from types import SimpleNamespace
    return SimpleNamespace(ec=ec, hashes=hashes, serialization=serialization, HKDFExpand=HKDFExpand,
                           AESGCM=AESGCM, decode_dss_signature=decode_dss_signature)


def crypto_available():
    try:
        _crypto()
        return True
    except PushError:
        return False


def validate_endpoint(url):
    u = str(url or "").strip()
    if not u or len(u) > 2048:
        raise PushError("bad push endpoint")
    try:
        p = urllib.parse.urlparse(u)
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError as e:
        raise PushError("bad push endpoint") from e
    if p.scheme != "https" or not host or p.username or p.password or port not in (None, 443) or p.fragment:
        raise PushError("push endpoint must be an https address from a supported push service")
    allowed = host in PUSH_HOSTS or host.endswith(".notify.windows.com")
    if not allowed:
        raise PushError("unsupported push service")
    return u


def validate_subscription(sub):
    if not isinstance(sub, dict):
        raise PushError("subscription must be an object")
    endpoint = validate_endpoint(sub.get("endpoint"))
    keys = sub.get("keys")
    if not isinstance(keys, dict):
        raise PushError("subscription is missing its keys")
    p256dh = _b64u_decode(keys.get("p256dh"))
    auth = _b64u_decode(keys.get("auth"))
    if len(p256dh) != 65 or p256dh[0] != 4:
        raise PushError("bad p256dh key")
    if len(auth) != 16:
        raise PushError("bad auth secret")
    return {"endpoint": endpoint, "keys": {"p256dh": _b64u_encode(p256dh), "auth": _b64u_encode(auth)}}


def validate_subject(subject):
    s = str(subject or "").strip()
    if len(s) <= 300 and (s.startswith("mailto:") and "@" in s[7:] or s.startswith("https://") and len(s) > 8):
        return DEFAULT_SUBJECT if s in LEGACY_SUBJECTS else s
    return DEFAULT_SUBJECT


def validate_events(events):
    """Keep only known event names, in a stable order, without duplicates."""
    if not isinstance(events, (list, tuple)):
        raise PushError("events must be a list")
    wanted = {e for e in events if isinstance(e, str) and e in EVENTS}
    return [e for e in EVENTS if e in wanted]


def blocked_payload(key, name="", workspace="", machine="", now=None, unread=False):
    """The generic approval notification. Names the agent and computer, never the prompt. `unread`: the hub can't read what it asks."""
    key = str(key or "")
    t = int(now if now is not None else time.time())
    body = _join([_clip(name, 60), _clip(workspace, 50), _clip(machine, 50)])
    body = (body + " is waiting on you") if body else "An agent is waiting on you"
    if unread:
        body += ", but God View can't read why. Open its screen."
    return {"title": "Can't read what it asks" if unread else "Approval needed", "body": body, "tag": f"blocked:{key}",
            "url": "/godview#sel=" + urllib.parse.quote(key, safe=""), "pane": key, "event": "blocked", "t": t}


def event_payload(event, key, name="", workspace="", detail="", machine="", generic="", pane="", url="", now=None):
    """A generic notification for one alert event, with a deep link to the useful place in God View."""
    if event == "blocked":
        return blocked_payload(key, name=name, workspace=workspace, machine=machine, now=now)
    key = str(key or "")
    t = int(now if now is not None else time.time())
    name_s, ws_s, machine_s = _clip(name, 60), _clip(workspace, 50), _clip(machine, 50)
    detail_s, generic_s = _clip(detail, 180), _clip(generic, 180)
    body = detail_s or generic_s or "Something needs your attention in God View"
    out = {"title": "God View", "body": body, "tag": (f"{event}:{key}"[:200] or event),
           "url": url or "/godview", "event": event, "t": t}
    if event == "finished":
        who = _join([name_s, ws_s, machine_s])
        out["title"], out["body"] = "Finished", who or "An agent finished"
        out["url"], out["pane"] = url or "/godview#sel=" + urllib.parse.quote(key, safe=""), key
    elif event == "stuck":
        who = _join([name_s, ws_s, machine_s])
        out["title"], out["body"] = ("Stopped at its limit", who or detail_s) if detail_s else ("May be stuck", who or "An agent may be stuck")
        out["url"], out["pane"] = url or "/godview#sel=" + urllib.parse.quote(key, safe=""), key
    elif event == "loop":
        low = detail_s.lower()
        if low.startswith("stopped:"):
            out["title"], reason = "Loop stopped", detail_s[8:].strip()
        elif low.startswith("paused:"):
            out["title"], reason = "Loop paused", detail_s[7:].strip()
        else:
            out["title"], reason = "Loop update", detail_s
        who = _join([name_s, machine_s], ": ")
        out["body"] = _clip((who + ": " if who else "") + (reason or "a self-improvement loop needs a look"), 180)
        if pane:
            out["url"] = "/godview#sel=" + urllib.parse.quote(str(pane), safe="")
            out["pane"] = str(pane)
    elif event == "review":
        out["title"] = "Ready to review"
        what = _join([name_s, ws_s])
        out["body"] = _clip((what + " is ready to review") if what else "An agent branch is ready to review", 180)
        out["url"], out["view"] = url or "/godview#inbox", "inbox"
    elif event == "computer":
        if key.startswith("silent:") or "has not reported" in detail_s:
            out["title"] = "Computer offline"
        elif key.startswith("back:") or "reporting again" in detail_s:
            out["title"] = "Computer back online"
        else:
            out["title"] = "Computer needs attention"
        out["url"], out["view"] = url or "/godview#changes", "changes"
    elif event == "service":
        low = detail_s.lower()
        if key.endswith(":ok") or "fine again" in low:
            out["title"] = "Service is fine again"
        elif key.endswith(":warn"):
            out["title"] = "Service needs a look"
        else:
            out["title"] = "Service needs attention"
        out["url"], out["view"] = url or "/godview#changes", "changes"
    elif event == "idea":
        out["title"] = "New ideas"
        out["url"], out["view"] = url or "/godview#inbox", "inbox"
    if pane and event != "loop":
        out["pane"] = str(pane)
    return out


def test_payload():
    return {"title": "God View", "body": "Test notification: your phone is connected.", "tag": "godview-test",
            "url": "/godview", "event": "test", "t": int(time.time())}


class WebPush:
    def __init__(self, path, transport=None, clock=time.time, background=True, subject=DEFAULT_SUBJECT,
                 retries=RETRIES, backoff=BACKOFF_S, sleep=time.sleep):
        self.path = Path(path)
        self.clock, self.background, self.subject = clock, background, validate_subject(subject)
        self._transport = transport or self._http_send
        self._retries = max(0, int(retries))
        self._backoff = tuple(backoff or ())
        self._sleep = sleep
        self._lock = threading.RLock()
        self._vapid = {}
        self._subs = []
        self._events = list(DEFAULT_EVENTS)
        self._quiet_until = 0.0
        self.last = {"t": None, "ok": None, "error": None}
        self._seen = {}          # dedupe key -> time
        self._sent = []          # times of recent sends (hourly cap)
        self._sent_finished = []  # the same for finished work, counted apart
        self._queue = queue.Queue(maxsize=64)
        self._worker = None
        self._queued_tags = set()
        self._jwt_cache = {}     # (aud, subject, public key) -> (token, exp)
        self.apps = None         # phones with the app (AppPhones), which share these limits and quiet hours but choose their own events
        self._load()

    # ---- state file (owner-only) ----
    def _load(self):
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        vapid_changed = False
        if isinstance(d.get("vapid"), dict) and isinstance(d["vapid"].get("private"), str):
            self._vapid = dict(d["vapid"])
            old_subject = self._vapid.get("subject")
            self._vapid["subject"] = validate_subject(old_subject or self.subject)
            vapid_changed = old_subject is not None and self._vapid["subject"] != old_subject
        if isinstance(d.get("events"), list):
            try:
                self._events = validate_events(d["events"])
            except PushError:
                self._events = list(DEFAULT_EVENTS)
        if d.get("quiet_until") is not None:
            try:
                self._quiet_until = max(0.0, float(d["quiet_until"]))
            except (TypeError, ValueError):
                self._quiet_until = 0.0
        subs = []
        if isinstance(d.get("subscriptions"), list):
            for s in d["subscriptions"]:
                try:
                    c = validate_subscription(s)
                except PushError:
                    continue
                if s.get("t") is not None:
                    try:
                        c["t"] = float(s["t"])
                    except (TypeError, ValueError):
                        c["t"] = 0
                if not any(x["endpoint"] == c["endpoint"] for x in subs):
                    subs.append(c)
        self._subs = subs[:MAX_SUBS]
        if isinstance(d.get("last"), dict) and d["last"].get("t") is not None:
            self.last = {"t": d["last"].get("t"), "ok": bool(d["last"].get("ok")),
                         "error": _clip(d["last"].get("error"), 120) if d["last"].get("error") else None,
                         "sent": d["last"].get("sent"), "failed": d["last"].get("failed"),
                         "dead": d["last"].get("dead")}
            if d["last"].get("event"):
                self.last["event"] = _clip(d["last"].get("event"), 20)
        if vapid_changed and self._vapid:
            self._save_locked()                              # Apple rejects the legacy localhost subject: persist the fix

    def _save_locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"vapid": self._vapid, "subscriptions": self._subs,
                              "events": self._events, "quiet_until": self._quiet_until, "last": self.last})
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "w") as f:
                f.write(payload)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ---- VAPID keys ----
    def _read_key_locked(self, c):
        raw = _b64u_decode(self._vapid.get("private"))
        if len(raw) != 32:
            raise PushError("push.json has a bad VAPID key")
        try:
            key = c.ec.derive_private_key(int.from_bytes(raw, "big"), c.ec.SECP256R1())
        except ValueError as e:
            raise PushError("push.json has a bad VAPID key") from e
        pub = key.public_key().public_bytes(c.serialization.Encoding.X962, c.serialization.PublicFormat.UncompressedPoint)
        return key, pub, validate_subject(self._vapid.get("subject") or self.subject)

    def _ensure_vapid_locked(self, c):
        if not self._vapid.get("private"):
            key = c.ec.generate_private_key(c.ec.SECP256R1())
            raw = key.private_numbers().private_value.to_bytes(32, "big")
            self._vapid = {"private": _b64u_encode(raw), "subject": validate_subject(self.subject)}
            self._save_locked()
        return self._read_key_locked(c)

    def _recipients(self, event=None):
        """Who gets this event: browsers by the shared choices, phones with the app by their own. None: everyone."""
        subs = self._subs if event is None or event in self._events else []
        everyone = list(subs) + (self.apps.targets(event) if self.apps else [])       # an app's phone is a tuple, not a dict
        front = self.apps.front() if self.apps and event is not None else set()
        if not front:
            return everyone
        here = [s for s in everyone if isinstance(s, tuple) and s[0] in front]        # the app is in front of you on one: the others stay quiet
        return here if here or event in HELD_EVENTS else everyone

    # ---- public state / subscriptions ----
    def public(self):
        avail = crypto_available()
        now = self.clock()
        with self._lock:
            quiet_left = max(0, int(round(self._quiet_until - now))) if self._quiet_until > now else 0
            out = {"available": avail, "enabled": False, "count": len(self._subs), "public_key": None,
                   "events": list(self._events), "event_options": list(EVENTS), "last": dict(self.last),
                   "quiet_until": self._quiet_until if quiet_left else 0, "quiet_left_s": quiet_left}
            if avail:
                try:
                    c = _crypto()
                    _, pub, _ = self._ensure_vapid_locked(c)
                    out["public_key"] = _b64u_encode(pub)
                    out["enabled"] = bool(self._subs)
                except PushError as e:
                    out["available"] = False
                    out["error"] = str(e)
            else:
                out["error"] = "web push needs Python's cryptography package (install it with: pip install cryptography)"
            return out

    def subscribe(self, sub, now=None):
        c = _crypto()
        clean = validate_subscription(sub)
        try:
            c.ec.EllipticCurvePublicKey.from_encoded_point(c.ec.SECP256R1(), _b64u_decode(clean["keys"]["p256dh"]))
        except Exception as e:                              # noqa: BLE001
            raise PushError("bad p256dh key") from e
        now = self.clock() if now is None else now
        with self._lock:
            self._ensure_vapid_locked(c)
            subs = [s for s in self._subs if s["endpoint"] != clean["endpoint"]]
            if len(subs) >= MAX_SUBS:
                raise PushError("too many subscribed phones")
            clean["t"] = now
            self._subs = subs + [clean]
            self._save_locked()
            return self.public()

    def unsubscribe(self, endpoint=None):
        ep = endpoint if isinstance(endpoint, str) else ""
        ep = ep.strip()
        if not ep or len(ep) > 2048:
            raise PushError("missing subscription endpoint")
        with self._lock:
            before = len(self._subs)
            self._subs = [s for s in self._subs if s["endpoint"] != ep]
            if len(self._subs) != before:
                self._save_locked()
            return self.public()

    def unsubscribe_all(self):
        with self._lock:
            if self._subs:
                self._subs = []
                self._save_locked()
            return self.public()

    def set_events(self, events):
        evs = validate_events(events)
        with self._lock:
            self._events = evs
            self._save_locked()
            return self.public()

    def set_quiet(self, minutes, now=None):
        """Pause real alerts for a number of minutes (0 resumes immediately). Test notifications still send."""
        try:
            m = float(minutes)
        except (TypeError, ValueError):
            raise PushError("quiet_minutes must be a number") from None
        if not (0 <= m <= 1440):
            raise PushError("quiet_minutes must be between 0 and 1440")
        now = self.clock() if now is None else now
        with self._lock:
            self._quiet_until = 0.0 if m == 0 else now + m * 60
            self._save_locked()
            return self.public()

    # ---- RFC 8291 encryption and RFC 8292 VAPID auth ----
    def _vapid_authorization(self, endpoint, key, pub, subject, now):
        c = _crypto()
        p = urllib.parse.urlparse(endpoint)
        aud = f"{p.scheme}://{p.netloc}"
        pub_b64 = _b64u_encode(pub)
        cache_key = (aud, subject, pub_b64)
        with self._lock:
            hit = self._jwt_cache.get(cache_key)
            if hit and now < hit[1] - VAPID_SLACK_S:
                return f"vapid t={hit[0]}, k={pub_b64}"
            header = _b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
            exp = int(now) + VAPID_TTL_S
            claims = _b64u_encode(json.dumps({"aud": aud, "exp": exp, "sub": subject}, separators=(",", ":")).encode())
            signing = f"{header}.{claims}".encode()
            der = key.sign(signing, c.ec.ECDSA(c.hashes.SHA256()))
            r, s = c.decode_dss_signature(der)
            sig = _b64u_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
            token = f"{header}.{claims}.{sig}"
            self._jwt_cache[cache_key] = (token, exp)
        return f"vapid t={token}, k={pub_b64}"

    def _encrypt(self, payload, ua_public, auth_secret):
        c = _crypto()
        if len(payload) + 1 + 16 > RECORD_SIZE:
            raise PushError("push payload too large")
        eph = c.ec.generate_private_key(c.ec.SECP256R1())
        as_public = eph.public_key().public_bytes(c.serialization.Encoding.X962, c.serialization.PublicFormat.UncompressedPoint)
        try:
            ua_key = c.ec.EllipticCurvePublicKey.from_encoded_point(c.ec.SECP256R1(), ua_public)
        except Exception as e:                              # noqa: BLE001
            raise PushError("bad subscription key") from e
        shared = eph.exchange(c.ec.ECDH(), ua_key)
        # RFC 8291: combine the ECDH secret and auth secret into the input keying material.
        prk_key = hmac.new(auth_secret, shared, hashlib.sha256).digest()
        key_info = b"WebPush: info\x00" + ua_public + as_public
        ikm = c.HKDFExpand(algorithm=c.hashes.SHA256(), length=32, info=key_info).derive(prk_key)
        salt = os.urandom(16)
        prk = hmac.new(salt, ikm, hashlib.sha256).digest()
        cek = c.HKDFExpand(algorithm=c.hashes.SHA256(), length=16, info=b"Content-Encoding: aes128gcm\x00").derive(prk)
        nonce = c.HKDFExpand(algorithm=c.hashes.SHA256(), length=12, info=b"Content-Encoding: nonce\x00").derive(prk)
        ciphertext = c.AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
        header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_public)]) + as_public
        return header + ciphertext

    # ---- delivery ----
    @staticmethod
    def _http_send(endpoint, body, headers):
        req = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                r.read(200)
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def _deliver(self, sub, payload_bytes, keys, now, ttl=TTL_S, urgency="high"):
        key, pub, subject = keys
        c = _crypto()
        ua_public = _b64u_decode(sub["keys"]["p256dh"])
        auth_secret = _b64u_decode(sub["keys"]["auth"])
        try:
            c.ec.EllipticCurvePublicKey.from_encoded_point(c.ec.SECP256R1(), ua_public)
        except Exception:                                   # noqa: BLE001
            return False, True, "bad subscription key"
        try:
            body = self._encrypt(payload_bytes, ua_public, auth_secret)
        except Exception as e:                              # noqa: BLE001
            return False, False, _clip(e, 120)
        attempts = self._retries + 1
        last_err = None
        for attempt in range(attempts):
            retryable = False
            try:
                headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                           "Content-Length": str(len(body)), "TTL": str(int(ttl)), "Urgency": str(urgency),
                           "Authorization": self._vapid_authorization(sub["endpoint"], key, pub, subject, now),
                           "User-Agent": "godview-webpush"}
                status = self._transport(sub["endpoint"], body, headers)
                if isinstance(status, tuple):
                    status = status[0]
                status = int(status)
            except Exception as e:                          # noqa: BLE001
                last_err, retryable = _clip(e, 120), True
            else:
                if status in (404, 410):
                    return False, True, f"push service said {status}"
                if 200 <= status < 300:
                    return True, False, None
                last_err, retryable = f"push service said {status}", status == 429 or 500 <= status < 600
            if retryable and attempt < attempts - 1:
                delay = self._backoff[min(attempt, len(self._backoff) - 1)] if self._backoff else 0
                if delay:
                    self._sleep(delay)
                continue
            return False, False, last_err
        return False, False, last_err

    def _deliver_app(self, phone, payload, ttl, urgency):
        for attempt in range(self._retries + 1):
            ok, dead, again, err = self.apps.send(phone, payload, ttl, urgency)
            if ok or dead or not again or attempt == self._retries:
                break
            if self._backoff:
                self._sleep(self._backoff[min(attempt, len(self._backoff) - 1)])
        return ok, dead, err

    def _send_payload(self, payload, now=None, ttl=None, urgency=None, everyone=False):
        now = self.clock() if now is None else now
        ttl = TTL_S if ttl is None else ttl
        urgency = "high" if urgency is None else urgency
        with self._lock:
            skip = payload.get("_skip") or ()
            subs = [s for s in self._recipients(None if everyone else payload.get("event")) if not (isinstance(s, tuple) and s[0] in skip)]
            payload = {k: v for k, v in payload.items() if k != "_skip"}
            keys = self._ensure_vapid_locked(_crypto()) if any(isinstance(s, dict) for s in subs) else None
        if not subs:
            return {"sent": 0, "failed": 0, "dead": 0, "total": 0, "error": None}
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        def deliver(sub):
            if isinstance(sub, tuple):
                return self._deliver_app(sub, payload, ttl, urgency)
            return self._deliver(sub, body, keys, now, ttl=ttl, urgency=urgency)
        if len(subs) == 1:
            results = [(subs[0], deliver(subs[0]))]
        else:                                               # a dead phone must not make the others wait through retries
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(subs))) as pool:
                results = list(zip(subs, pool.map(deliver, subs)))
        sent = failed = dead = 0
        dead_eps, errors, dead_errors = set(), [], []
        for sub, (ok, is_dead, err) in results:
            if ok:
                sent += 1
            elif is_dead:
                dead += 1
                if isinstance(sub, tuple):
                    self.apps.gone(sub)
                else:
                    dead_eps.add(sub["endpoint"])
                if err:
                    dead_errors.append(err)
            else:
                failed += 1
                if err:
                    errors.append(err)
        with self._lock:
            if dead_eps:
                self._subs = [s for s in self._subs if s["endpoint"] not in dead_eps]
            err0 = errors[0] if errors else (dead_errors[0] if sent == 0 and dead_errors else None)
            event = payload.get("event") if isinstance(payload, dict) else None
            self.last = {"t": now, "ok": sent > 0 and failed == 0, "error": err0,
                         "sent": sent, "failed": failed, "dead": dead}
            if event:
                self.last["event"] = event
            if dead_eps:
                self._save_locked()                         # only config changes (and dead phones) touch disk
        return {"sent": sent, "failed": failed, "dead": dead, "total": len(subs),
                "error": err0, "last": dict(self.last)}

    def _safe_send(self, payload, now=None, ttl=None, urgency=None, everyone=False):
        try:
            return self._send_payload(payload, now=now, ttl=ttl, urgency=urgency, everyone=everyone)
        except Exception as e:                              # noqa: BLE001
            with self._lock:
                self.last = {"t": self.clock(), "ok": False, "error": _clip(e, 120), "sent": 0, "failed": 1,
                             **({"event": payload["event"]} if isinstance(payload, dict) and payload.get("event") else {})}
            return {"sent": 0, "failed": 1, "dead": 0, "total": 1, "error": _clip(e, 120), "last": dict(self.last)}

    # ---- queue: one background worker so bursts of events don't spawn unbounded threads ----
    def _worker_loop(self):
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                payload = item["payload"]
                tag = payload.get("tag") if isinstance(payload, dict) else None
                token = item.get("token")
                try:
                    res = self._safe_send(payload, now=item.get("now"), ttl=item.get("ttl"), urgency=item.get("urgency"), everyone=item.get("everyone", False))
                except Exception as e:                      # noqa: BLE001 - the worker must never die
                    with self._lock:
                        self.last = {"t": self.clock(), "ok": False, "error": _clip(e, 120), "sent": 0, "failed": 1}
                    res = {"sent": 0}
                if token is not None and not (isinstance(res, dict) and res.get("sent", 0) > 0):
                    with self._lock:
                        self._release_locked(token)
                if tag is not None:
                    with self._lock:
                        self._queued_tags.discard(tag)
            except Exception:                               # noqa: BLE001 - the worker must never die
                if item is not None and isinstance(item, dict) and isinstance(item.get("payload"), dict):
                    with self._lock:
                        self._queued_tags.discard(item["payload"].get("tag"))
            finally:
                self._queue.task_done()

    def _enqueue_locked(self, payload, ttl, urgency, now, token=None, everyone=False):
        tag = payload.get("tag") if isinstance(payload, dict) else None
        if tag and tag in self._queued_tags:
            return False
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._worker_loop, name="godview-push", daemon=True)
            self._worker.start()
        item = {"payload": payload, "now": now, "ttl": ttl, "urgency": urgency, "token": token, "everyone": everyone}
        if tag:
            self._queued_tags.add(tag)
        try:
            self._queue.put_nowait(item)
        except queue.Full:                                  # keep the freshest alerts, drop the oldest queued one
            try:
                old = self._queue.get_nowait()
                if isinstance(old, dict) and isinstance(old.get("payload"), dict):
                    self._queued_tags.discard(old["payload"].get("tag"))
                    if old.get("token") is not None:
                        self._release_locked(old["token"])
                self._queue.task_done()
            except Exception:                               # noqa: BLE001
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                if tag:
                    self._queued_tags.discard(tag)
                return False
        return True

    def _dispatch(self, payload, event, now=None, token=None, everyone=False):
        ttl, urgency = EVENT_DELIVERY.get(event, (TTL_S, "high"))
        with self._lock:
            if not self._recipients(None if everyone else event):
                if token is not None:
                    self._release_locked(token)
                return False
            if self.background:
                queued = self._enqueue_locked(payload, ttl, urgency, now, token=token, everyone=everyone)
                if not queued and token is not None:
                    self._release_locked(token)
                return queued
        res = self._safe_send(payload, now=now, ttl=ttl, urgency=urgency, everyone=everyone)
        if not (isinstance(res, dict) and res.get("sent", 0) > 0):
            if token is not None:
                with self._lock:
                    self._release_locked(token)
            return False
        return True

    def _reserve_locked(self, key, now, force=False):
        """Reserve dedupe + hourly-cap slots. Returns a token for _release_locked, or None if not allowed."""
        if force:
            return {"key": key, "now": now, "force": True}
        finished = key.startswith("finished:")
        if now - self._seen.get(key, -1e9) < (FINISHED_DEDUPE_S if finished else alert_rules.DEDUPE_S):
            return None
        sent = self._sent_finished if finished else self._sent
        sent[:] = [t for t in sent if now - t < 3600]
        if len(sent) >= (FINISHED_PER_HOUR if finished else alert_rules.MAX_PER_HOUR):
            return None
        self._seen[key] = now
        self._seen = {k: v for k, v in self._seen.items() if now - v < 3600}
        sent.append(now)
        return {"key": key, "now": now, "force": False}

    def _release_locked(self, token):
        """Give back the dedupe + cap slots when a send never went through, so a retry can happen."""
        if not token or token.get("force"):
            return
        key, now = token.get("key"), token.get("now")
        if self._seen.get(key) == now:
            self._seen.pop(key, None)
        sent = self._sent_finished if key.startswith("finished:") else self._sent
        for i in range(len(sent) - 1, -1, -1):
            if sent[i] == now:
                sent.pop(i)
                break

    def _allow_locked(self, key, now, force=False):
        return self._reserve_locked(key, now, force=force) is not None

    def notify_blocked(self, key, name="", workspace="", machine="", now=None, skip=None, unread=False):
        """Push once for a newly blocked agent. Returns True when a send started or succeeded.
        `skip`: this alert was held back for a device in use, and goes to all but these devices now."""
        token = None
        try:
            now = self.clock() if now is None else now
            with self._lock:
                if now < self._quiet_until or not self._recipients("blocked"):
                    return False
                token = self._reserve_locked(f"{'unread' if unread else 'blocked'}:{key}", now, force=skip is not None)
                if token is None:
                    return False
            payload = blocked_payload(key, name=name, workspace=workspace, machine=machine, now=now, unread=unread)
            if skip:
                payload["_skip"] = sorted(skip)
            return self._dispatch(payload, "blocked", now=now, token=token)
        except Exception:                                   # noqa: BLE001 - push must never hurt the hub
            if token is not None:
                with self._lock:
                    self._release_locked(token)
            return False

    def notify_event(self, event, key, name="", workspace="", detail="", machine="", force=False, generic="",
                     pane="", url="", now=None, skip=None):
        """Queue one generic alert for a chosen event (loop, review, computer, service, idea)."""
        token = None
        try:
            if event not in EVENTS:
                return False
            now = self.clock() if now is None else now
            if event == "blocked":
                return self.notify_blocked(key, name=name, workspace=workspace, machine=machine, now=now)
            with self._lock:
                if now < self._quiet_until:
                    return False
                if not self._recipients(None if force else event):
                    return False
                token = self._reserve_locked(f"{event}:{key}", now, force=force or skip is not None)
                if token is None:
                    return False
            payload = event_payload(event, key, name=name, workspace=workspace, detail=detail, machine=machine,
                                    generic=generic, pane=pane, url=url, now=now)
            if skip:
                payload["_skip"] = sorted(skip)
            return self._dispatch(payload, event, now=now, token=token, everyone=force)
        except Exception:                                   # noqa: BLE001 - push must never hurt the hub
            if token is not None:
                with self._lock:
                    self._release_locked(token)
            return False

    def test(self):
        with self._lock:
            if not self._recipients():
                raise PushError("no phones are subscribed yet")
            if self._subs:
                self._ensure_vapid_locked(_crypto())
        return self._safe_send(test_payload(), everyone=True)

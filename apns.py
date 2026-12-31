"""Notifications to the iPhone app, straight from this hub to Apple (APNs), with your own Apple developer key.

Off until apns.json is beside the hub's other settings (owner-only, gitignored):
    {"team_id": "ABCDE12345", "key_id": "ABC123DEFG", "bundle_id": "com.yourname.godview", "key_file": "apns.p8"}
Apple only speaks HTTP/2, which Python's standard library doesn't, so the request goes through `curl`. Secrets go to curl
on its standard input, never on its command line. The text is the same generic one the web push sends: no prompt text.

A hub without such a key can have the app from TestFlight notified through godviewer.com instead (`Relay`). That is off until a person
turns it on. It gets the phone's push address, the kind of alert and a made-up reference, and no names; the phone asks this hub for the rest.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
TOKEN_RE = re.compile(r"^[0-9a-f]{64,400}$")
JWT_TTL_S = 45 * 60                       # Apple wants a new one at least hourly, and not more than every 20 minutes
LIVE_STALE_S = 20 * 60                    # sent again before this, even when nothing changed
LIVE_LINGER_S = 10 * 60                   # how long the last state stays on the Lock Screen
DEAD = {"BadDeviceToken", "Unregistered", "ExpiredToken"}
RETRY = {429, 500, 502, 503, 504}
RELAY_URL = "https://godviewer.com/api/push"
RELAY_KEEP, RELAY_KEEP_S = 300, 24 * 3600     # what a phone can still ask about
RELAY_OFF_S = 3600                            # after the relay said that it is switched off
REF_RE = re.compile(r"^r-[0-9a-f]{24}$")


class ApnsError(ValueError):
    pass


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def clean_target(token, env):
    """A phone's push address, checked: {"token", "env"}."""
    t = token.strip().lower() if isinstance(token, str) else ""
    if not TOKEN_RE.match(t):
        raise ApnsError("bad push token")
    if env not in HOSTS:
        raise ApnsError("env must be production or sandbox")
    return {"token": t, "env": env}


def body_of(payload):
    """Apple's form of one of webpush.py's payloads."""
    aps = {"alert": {"title": payload.get("title") or "God View", "body": payload.get("body") or ""}, "sound": "default",
           "thread-id": payload.get("event") or "godview",
           "mutable-content": 1}          # lets the app ask this hub for the request or the answer, and play the sound chosen on that device
    if payload.get("event") == "blocked":                     # someone waits on you: also through a Focus, if the person lets this app do that
        aps["interruption-level"] = "time-sensitive"
    return {"aps": aps, **{k: payload[k] for k in ("event", "pane", "session") if payload.get(k)}}


def live_body(state, now, end=False):
    """The Lock Screen's live status, in Apple's form. Marked as old by the phone itself if this hub goes quiet."""
    aps = {"timestamp": int(now), "event": "end" if end else "update", "content-state": state, "stale-date": int(now) + LIVE_STALE_S}
    if end:
        aps["dismissal-date"] = int(now) + LIVE_LINGER_S
    return {"aps": aps}


def _quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def curl_post(url, headers, body):
    """(status, answer) of one HTTP/2 POST."""
    lines = [f"url = {_quote(url)}", *(f"header = {_quote(k + ': ' + v)}" for k, v in headers.items()), f"data-binary = {_quote(body)}"]
    if any("\n" in x or "\r" in x for x in lines):
        raise ApnsError("bad push request")
    try:
        r = subprocess.run(["curl", "-q", "-sS", "--http2", "--proto", "=https", "--max-time", "10", "-w", "\n%{http_code}", "-K", "-"],
                           input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=15)
    except FileNotFoundError as e:
        raise ApnsError("phone notifications need curl") from e
    except subprocess.TimeoutExpired as e:
        raise ApnsError("Apple did not answer in time") from e
    if r.returncode:
        raise ApnsError("could not reach Apple: " + (r.stderr.strip().splitlines() or ["curl failed"])[-1][:100])
    answer, _, code = r.stdout.rpartition("\n")
    return int(code), answer


class Relay:
    """Alerts through godviewer.com, for a hub without its own Apple key. relay.json says whether a person turned it on."""

    def __init__(self, path, transport=curl_post, clock=time.time):
        self.path, self._transport, self.clock = Path(path), transport, clock
        self._secret, self._lock, self._kept, self._off = os.urandom(16), threading.Lock(), OrderedDict(), 0.0

    def on(self):
        try:
            d = json.loads(self.path.read_text())
            return isinstance(d, dict) and d.get("on") is True
        except (OSError, ValueError):
            return False

    def set(self, on):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))      # mkstemp makes it owner-only
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"on": bool(on)}, f)
            os.replace(tmp, self.path)
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._off = 0.0

    def problem(self):
        return "godviewer.com sends no alerts right now; try again later" if self.clock() < self._off else None

    def _ref(self, payload):
        """What stands for this alert outside: the same one for the same alert of the same agent, until the hub restarts."""
        about = f"{payload.get('event') or ''}\n{payload.get('tag') or ''}"
        ref = "r-" + hmac.new(self._secret, about.encode(), hashlib.sha256).hexdigest()[:24]
        with self._lock:
            self._kept.pop(ref, None)
            self._kept[ref] = (self.clock(), {k: payload[k] for k in ("title", "body", "event", "pane", "session") if payload.get(k)})
            while len(self._kept) > RELAY_KEEP:
                self._kept.popitem(last=False)
        return ref

    def look(self, ref):
        """The alert a signed-in phone asks about, or None."""
        with self._lock:
            t, alert = self._kept.get(ref if isinstance(ref, str) else "", (0, None))
        return dict(alert) if alert and self.clock() - t < RELAY_KEEP_S else None

    def send(self, target, payload):
        """Answers like Apns.send()."""
        body = {"token": target["token"], "env": target["env"], "event": payload.get("event") or "other", "pane": self._ref(payload)}
        try:
            code, answer = self._transport(RELAY_URL, {"content-type": "application/json"}, json.dumps(body))
        except (ApnsError, OSError, ValueError) as e:
            return False, False, True, str(e).replace("Apple", "godviewer.com")[:120]
        try:
            d = json.loads(answer)
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}
        if code == 200 and d.get("sent") is True:
            self._off = 0.0
            return True, False, False, None
        if d.get("off") is True:
            self._off = self.clock() + RELAY_OFF_S
            return False, False, False, self.problem()
        if code == 429:
            return False, False, False, "too many alerts at once for godviewer.com"
        why = str(d.get("reason") or d.get("error") or "")[:60]
        return False, code == 410 and d.get("gone") is True, d.get("retry") is True, f"godviewer.com said {code} {why}".strip()


class Apns:
    def __init__(self, path, transport=curl_post, clock=time.time, relay=None):
        self.path, self._transport, self.clock = Path(path), transport, clock
        self.relay = relay
        self._jwt, self._lock = None, threading.Lock()        # (settings it was made from, token, made at)

    def _settings(self):
        """Read each time, so adding the key needs no restart."""
        try:
            d = json.loads(self.path.read_text())
        except FileNotFoundError:
            raise ApnsError("this hub is not set up for app notifications yet (apns.json)") from None
        except (OSError, ValueError) as e:
            raise ApnsError("apns.json can't be read") from e
        d = d if isinstance(d, dict) else {}
        for k, pat in (("team_id", r"[A-Z0-9]{10}"), ("key_id", r"[A-Z0-9]{10}"), ("bundle_id", r"[A-Za-z0-9.-]{3,155}")):
            if not isinstance(d.get(k), str) or not re.fullmatch(pat, d[k]):
                raise ApnsError(f"apns.json has a missing or bad {k}")
        try:
            pem = (self.path.parent / str(d.get("key_file") or "apns.p8")).read_bytes()
        except OSError as e:
            raise ApnsError("the Apple key file named in apns.json can't be read") from e
        return d["team_id"], d["key_id"], d["bundle_id"], pem

    def relay_state(self):
        """Do alerts go through godviewer.com? None: that isn't a question here, because this hub has a key of its own."""
        return None if self.relay is None or self.path.exists() else self.relay.on()

    def problem(self):
        """Why the app can't get notifications from this hub, or None."""
        return self.relay.problem() if self.relay_state() else self.key_problem()

    def key_problem(self):
        """The same for what needs the hub's own key: the live status names agents, so it never goes through the relay."""
        try:
            self._token(self._settings())
            return None
        except ApnsError as e:
            return str(e)

    def _token(self, settings):
        now = self.clock()
        with self._lock:
            if self._jwt and self._jwt[0] == settings and 0 <= now - self._jwt[2] < JWT_TTL_S:
                return self._jwt[1]
            try:
                from cryptography.hazmat.primitives import hashes, serialization
                from cryptography.hazmat.primitives.asymmetric import ec
                from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
            except ImportError as e:
                raise ApnsError("app notifications need Python's cryptography package") from e
            team, key_id, _, pem = settings
            try:
                key = serialization.load_pem_private_key(pem, None)
                head, claims = ({"alg": "ES256", "kid": key_id}, {"iss": team, "iat": int(now)})
                signing = ".".join(_b64u(json.dumps(x, separators=(",", ":")).encode()) for x in (head, claims))
                r, s = decode_dss_signature(key.sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
                tok = signing + "." + _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
            except (ValueError, TypeError, AttributeError, OverflowError) as e:
                raise ApnsError("the Apple key file is not a valid .p8 key") from e
            self._jwt = (settings, tok, now)
            return tok

    def send(self, target, payload, ttl, urgency):
        """(sent, phone is gone, worth retrying, error)"""
        if self.relay_state():
            return self.relay.send(target, payload)
        return self._post(target, body_of(payload), ttl, urgency, "alert",
                          {"apns-collapse-id": hashlib.sha256(str(payload.get("tag") or "").encode()).hexdigest()[:32]})

    def send_live(self, target, state, urgency, end=False):
        """Bring the live status on one phone's Lock Screen up to date, or end it. Answers like send()."""
        return self._post(target, live_body(state, self.clock(), end), 600, urgency, "liveactivity")

    def _post(self, target, body, ttl, urgency, kind, more=None):
        try:
            settings = self._settings()
            headers = {"authorization": "bearer " + self._token(settings), "apns-topic": settings[2] + (".push-type.liveactivity" if kind == "liveactivity" else ""),
                       "apns-push-type": kind, "apns-priority": "10" if urgency == "high" else "5", "apns-expiration": str(int(self.clock() + ttl)), **(more or {})}
        except ApnsError as e:
            return False, False, False, str(e)
        try:
            code, answer = self._transport(f"{HOSTS[target['env']]}/3/device/{target['token']}", headers, json.dumps(body))
        except (ApnsError, OSError, ValueError) as e:
            return False, False, True, str(e)[:120]
        if code == 200:
            return True, False, False, None
        try:
            reason = str(json.loads(answer).get("reason") or "")[:60]
        except (ValueError, AttributeError):
            reason = ""
        if reason == "ExpiredProviderToken":
            with self._lock:
                self._jwt = None
        return False, code == 410 or reason in DEAD, code in RETRY or reason == "ExpiredProviderToken", f"Apple said {code} {reason}".strip()

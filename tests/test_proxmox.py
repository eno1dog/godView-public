import contextlib
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import proxmox  # noqa: E402

CFG = {"host": "192.168.1.75", "node": "pve", "vmid": 105, "token_id": "godview@pve!restart", "token_env": "T", "fingerprint": "aa:bb"}


class Fake:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, req, timeout):
        self.calls.append((req.get_method(), req.full_url, req.headers.get("Authorization")))
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail, "x", {}, None)
        return contextlib.closing(io.BytesIO(json.dumps({"data": {"status": "running", "uptime": 5}}).encode()))


def make(tmp_path, cfg=CFG, env=None, fake=None, now=None):
    p = tmp_path / "proxmox.json"
    if cfg is not None:
        p.write_text(json.dumps(cfg))
    t = [1000.0]
    px = proxmox.Proxmox(p, env={"T": "secret"} if env is None else env, opener=fake or Fake(), clock=(lambda: t[0]))
    return px, t


def test_unconfigured_and_public_view_never_leaks_the_token(tmp_path):
    px, _ = make(tmp_path, cfg=None)
    assert px.public()["configured"] is False
    with pytest.raises(proxmox.ProxmoxError):
        px.status()
    px, _ = make(tmp_path)
    pub = px.public()
    assert pub["configured"] and pub["ready"] and "secret" not in json.dumps(pub)


def test_not_ready_without_token_or_pin(tmp_path):
    px, _ = make(tmp_path, env={})
    assert px.public()["ready"] is False and "GODVIEW_PVE_TOKEN" not in px.public()["why"]
    with pytest.raises(proxmox.ProxmoxError) as e:
        px.restart("105")
    assert e.value.status == 409
    px, _ = make(tmp_path, cfg={k: v for k, v in CFG.items() if k != "fingerprint"})
    assert px.public()["ready"] is False


def test_restart_needs_the_vm_id_and_a_known_mode(tmp_path):
    f = Fake()
    px, _ = make(tmp_path, fake=f)
    for bad in ("", "1", "105x"):
        with pytest.raises(proxmox.ProxmoxError) as e:
            px.restart(bad)
        assert e.value.status == 400
    with pytest.raises(proxmox.ProxmoxError):
        px.restart("105", "poweroff")
    assert f.calls == []


def test_restart_posts_to_the_right_endpoint_with_the_token(tmp_path):
    f = Fake()
    px, _ = make(tmp_path, fake=f)
    assert px.restart("105") == {"ok": True, "mode": "reboot", "vmid": 105}
    m, url, auth = f.calls[0]
    assert m == "POST" and url == "https://192.168.1.75:8006/api2/json/nodes/pve/qemu/105/status/reboot"
    assert auth == "PVEAPIToken=godview@pve!restart=secret"
    t = px.status()
    assert t["state"] == "running"


def test_cooldown_and_failed_calls(tmp_path):
    f = Fake()
    px, t = make(tmp_path, fake=f)
    px.restart("105", "reset")
    with pytest.raises(proxmox.ProxmoxError) as e:
        px.restart("105")
    assert e.value.status == 429 and len(f.calls) == 1
    t[0] += proxmox.COOLDOWN_S + 1
    px.restart("105")
    px2, _ = make(tmp_path, fake=Fake(fail=403))
    with pytest.raises(proxmox.ProxmoxError) as e:
        px2.restart("105")
    assert e.value.status == 502 and "permission" in e.value.message
    f2 = px2._opener
    px2._opener = Fake()
    px2.restart("105")                       # the failure did not use up the cooldown
    assert f2.calls and px2._opener.calls


def test_recovery_climbs_one_step_at_a_time_and_gives_up(tmp_path):
    cfg = dict(CFG, watch={"enabled": True, "offline_min": 20, "step_min": 15})
    f = Fake()
    px, t = make(tmp_path, cfg=cfg, fake=f)
    assert px.recover(60, "down") is None                               # silent only a minute
    assert px.recover(30 * 60, "up") is None                            # silent but it answers: not gone
    assert px.recover(30 * 60, "down") == "reboot"                      # gone: graceful first
    assert px.recover(31 * 60, "down") is None                          # a step has not passed yet
    t[0] += 16 * 60
    assert px.recover(46 * 60, "down") == "reset"                       # still gone: hard
    t[0] += 16 * 60
    assert px.recover(62 * 60, "down") == "reset"
    t[0] += 16 * 60
    assert px.recover(78 * 60, "down") == "gave up"                     # three in a day, then a person
    t[0] += 16 * 60
    assert px.recover(94 * 60, "down") is None
    assert [c[1].rsplit("/", 1)[1] for c in f.calls if c[0] == "POST"] == ["reboot", "reset", "reset"]


def test_recovery_is_off_unless_enabled_and_starts_a_stopped_box(tmp_path):
    px, _ = make(tmp_path)
    assert px.recover(99999, "down") is None
    class Stopped(Fake):
        def __call__(self, req, timeout):
            r = super().__call__(req, timeout)
            return contextlib.closing(io.BytesIO(json.dumps({"data": {"status": "stopped"}}).encode())) if req.get_method() == "GET" else r
    f = Stopped()
    px, _ = make(tmp_path, cfg=dict(CFG, watch={"enabled": True}), fake=f)
    assert px.recover(99999, "down") == "start"
    assert f.calls[-1][1].endswith("/status/start")

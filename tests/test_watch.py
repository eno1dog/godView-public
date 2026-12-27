"""Watching other computers: silence and reachability alerts, and the status notes services leave for the God View."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import alerts  # noqa: E402
import beacon  # noqa: E402
import server  # noqa: E402
import servicestatus  # noqa: E402


def test_service_notes_are_read_bounded_and_a_dead_helper_shows_as_stale(tmp_path):
    now = time.time()
    (tmp_path / "service-vpn.json").write_text(json.dumps({"name": " Horizon   VPN ", "state": "ok", "text": "up 3h", "t": now - 20, "url": "http://100.1.2.3:8765/tok/"}))
    (tmp_path / "service-old.json").write_text(json.dumps({"name": "Old", "state": "ok", "text": "was fine", "t": now - 3000}))
    (tmp_path / "service-bad.json").write_text(json.dumps({"name": "Broken", "state": "bad", "text": "needs sign-in", "t": now - 3000, "url": "javascript:alert(1)"}))
    (tmp_path / "service-junk.json").write_text("nonsense")
    (tmp_path / "service-big.json").write_text(json.dumps({"name": "x", "text": "y" * 6000}))
    (tmp_path / "other.json").write_text(json.dumps({"name": "ignored"}))
    rows = {r["name"]: r for r in servicestatus.collect(tmp_path, now)}
    assert set(rows) == {"Horizon VPN", "Old", "Broken"}
    assert rows["Horizon VPN"]["state"] == "ok" and rows["Horizon VPN"]["url"] == "http://100.1.2.3:8765/tok/"
    assert rows["Old"]["state"] == "warn" and "no update for 50 min" in rows["Old"]["text"]               # a helper that stopped writing is noticed
    assert rows["Broken"]["state"] == "bad" and rows["Broken"]["url"] == ""                               # bad stays bad; only http(s) links are kept
    assert servicestatus.collect(tmp_path / "missing") == []
    back = servicestatus.clean_report(list(rows.values()) + ["junk", {"name": ""}, None])
    assert [r["name"] for r in back] == [r["name"] for r in rows.values()] and servicestatus.clean_report("x") == []


def test_reporter_payload_carries_services_and_the_tailscale_address_and_the_hub_cleans_them():
    p = beacon.clean_machine({"machine": "vm", "panes": [], "workspaces": [], "addr": "100.64.0.40",
                              "services": [{"name": "work VPN", "state": "bad", "text": "needs sign-in", "age": 10, "url": "http://100.64.0.40:8765/t/"}, {"name": ""}]})
    assert p["addr"] == "100.64.0.40" and [s["name"] for s in p["services"]] == ["work VPN"] and p["services"][0]["state"] == "bad"
    assert beacon.clean_machine({"machine": "vm", "panes": [], "workspaces": [], "addr": "evil; rm -rf /"})["addr"] == ""


@pytest.fixture(autouse=True)
def quiet_computer(monkeypatch):
    """What this very computer has to say about its own power, sleep and logins is not what is tested here."""
    monkeypatch.setattr(server.homecheck.WATCH, "notes", lambda: [])


class FakeAlerts:
    def __init__(self, minutes=5):
        self.sent, self.minutes = [], minutes

    def silent_minutes(self):
        return self.minutes

    def notify(self, event, key, name="", workspace="", detail="", force=False, generic=""):
        self.sent.append((event, key, detail, generic))
        return True


@pytest.fixture
def watch(monkeypatch, tmp_path):
    fa, log = FakeAlerts(), []
    monkeypatch.setattr(server, "ALERTS", fa)
    monkeypatch.setattr(server, "audit_system", lambda op, args, actor="loop": log.append((op, actor, dict(args))))
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setitem(server.WATCH, "silent", {})
    monkeypatch.setitem(server.WATCH, "svc", {})
    monkeypatch.setitem(server.WATCH, "known", {})
    monkeypatch.setitem(server.WATCH, "boot", 0)
    monkeypatch.setattr(server, "KNOWN_FILE", tmp_path / "known0.json")
    return fa, log


def test_a_silent_computer_alerts_once_says_whether_its_tailscale_address_answers_and_alerts_again_when_back(watch):
    fa, log = watch
    server.MACHINES["vm"] = {"t": 1000.0, "data": {"addr": "100.1.2.3", "services": []}}
    server.watch_tick(now=1100.0, probe=lambda a: "down")                                   # silent for under the limit: nothing
    assert fa.sent == []
    server.watch_tick(now=1000.0 + 6 * 60, probe=lambda a: "down")
    assert len(fa.sent) == 1 and fa.sent[0][0] == "computer" and "6 min" in fa.sent[0][2] and "does not answer" in fa.sent[0][2] and "vm" not in fa.sent[0][3]
    assert log[-1][0] == "computer_silent" and log[-1][1] == "hub" and log[-1][2]["reachable"] == "down"
    server.watch_tick(now=1000.0 + 20 * 60, probe=lambda a: "down")                         # still silent: no second alert
    assert len(fa.sent) == 1
    server.MACHINES["vm"]["t"] = 1000.0 + 21 * 60
    server.watch_tick(now=1000.0 + 21 * 60 + 5, probe=lambda a: "up")
    assert fa.sent[-1][0] == "computer" and "reporting again" in fa.sent[-1][2] and log[-1][0] == "computer_back"
    # a silent reporter on a computer whose address still answers is described differently, and no address is handled too
    server.MACHINES["vm"]["t"] = 5000.0
    server.watch_tick(now=5000.0 + 400, probe=lambda a: "up")
    assert "only its reporter has stopped" in fa.sent[-1][2]
    server.MACHINES["mac"] = {"t": 1.0, "data": {"services": []}}
    server.watch_tick(now=5000.0 + 400, probe=lambda a: server.probe_addr(a))
    assert "not known" in fa.sent[-1][2]
    assert fa.minutes == 5


def test_the_silence_limit_is_configurable_and_the_probe_tells_refused_from_unreachable(watch, tmp_path):
    a = alerts.Alerts(tmp_path / "a.json", background=False)
    assert a.silent_minutes() == 5 and a.public()["silent_minutes"] == 5
    a.set(silent_minutes=12)
    assert a.silent_minutes() == 12
    a.set(silent_minutes=99999)
    assert a.silent_minutes() == 1440
    a.set(silent_minutes=0)
    assert a.silent_minutes() == 1
    a.set(clear=True)
    assert a.silent_minutes() == 5
    assert server.probe_addr("") == "unknown" and server.probe_addr("127.0.0.1", port=1) == "up"        # connection refused: the computer is alive
    assert server.probe_addr("203.0.113.1", timeout=0.3) == "down"                                      # nothing answers


def test_a_service_turning_bad_alerts_once_and_recovery_is_announced(watch):
    fa, log = watch
    note = lambda st, text: {"name": "work VPN", "state": st, "text": text, "age": 5, "url": ""}   # noqa: E731
    server.MACHINES["vm"] = {"t": time.time(), "data": {"services": [note("ok", "up 3h")]}}
    server.watch_tick(probe=lambda a: "up")
    assert fa.sent == []                                                                            # healthy on first sight: silent
    server.MACHINES["vm"]["data"]["services"] = [note("bad", "needs a sign-in")]
    server.watch_tick(probe=lambda a: "up")
    server.watch_tick(probe=lambda a: "up")
    assert [s[0] for s in fa.sent] == ["service"] and "needs a sign-in" in fa.sent[0][2] and "vm" not in fa.sent[0][3] and log[-1][0] == "service_bad"
    server.MACHINES["vm"]["data"]["services"] = [note("warn", "signs out in about 90 min")]
    server.watch_tick(probe=lambda a: "up")
    assert len(fa.sent) == 2 and log[-1][0] == "service_warn"
    server.MACHINES["vm"]["data"]["services"] = [note("ok", "up 1h")]
    server.watch_tick(probe=lambda a: "up")
    assert fa.sent[-1][0] == "service" and "fine again" in fa.sent[-1][2] and log[-1][0] == "service_ok"


def test_alert_kinds_and_wording(tmp_path):
    sent = []
    a = alerts.Alerts(tmp_path / "a.json", post=lambda url, title, text: sent.append(text), background=False)
    a.set(url="https://ntfy.sh/mytopic")
    assert {"computer", "service"} <= set(a.public()["events"])
    a.notify("computer", "k1", detail="vm has not reported for 6 min", generic="A computer has stopped reporting.")
    a.set(include_names=True)
    a.notify("computer", "k2", detail="vm has not reported for 6 min", generic="A computer has stopped reporting.")
    assert sent == ["A computer has stopped reporting.", "vm has not reported for 6 min"]                  # names only if you turned them on


def test_a_computer_seen_before_a_hub_restart_that_never_reports_again_is_still_flagged(watch, tmp_path, monkeypatch):
    fa, log = watch
    monkeypatch.setattr(server, "KNOWN_FILE", tmp_path / "known.json")
    server.MACHINES["vm"] = {"t": 1000.0, "data": {"addr": "100.1.2.3", "services": []}}
    server.watch_tick(now=1010.0, probe=lambda a: "up")                                   # healthy: remembered on disk
    assert json.loads((tmp_path / "known.json").read_text())["vm"]["addr"] == "100.1.2.3"
    server.MACHINES.clear()                                                               # the hub restarts: nobody has reported yet
    monkeypatch.setitem(server.WATCH, "known", None)
    server.watch_tick(now=1100.0, probe=lambda a: "down")
    assert fa.sent == []                                                                  # not silent for long enough yet
    server.watch_tick(now=1000.0 + 7 * 60, probe=lambda a: "down")
    assert len(fa.sent) == 1 and "vm has not reported" in fa.sent[0][2] and "does not answer" in fa.sent[0][2]


def test_infra_hosts_are_probed_and_changes_are_logged(watch, monkeypatch, tmp_path):
    fa, log = watch
    f = tmp_path / "infra.json"
    f.write_text('{"llm_box": "192.168.1.75:22"}')
    monkeypatch.setattr(server, "INFRA_FILE", f)
    monkeypatch.setitem(server.WATCH, "infra", {})
    seen = []
    state = {"v": "down"}
    server.watch_tick(now=1000.0, probe=lambda a, port=22: seen.append((a, port)) or state["v"])
    assert server.WATCH["infra"]["llm_box"]["state"] == "down" and seen[0] == ("192.168.1.75", 22)
    state["v"] = "up"
    server.watch_tick(now=1060.0, probe=lambda a, port=22: state["v"])
    assert server.WATCH["infra"]["llm_box"] == {"state": "up", "since": 1060, "target": "192.168.1.75:22"}
    assert log[-1][0] == "infra_up"


def test_a_hub_restart_does_not_repeat_the_stopped_reporting_alert_for_the_same_outage(watch, monkeypatch):
    fa, log = watch
    server.MACHINES["vm"] = {"t": 1000.0, "data": {"addr": "100.1.2.3", "services": []}}
    server.watch_tick(now=1000.0 + 6 * 60, probe=lambda a: "down")
    assert len(fa.sent) == 1
    for _ in range(3):                                                                       # three hub restarts: memory is wiped, the file is not
        monkeypatch.setattr(server, "MACHINES", {})
        monkeypatch.setitem(server.WATCH, "silent", {})
        monkeypatch.setitem(server.WATCH, "known", None)
        server.watch_tick(now=1000.0 + 30 * 60, probe=lambda a: "down")
    assert len(fa.sent) == 1 and server.WATCH["silent"].get("vm")
    server.MACHINES["vm"] = {"t": 1000.0 + 31 * 60, "data": {"addr": "100.1.2.3", "services": []}}
    server.watch_tick(now=1000.0 + 31 * 60 + 5, probe=lambda a: "up")
    assert "reporting again" in fa.sent[-1][2]                                                # the real recovery is still announced
    server.MACHINES["vm"]["t"] = 1000.0 + 31 * 60
    server.watch_tick(now=1000.0 + 50 * 60, probe=lambda a: "down")
    assert "has not reported" in fa.sent[-1][2] and len(fa.sent) == 3                          # and a new outage alerts again


def test_a_computer_that_returned_while_the_hub_was_down_does_not_hide_its_next_outage(watch, monkeypatch):
    fa, log = watch
    server.MACHINES["vm"] = {"t": 1000.0, "data": {"addr": "100.1.2.3", "services": []}}
    server.watch_tick(now=1000.0 + 6 * 60, probe=lambda a: "down")
    monkeypatch.setitem(server.WATCH, "silent", {})
    monkeypatch.setitem(server.WATCH, "known", None)
    server.MACHINES["vm"] = {"t": 5000.0, "data": {"addr": "100.1.2.3", "services": []}}    # it came back during the restart
    server.watch_tick(now=5001.0, probe=lambda a: "up")
    server.MACHINES["vm"]["t"] = 5001.0
    server.watch_tick(now=5001.0 + 6 * 60, probe=lambda a: "down")
    assert len(fa.sent) == 2 and "has not reported" in fa.sent[-1][2]


def test_right_after_a_hub_start_a_computer_that_has_not_reported_yet_is_not_called_silent(watch, monkeypatch):
    fa, log = watch
    monkeypatch.setitem(server.WATCH, "boot", 1000.0)
    monkeypatch.setitem(server.WATCH, "known", {"vm": {"last": 100.0, "addr": "100.1.2.3"}})
    server.watch_tick(now=1060.0, probe=lambda a: "down")                                   # 60 s after the start: wait
    assert fa.sent == []
    server.watch_tick(now=1000.0 + 130, probe=lambda a: "down")                             # still nothing after the grace: now it is real
    assert len(fa.sent) == 1 and "has not reported" in fa.sent[0][2]

"""The hub puts read-only displays on their idle screen by itself after five quiet minutes, and wakes them on any activity."""
import pytest

IDLE = [{"agent_status": "idle"}]
BUSY = [{"agent_status": "working"}]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "DISPLAY_FILE", tmp_path / "display.json")
    monkeypatch.setattr(server, "DISPLAY", {"data": None})
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "LAST_ACTIVE", [1000.0])
    return server


def test_goes_idle_after_five_quiet_minutes_and_wakes_on_activity(hub):
    hub.auto_idle_tick(IDLE, [], 1000 + 299)
    assert hub.display_digest(1299)["idle"] is False
    hub.auto_idle_tick(IDLE, [], 1300)
    assert hub.display_digest(1300) == {"idle": True, "until": None, "set": 1300, "auto": True}
    hub.auto_idle_tick(BUSY, [], 1400)
    assert hub.display_digest(1400)["idle"] is False


def test_a_working_or_waiting_agent_or_a_status_change_keeps_the_desk_on(hub):
    for t, panes, evs in ((1290, BUSY, []), (1580, [{"agent_status": "blocked"}], []), (1870, IDLE, [{"id": "w1:p1"}])):
        hub.auto_idle_tick(panes, evs, t)
    hub.auto_idle_tick(IDLE, [], 1870 + 299)
    assert hub.display_digest(2169)["idle"] is False


def test_turning_idle_off_restarts_the_clock_and_a_lock_stays(hub):
    hub.set_display({"idle": False}, 5000)
    hub.auto_idle_tick(IDLE, [], 5002)
    assert hub.display_digest(5002)["idle"] is False
    hub.set_display({"idle": True, "lock": True}, 5010)
    hub.auto_idle_tick(BUSY, [], 9000)
    assert hub.display_digest(9000)["idle"] is True

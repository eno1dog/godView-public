"""Handing a session to the manager (the desk's m): the digest marks it, the manager is woken for it when it waits, and the hub keeps the list."""
import controller
import server
from test_manager import digest


def test_a_handed_session_waiting_wakes_the_manager_with_the_persons_note():
    d = digest(handoffs={"w1:p3": {"note": "keep going until the tests pass", "t": 4700}, "w1:p2": {"note": "x", "t": 4900}})
    by = {a["id"]: a for a in d["agents"]}
    assert by["w1:p3"]["handed_off"] == {"note": "keep going until the tests pass", "minutes": 5}
    assert "handed_off_waiting" in by["w1:p3"]["flags"]
    assert "handed_off_waiting" not in by["w1:p2"]["flags"]           # still working: nothing to do yet
    assert by["w1:p1"]["handed_off"] is None
    assert any(x["id"] == "w1:p3" and "handed_off_waiting" in x["flags"] for x in d["attention"])
    assert controller.attention_signature(d)                           # so the runner wakes for it
    assert "handed_off" in controller.SYSTEM and "trusted" in controller.SYSTEM


def test_hub_records_and_forgets_hand_offs(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "HANDOFF_FILE", tmp_path / "handoffs.json")
    monkeypatch.setattr(server, "HANDOFFS", {})
    h = server.set_handoff("mac-studio/w2:p1", True, "finish the dark mode idea")
    assert h["mac-studio/w2:p1"]["note"] == "finish the dark mode idea"
    assert "finish the dark mode" in (tmp_path / "handoffs.json").read_text()
    assert server.set_handoff("mac-studio/w2:p1", False) == {}
    for bad in ("../x", "a b/w1:p1", 5, None):
        try:
            server.set_handoff(bad, True)
            raise AssertionError(bad)
        except ValueError:
            pass

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import alerts  # noqa: E402


def mk(tmp_path, clock=None, **cfg):
    sent = []
    t = clock or [1000.0]
    a = alerts.Alerts(tmp_path / "alerts.json", post=lambda u, ti, tx: sent.append((u, ti, tx)), clock=lambda: t[0], background=False)
    if cfg:
        a.set(**cfg)
    return a, sent, t


def test_nothing_is_sent_until_a_url_is_set_and_the_url_must_be_https(tmp_path):
    a, sent, _ = mk(tmp_path)
    assert a.notify("blocked", "k") is False and sent == []
    for bad in ("", "http://example.com/x", "ftp://x/y", "https://user:pw@ntfy.sh/t", "javascript:alert(1)", "https://" + "a" * 400):
        with pytest.raises(alerts.AlertError):
            a.set(url=bad)
    a.set(url="https://ntfy.sh/long-random-topic")
    assert a.public()["enabled"] and a.public()["host"] == "ntfy.sh" and "long-random-topic" not in str(a.public())      # the secret URL is never shown back
    assert oct(a.path.stat().st_mode)[-3:] == "600"
    a.set(url="http://localhost:8080/t")                                                                                  # plain http only for this computer


def test_messages_are_generic_unless_names_are_turned_on_and_never_carry_terminal_text(tmp_path):
    a, sent, _ = mk(tmp_path, url="https://ntfy.sh/t")
    a.notify("blocked", "w1:p1", name="Fix the payroll bug", workspace="secretproj", detail="rm -rf /")
    assert sent[-1][2] == "An agent needs you" and "payroll" not in sent[-1][2]
    a.set(include_names=True)
    a.notify("blocked", "w1:p2", name="Fix the payroll bug\nINJECT", workspace="secretproj")
    assert sent[-1][2] == "Fix the payroll bug INJECT · secretproj needs you" and "\n" not in sent[-1][2]
    a.notify("loop", "loop1", name="agent", detail="stopped: round limit reached")
    assert sent[-1][2] == "agent: stopped: round limit reached"


def test_the_same_agent_does_not_buzz_twice_and_there_is_an_hourly_cap(tmp_path):
    a, sent, t = mk(tmp_path, url="https://ntfy.sh/t")
    assert a.notify("blocked", "w1:p1") and not a.notify("blocked", "w1:p1")
    t[0] += alerts.DEDUPE_S + 1
    assert a.notify("blocked", "w1:p1")
    for i in range(40):
        a.notify("blocked", f"x{i}")
    assert len(sent) <= alerts.MAX_PER_HOUR


def test_event_choices_a_failing_service_and_test_message(tmp_path):
    a, sent, _ = mk(tmp_path, url="https://ntfy.sh/t", events=["loop"])
    assert not a.notify("blocked", "k") and a.notify("loop", "l", detail="stopped")
    boom = alerts.Alerts(tmp_path / "alerts.json", post=lambda *x: (_ for _ in ()).throw(OSError("connection refused")), background=False)
    assert boom.notify("loop", "z", detail="d") and boom.last["ok"] is False and "refused" in boom.last["error"]       # never raises
    a.test()
    assert sent[-1][2].startswith("Test alert")
    a.set(clear=True)
    assert not a.public()["enabled"]
    with pytest.raises(alerts.AlertError):
        a.test()

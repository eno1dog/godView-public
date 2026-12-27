"""What an agent is doing right now has to keep up, also when herdr never says that its screen changed (0.9.3 leaves `revision` at 0)."""
import beacon
import server

PANE = {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "claude", "agent_status": "working", "cwd": "/a", "revision": 0}


def test_a_reporter_reads_a_working_agent_again_every_few_seconds():
    reads, st = [], {}

    def reader(pid):
        reads.append(pid)
        return f"Beaming (read {len(reads)})"

    def report(now, status="working"):
        snap = {"panes": [{**PANE, "agent_status": status}], "workspaces": []}
        return beacon.collect("box", st, snapshot=snap, reader=reader, now=now, sessions=lambda ids: {}, discovered=lambda ids: [], past=lambda ids: [],
                              pane_sessions=lambda ps: {})["panes"][0]["last_lines"]
    assert report(3000) == report(3001) == ["Beaming (read 1)"]                         # not on every report
    assert report(3004) == ["Beaming (read 2)"]
    report(3020, "idle")
    n = len(reads)
    report(3030, "idle")
    assert len(reads) == n                                                              # a quiet one far less often
    report(3041, "idle")
    assert len(reads) == n + 1


def test_the_hub_does_the_same_for_its_own_sessions(monkeypatch):
    clock, reads = [3000.0], []
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    monkeypatch.setattr(server, "LAST_CACHE", {})

    def herdr(*a, **k):
        reads.append(a)
        return True, f"Beaming (read {len(reads)})"
    monkeypatch.setattr(server, "herdr", herdr)
    assert server.pane_last(PANE)[1] == server.pane_last(PANE)[1] == ["Beaming (read 1)"]
    clock[0] += 4
    assert server.pane_last(PANE)[1] == ["Beaming (read 2)"]

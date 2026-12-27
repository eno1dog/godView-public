"""The name a person gives a session is its workspace's label: the same on the hub, in the app and on the pages."""
import json
from pathlib import Path

import appsync
import manager
import server


def test_a_label_counts_as_a_name_only_when_it_says_more_than_the_folder():
    for label, cwd, machine, want in json.loads((Path(__file__).parent / "fixtures" / "names.json").read_text()):
        assert manager.given_name(label, cwd, machine) == want, (label, cwd, machine)


def test_the_digest_carries_the_given_name_beside_the_agents_own_title():
    pane = {"pane_id": "studio/w1:p1", "workspace_id": "studio/w1", "agent": "claude", "cwd": "/work/shop", "agent_status": "idle", "terminal_title_stripped": "Fix the login", "machine": "studio"}
    a = manager.build_digest(panes=[pane], ws_labels={"studio/w1": "studio / checkout"}, sessions={}, pane_sessions={}, last={}, prompts={}, since={}, now=1, now_ms=1000, last_seq=0)["agents"][0]
    assert (a["given"], a["name"], a["workspace"]) == ("checkout", "Fix the login", "studio / checkout")
    assert server._live_name(a) == "checkout" and server._live_name({**a, "given": ""}) == "Fix the login"


def test_a_rename_is_news_for_every_device():
    panes = [{"pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle", "title": "Fix the login"}]
    one, two = (appsync.signature(panes, names=[{"workspace_id": "w1", "label": x}]) for x in ("shop", "checkout"))
    assert one != two and one == appsync.signature(panes, names=[{"workspace_id": "w1", "label": "shop"}, {"workspace_id": "w2", "label": "other"}])

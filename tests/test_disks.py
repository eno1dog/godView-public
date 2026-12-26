"""Drive/pool stats: the collector parse, the hub's validation, history and the machines payload."""
import diskstats
import beacon
import server

# the real TrueNAS rack, captured live: two RAIDZ1 pools + a stripe pool, boot-pool filtered out
STATUS = """  pool: fourTBPOOL
 state: ONLINE
config:
	NAME        STATE     READ WRITE CKSUM
	fourTBPOOL  ONLINE       0     0     0
	  raidz1-0  ONLINE       0     0     0
	    00000001-0000-4000-8000-000000000001  ONLINE       0     0     0
	    00000002-0000-4000-8000-000000000002  ONLINE       0     0     0
  pool: threeTBPOOL
 state: ONLINE
config:
	NAME        STATE     READ WRITE CKSUM
	threeTBPOOL ONLINE       0     0     0
	  raidz1-0  ONLINE       0     0     0
	    00000003-0000-4000-8000-000000000003  ONLINE       0     0     0
	    00000004-0000-4000-8000-000000000004  ONLINE       0     0     0
"""
IOSTAT = """pool        alloc   free   read  write   read  write
fourTBPOOL  11.4T   3.14T      2      8   326K  2.13M
  raidz1-0  11.4T   3.14T      2      8   326K  2.13M
    00000001-0000-4000-8000-000000000001      -      -      0      2  83.6K   545K
    00000002-0000-4000-8000-000000000002      -      -      0      2  82.1K   545K
threeTBPOOL 6.47T   1.70T     45     25  7.73M  6.92M
  raidz1-0  6.47T   1.70T     45     25  7.73M  6.92M
    00000003-0000-4000-8000-000000000003      -      -     15      8  2.58M  2.31M
    00000004-0000-4000-8000-000000000004      -      -     15      8  2.60M  2.31M
"""

GOOD = diskstats.zpool_collect({"status": STATUS, "iostat": IOSTAT})


def test_parse_the_real_rack():
    names = {p["name"] for p in GOOD["pools"]}
    assert names == {"fourTBPOOL", "threeTBPOOL"}
    by = {p["name"]: p for p in GOOD["pools"]}
    assert by["fourTBPOOL"]["type"] == "RAIDZ1" and len(by["fourTBPOOL"]["disks"]) == 2
    assert by["threeTBPOOL"]["type"] == "RAIDZ1" and len(by["threeTBPOOL"]["disks"]) == 2
    # per-disk I/O was merged in from iostat by UUID
    assert by["fourTBPOOL"]["disks"][0]["write"] > 100000
    # pool aggregate came from the pool's iostat line
    assert by["threeTBPOOL"]["read"] > 1000000 and 70 <= by["threeTBPOOL"]["cap"] <= 85


def test_clean_keeps_a_good_report_and_bounds_hostile(monkeypatch):
    c = diskstats.clean(GOOD, now=1000)
    assert {p["name"] for p in c["pools"]} == {"fourTBPOOL", "threeTBPOOL"}
    bad = {"platform": "x" * 100, "pools": [{"name": "p", "cap": 500, "read": -5,
            "disks": [{"id": "y" * 200, "read": 1e300}]}, {"name": ""}]}
    c2 = diskstats.clean(bad, now=1000)
    assert c2["platform"] == "zfs"                       # an unknown platform is treated as zfs
    assert c2["pools"][0]["cap"] == 100 and c2["pools"][0]["read"] == diskstats.BIG   # negative pool read falls back to the bounded disk sum
    assert c2["pools"][0]["disks"][0]["read"] == diskstats.BIG and len(c2["pools"][0]["disks"][0]["id"]) == 40
    assert len(c2["pools"]) == 1                          # the empty-named pool was dropped
    assert diskstats.clean(None) is None and diskstats.clean("nope") is None
    assert diskstats.clean({"pools": []}) is None         # no pools is no rack


def test_beacon_carries_disks_through_the_hub_check():
    d = beacon.clean_machine({"machine": "truenas", "panes": [], "disks": GOOD})
    assert d["disks"] and {p["name"] for p in d["disks"]["pools"]} == {"fourTBPOOL", "threeTBPOOL"}
    assert beacon.clean_machine({"machine": "truenas", "panes": []})["disks"] is None   # an older reporter still works


def test_hub_keeps_disk_history_and_ships_it(monkeypatch):
    monkeypatch.setitem(server.MACHINES, "truenas", {"t": 0, "data": beacon.clean_machine({"machine": "truenas", "panes": [], "disks": GOOD})})
    monkeypatch.setattr(server, "DISK_KEEP", 3)
    for t in (1, 2, 2, 3):
        server.record_disks("truenas", diskstats.clean(dict(GOOD, t=t), now=10))
    assert [s[0] for s in server.DISK_HIST["truenas"]] == [1, 2, 3]          # the resent t=2 was skipped
    server.record_disks("truenas", None)
    m = [x for x in server.machines_payload()["machines"] if x["machine"] == "truenas"][0]
    assert m["disks"] and len(m["disk_hist"]) == 3 and m["disk_hist"][0][1] > 0
    assert m["hw"] is None                                    # a drives-only machine carries no hardware

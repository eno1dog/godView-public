"""Hardware stats: the reporter's sample, the hub's validation, history and digest."""
import json

import beacon
import hwstats
import server

GOOD = {"chip": "Apple M5 Max", "model": "Mac17,14", "cores": 18, "p_cores": 6, "e_cores": 12, "uptime": 3600, "cpu": 7.7, "gpu": 64,
        "mem_total": 128 * 2**30, "mem_used": 112 * 2**30, "mem_wired": 98 * 2**30, "pressure": 87, "swap_total": 7 * 2**30, "swap_used": 6 * 2**30,
        "gpu_mem": 94 * 2**30, "disk_total": 10**12, "disk_used": 5 * 10**11, "load": [2.4, 2.2, 2.0], "t": 1_000_000,
        "models": [{"name": "qwen4-code:latest", "vram": 32 * 2**30, "ctx": 262144, "quant": "", "runner": "mlx", "expires": "2319-03-17"}]}


def test_clean_keeps_a_good_report():
    c = hwstats.clean(GOOD, now=1_000_010)
    assert c["chip"] == "Apple M5 Max" and c["gpu"] == 64 and c["pressure"] == 87 and c["load"] == [2.4, 2.2, 2.0]
    assert c["models"] == [{"name": "qwen4-code:latest", "vram": 32 * 2**30, "ctx": 262144, "quant": "", "runner": "mlx", "expires": "2319-03-17"}]


def test_clean_bounds_hostile_values():
    bad = dict(GOOD, cpu=400, gpu=-3, chip="x" * 500, mem_total="lots", t=10**15, load=["a"], models=[{"name": ""}, "nope", {"name": "m", "vram": -5}] + [{"name": f"m{i}"} for i in range(20)])
    c = hwstats.clean(bad, now=1_000_010)
    assert c["cpu"] == 100 and c["gpu"] == 0 and len(c["chip"]) == 40 and c["mem_total"] == 0
    assert c["t"] == 1_000_010                       # a time in the future is clamped to now
    assert c["load"] == []
    assert c["models"][0] == {"name": "m", "vram": 0, "ctx": 0, "quant": "", "runner": "", "expires": ""}
    assert len(c["models"]) <= hwstats.MAX_MODELS
    assert hwstats.clean("nope") is None and hwstats.clean(None) is None


def test_missing_parts_stay_missing():
    c = hwstats.clean({"t": 5}, now=10)
    assert c["cpu"] is None and c["gpu"] is None and c["models"] == [] and c["mem_total"] == 0
    assert hwstats.sample(c)[1:4] == [None, None, None]


def test_ollama_models_parses_api_ps_and_survives_errors():
    raw = json.dumps({"models": [{"name": "nemotron-aux:latest", "size": 9, "size_vram": 19828291092, "context_length": 262144, "runner": "mlx", "details": {"quantization_level": "nvfp4"}}]})
    ms = hwstats.ollama_models(opener=lambda u: raw)
    assert ms[0]["name"] == "nemotron-aux:latest" and ms[0]["vram"] == 19828291092 and ms[0]["ctx"] == 262144 and ms[0]["quant"] == "nvfp4"
    assert hwstats.ollama_models(opener=lambda u: (_ for _ in ()).throw(OSError("refused"))) == []


def test_beacon_payload_carries_hw_through_the_hub_check():
    d = beacon.clean_machine({"machine": "mac-studio", "panes": [], "hw": GOOD})
    assert d["hw"]["gpu"] == 64 and d["hw"]["models"][0]["name"] == "qwen4-code:latest"
    assert beacon.clean_machine({"machine": "mac-studio", "panes": []})["hw"] is None        # an older reporter without hardware still works


def test_hub_keeps_a_bounded_history_and_skips_resent_samples(monkeypatch):
    monkeypatch.setattr(server, "HW_KEEP", 3)
    for t in (1, 2, 2, 3, 4, 5):
        server.record_hw("mac-studio", hwstats.clean(dict(GOOD, t=t), now=10))
    assert [s[0] for s in server.HW_HIST["mac-studio"]] == [3, 4, 5]
    server.record_hw("mac-studio", None)
    assert len(server.HW_HIST["mac-studio"]) == 3


def test_machines_payload_and_digest_show_hardware(monkeypatch):
    monkeypatch.setitem(server.MACHINES, "mac-studio", {"t": 0, "data": beacon.clean_machine({"machine": "mac-studio", "panes": [], "hw": GOOD})})
    server.record_hw("mac-studio", server.MACHINES["mac-studio"]["data"]["hw"])
    m = [x for x in server.machines_payload()["machines"] if x["machine"] == "mac-studio"][0]
    assert m["hw"]["gpu"] == 64 and len(m["hw_hist"]) == 1 and m["hw_hist"][0][2] == 64
    h = server.hardware_digest()["mac-studio"]
    assert h["memory_pressure_pct"] == 87 and h["swap_used_gb"] == 6.0 and h["loaded_models"] == [{"name": "qwen4-code:latest", "mem_gb": 32.0, "context": 262144}]


def test_hostile_non_finite_numbers_do_not_crash_the_hub_cleaners():
    import diskstats
    inf, nan = float("inf"), float("nan")
    c = hwstats.clean(dict(GOOD, cpu=inf, gpu=nan, mem_total=inf, t=inf, load=[inf, nan, 1.5],
                           models=[{"name": "m", "vram": inf, "ctx": 5}]))
    assert c["cpu"] is None and c["gpu"] is None and c["mem_total"] == 0 and c["load"] == [1.5]
    assert diskstats._num(inf) is None and diskstats._num(nan) is None
    assert diskstats.clean({"pools": [{"name": "p", "size": inf, "read": inf, "disks": [{"id": "d", "read": inf}]}]}, now=10)["pools"][0]["read"] == 0


def test_a_non_ascii_bearer_token_is_refused_not_crashed():
    assert server.beacon_machine_of("m1.box.\u00e9", master="secret") is None

import plistlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import service  # noqa: E402

COMMON = dict(home="/Users/u", python="/usr/bin/python3", here="/Users/u/My Tools/godview", url="http://100.1.2.3:8787", key_file="/Users/u/.config/godview/beacon.key")


def test_macos_beacon_launch_agent_starts_at_login_and_is_kept_alive():
    path, data, kind = service.render("beacon", system="Darwin", machine="mac-studio", scans=["/Users/u/Projects", "/Users/u/My Code"], max_repos=24, allow_control=False, **COMMON)
    d = plistlib.loads(data)
    assert kind == "launchd" and path == "/Users/u/Library/LaunchAgents/com.godview.beacon.plist"
    assert d["RunAtLoad"] is True and d["KeepAlive"] is True and d["Label"] == "com.godview.beacon"
    assert d["ProgramArguments"] == ["/usr/bin/python3", "/Users/u/My Tools/godview/godctl", "beacon", "--machine", "mac-studio",
                                     "--scan", "/Users/u/Projects", "--scan", "/Users/u/My Code", "--max-repos", "24"]       # paths with spaces stay one argument
    assert d["EnvironmentVariables"]["GODVIEW_URL"] == "http://100.1.2.3:8787" and d["EnvironmentVariables"]["GODVIEW_KEY_FILE"].endswith("beacon.key")
    assert "/Users/u/.local/bin" in d["EnvironmentVariables"]["PATH"] and d["WorkingDirectory"] == "/Users/u/My Tools/godview"
    assert "--allow-control" not in d["ProgramArguments"]                                                                     # read-only unless asked


def test_control_and_dry_run_flags_are_explicit():
    _, data, _ = service.render("beacon", system="Darwin", machine="m", allow_control=True, **COMMON)
    assert "--allow-control" in plistlib.loads(data)["ProgramArguments"]
    _, data, _ = service.render("runner", system="Darwin", dry_run=True, **COMMON)
    assert plistlib.loads(data)["ProgramArguments"][2:] == ["run", "--dry-run"]
    _, data, _ = service.render("runner", system="Darwin", **COMMON)
    assert plistlib.loads(data)["ProgramArguments"][2:] == ["run"]


def test_linux_systemd_unit_restarts_and_starts_at_boot():
    path, text, kind = service.render("beacon", system="Linux", machine="box", scans=["/home/u/code"], **COMMON)
    assert kind == "systemd" and path == "/Users/u/.config/systemd/user/godview-beacon.service"
    assert "Restart=always" in text and "WantedBy=default.target" in text and "After=network-online.target" in text
    assert "GODVIEW_URL=http://100.1.2.3:8787" in text and "WorkingDirectory=/Users/u/My Tools/godview" in text
    exec_line = next(ln for ln in text.splitlines() if ln.startswith("ExecStart="))
    assert "'/Users/u/My Tools/godview/godctl'" in exec_line and "--machine box --scan /home/u/code" in exec_line


def test_render_rejects_bad_input():
    with pytest.raises(ValueError, match="--machine"):
        service.render("beacon", system="Darwin", **COMMON)
    with pytest.raises(ValueError, match="role"):
        service.render("desk", system="Darwin", **COMMON)


def test_install_validates_before_touching_anything(tmp_path):
    with pytest.raises(ValueError, match="required"):
        service.install("runner", url="", key_file="", print_only=True)
    with pytest.raises(ValueError, match="not found"):
        service.install("runner", url="http://x:1", key_file=str(tmp_path / "missing.key"), print_only=True)
    key = tmp_path / "k"
    key.write_text("secret")
    out = service.install("runner", url="http://x:1", key_file=str(key), print_only=True, here=str(tmp_path))
    assert out["ok"] and "godctl" in out["text"] and not (Path(out["file"]).exists() and str(tmp_path) in out["file"])


def test_tunnel_service_tries_each_address_in_order_and_stays_on_this_computer():
    import plistlib as pl
    path, data, kind = service.render("tunnel", system="Darwin", ssh_user="alexdoe", hosts=["192.168.1.18", "100.64.0.10"], target="100.64.0.10:8787", port=18787,
                                      home="/Users/u", python="/usr/bin/python3", here="/Users/u/My Tools/godview", url="", key_file="")
    d = pl.loads(data)
    assert path.endswith("com.godview.tunnel.plist") and d["RunAtLoad"] is True and d["KeepAlive"] is True
    assert d["WorkingDirectory"] == "/Users/u" and d["ProgramArguments"] == ["/bin/sh", "/Users/u/.local/share/godview/godview-tunnel", "alexdoe", "18787", "100.64.0.10:8787", "192.168.1.18", "100.64.0.10"]
    assert "GODVIEW_KEY_FILE" not in d["EnvironmentVariables"]                     # the tunnel carries no keys
    with pytest.raises(ValueError, match="tunnel needs"):
        service.render("tunnel", system="Darwin", home="/h", python="p", here="/x", url="", key_file="")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GODVIEW_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", "/opt/tools/bin:relative:/usr/bin")
    monkeypatch.setattr(service, "answers", lambda port=8787: False)
    monkeypatch.setattr(service, "_wait", lambda port, seconds=25: True)
    monkeypatch.setattr(service, "load", lambda path, role, kind: ["loaded"])
    monkeypatch.setattr(service, "_run", lambda *a: (0, ""))
    return tmp_path


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_the_hub_is_kept_running_and_only_this_copys_own_is_touched(home, monkeypatch, system):
    monkeypatch.setattr("platform.system", lambda: system)
    assert service.our_hub() is None and service.restart_hub() is None and service.install_hub(uninstall=True)["removed"] is None
    done = service.install_hub(port=9911)
    text = Path(done["file"]).read_text()
    assert done["open"] == "http://127.0.0.1:9911/godview" and service.our_hub() == 9911 and service.restart_hub() is True
    assert "/opt/tools/bin:" in text and "relative" not in text and str(home / "data") in text and "--bind" not in text
    assert service.our_hub(here="/somewhere/else") is None                       # another copy's hub is not ours
    with pytest.raises(RuntimeError, match="another hub"):
        service.install_hub(here="/somewhere/else")
    assert service.install_hub(uninstall=True)["removed"] and not Path(done["file"]).exists()


def test_a_hub_is_not_installed_over_a_running_one_or_on_a_network_without_a_password(home, monkeypatch):
    with pytest.raises(ValueError, match="password"):
        service.install_hub(bind="100.64.0.10")
    monkeypatch.setattr(service, "answers", lambda port=8787: True)
    with pytest.raises(RuntimeError, match="already answers"):
        service.install_hub()
    assert not service._hub_file()[0].exists()


def test_a_computer_that_cannot_keep_it_running_says_so_and_leaves_nothing(home, monkeypatch):
    def no(*a):
        raise RuntimeError("systemctl enable failed: systemctl is not on this computer")
    monkeypatch.setattr(service, "load", no)
    with pytest.raises(RuntimeError, match="Run godview-hub in another window"):
        service.install_hub()
    assert not service._hub_file()[0].exists()

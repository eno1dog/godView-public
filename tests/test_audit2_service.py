"""Regression tests for systemd specifier and environment escaping."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import service  # noqa: E402


def test_systemd_specifiers_and_variables_in_paths_and_settings_are_escaped():
    assert service._systemd("50% $HOME") == "50%% $$HOME"
    out = service.render(
        "beacon", system="Linux", machine="box",
        home="/Users/u", python="/usr/bin/python3", here="/Users/u/My 100% $here",
        url="http://100.1.2.3:8787/p=50%&x=$HOME", key_file="/Users/u/.config/godview/beacon.key",
        scans=["/home/u/code%20$work"])
    assert out[2] == "systemd"
    text = out[1]
    wd = next(line for line in text.splitlines() if line.startswith("WorkingDirectory="))
    env = next(line for line in text.splitlines() if "GODVIEW_URL=" in line)
    exe = next(line for line in text.splitlines() if line.startswith("ExecStart="))
    assert wd == "WorkingDirectory=/Users/u/My 100%% $$here"
    assert env == "Environment='GODVIEW_URL=http://100.1.2.3:8787/p=50%%&x=$$HOME'"
    assert "100%% $$here/godctl" in exe and "--scan" in exe and "/home/u/code%%20$$work" in exe
    assert "GODVIEW_KEY_FILE=/Users/u/.config/godview/beacon.key" in text

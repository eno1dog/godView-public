"""The hub's log shows real errors, not phones that hung up."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


def said(capsys, error):
    srv = server.HubServer.__new__(server.HubServer)
    try:
        raise error
    except Exception:
        srv.handle_error(None, ("127.0.0.1", 1))
    return capsys.readouterr().err


def test_a_hang_up_is_quiet_and_a_real_error_is_not(capsys):
    assert said(capsys, BrokenPipeError()) == "" and said(capsys, ConnectionResetError()) == ""
    assert "KeyError" in said(capsys, KeyError("x"))

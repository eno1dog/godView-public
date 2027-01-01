"""Regression checks for safer commands, preview controls, and quieter background polling."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_past_session_commands_are_shell_quoted_and_previews_guard_view_only_panes():
    h = (ROOT / "godview.html").read_text()
    assert "const shq=s=>" in h
    assert "cd ${shq(r.cwd)}" in h and "${shq(r.id)}" in h
    assert 'data-copy="cd &quot;${esc(r.cwd)}&quot;' not in h
    assert 'class="pvb" data-ctl' in h and "const ctl=SPEC||viewOnly(p)?" not in h
    assert "if(owner&&viewOnly(owner)){toast(viewMsg(owner));return false}" in h


def test_polling_pauses_in_a_hidden_tab_and_only_redraws_changed_rows():
    h = (ROOT / "index.html").read_text()
    for fn in ("poll", "pollLast", "pollPrompts", "pollSessions", "pollActivity"):
        assert f"async function {fn}() {{\n  if (document.hidden) return;" in h, fn
    assert "document.addEventListener('visibilitychange'" in h
    assert "poll(); pollActivity(); pollSessions(); pollLast(); pollPrompts();" in h
    assert "if (e.dataset.h !== h)" in h and "if (l.textContent !== t)" in h
    assert "sessSig" in h and "JSON.stringify(j.sessions)" not in h
    assert "try { return decodeURIComponent(m[1]); } catch (e) { return null; }" in h
    assert "encodeURIComponent(id)" in h and "encodeURIComponent(i.id)" in h

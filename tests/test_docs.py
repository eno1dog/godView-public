"""The documentation page must keep up with the code: every command, tool and palette command is named in it."""
import importlib.machinery
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DOCS = (ROOT / "godview-docs.html").read_text()


def _godctl():
    loader = importlib.machinery.SourceFileLoader("godctl_mod", str(ROOT / "godctl"))
    spec = importlib.util.spec_from_loader("godctl_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_every_godctl_command_is_documented():
    mod = _godctl()
    parser = mod.build_parser()
    cmds = [c for c in next(a for a in parser._actions if getattr(a, "choices", None)).choices if c not in mod.extras().get("commands", [])]
    missing = [c for c in cmds if f"<code>{c}</code>" not in DOCS and f"<code>{c}</code>," not in DOCS and not re.search(rf"<code>[^<]*\b{re.escape(c)}\b[^<]*</code>", DOCS)]
    assert not missing, f"godctl commands missing from the docs: {missing}"


def test_every_palette_command_is_documented():
    html = (ROOT / "godview.html").read_text()
    names = re.findall(r"\{c:'([a-z]+)'", html)
    assert len(names) >= 14
    missing = [n for n in names if f"/{n}" not in DOCS]
    assert not missing, f"palette commands missing from the docs: {missing}"


def test_every_easy_mode_tool_is_documented():
    import godsimple
    missing = [n for n, _, _ in godsimple.TOOLS if f"<code>{n}" not in DOCS]
    assert not missing, f"easy-mode tools missing from the docs: {missing}"


def test_every_agent_route_is_documented():
    server = (ROOT / "server.py").read_text()
    routes = set(re.findall(r'"/api/agent/([a-z-]+)"', server))
    missing = [r for r in routes if r not in DOCS]
    assert not missing, f"/api/agent routes missing from the docs: {missing}"


def test_source_files_named_in_the_docs_exist():
    named = set(re.findall(r"<code>([\w-]+\.(?:py|md|html))</code>", DOCS))
    assert {"server.py", "godview.html", "manager.py"} <= named
    assert [n for n in named if not (ROOT / n).exists()] == []


def test_page_is_self_contained_and_themed():
    assert "<title>God View docs</title>" in DOCS and 'name="viewport"' in DOCS
    assert "prefers-color-scheme:light" in DOCS and ":root[data-theme=" in DOCS          # works in both themes
    assert not re.search(r'(?:src|href)="https?://', DOCS)                              # no external assets
    ids = re.findall(r'<section id="([a-z-]+)"', DOCS)
    assert len(ids) == len(set(ids)) >= 14
    for target in re.findall(r'href="#([a-z-]+)"', DOCS):
        assert target in ids or target in ("overview",), f"broken in-page link #{target}"


def test_every_bundle_ships_the_local_modules_its_files_import():
    """A file that imports a module the bundle does not carry would crash on the other computer. Checked for the hub and the reporter."""
    import ast
    mod = _godctl()
    local = {p.stem for p in ROOT.glob("*.py")}
    problems = []
    for kind, files in mod.BUNDLES.items():
        have = set(files)
        for f in files:
            if not f.endswith(".py") and f != "godctl":
                continue
            tree = ast.parse((ROOT / f).read_text())
            for node in tree.body:                                   # imports at the top of the file run at start-up; lazy ones inside a command only matter if that command is shipped
                names = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else ([node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else [])
                for n in names:
                    if n in local and f"{n}.py" not in have and n != Path(f).stem:
                        problems.append(f"{kind}: {f} imports {n}.py, which is not in the bundle")
    assert not problems, problems


def test_a_private_extras_file_adds_to_a_bundle_and_a_missing_one_changes_nothing(monkeypatch):
    mod = _godctl()
    monkeypatch.setattr(mod, "extras", lambda: {"bundles": {"hub": ["mine.py", "server.py"]}})
    assert mod.bundle_files("hub") == mod.BUNDLES["hub"] + ["mine.py"] and mod.bundle_files("reporter") == mod.BUNDLES["reporter"]
    monkeypatch.setattr(mod, "extras", dict)
    assert mod.bundle_files("hub") == mod.BUNDLES["hub"]

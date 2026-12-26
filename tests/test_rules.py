"""Standing approvals: exact request matching, project scoping, and the stored rule list (rules.py)."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import prompts  # noqa: E402
import rules  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCREENS = ROOT / "tests" / "fixtures" / "screens"


def fixture_prompt(path):
    return prompts.parse_prompt(Path(path).read_text(), "")


def approve(summary, selected=0, options=None, **kw):
    return {"summary": summary, "options": options or ["Allow once", "Allow always", "Reject"], "selected": selected,
            "sig": "sig1", "axis": "v", "agent": "claude", **kw}


# ---------- project matching ----------
def test_project_from_cwd_is_the_folder_name_not_the_home_folder():
    assert rules.project_from_cwd("/Users/me/Projects/alpha") == "alpha"
    assert rules.project_from_cwd("/Users/me/Projects/alpha/sub/dir") == "dir"
    assert rules.project_from_cwd("/home/me/alpha") == "alpha"
    assert rules.project_from_cwd("/srv/alpha/") == "alpha"
    assert rules.project_from_cwd("/Users/me") == "" and rules.project_from_cwd("~") == "" and rules.project_from_cwd("") == ""


def test_project_matches_any_component_case_insensitively_including_subfolders():
    assert rules.project_matches("/Users/me/Projects/Alpha", "alpha")
    assert rules.project_matches("/Users/me/Projects/alpha/sub", "ALPHA")
    assert rules.project_matches("/Users/me/Work/alpha", "alpha")
    assert not rules.project_matches("/Users/me/Projects/alpha2", "alpha")          # never a prefix
    assert not rules.project_matches("/Users/me/Projects/alphabet/sub", "alpha")
    assert not rules.project_matches("/Users/me", "me")                              # the account name is not a project
    assert not rules.project_matches("/Users/me/Projects/alpha", "")
    assert not rules.project_matches("", "alpha")


# ---------- exact request text extracted from real prompts ----------
def test_claude_bash_prompt_extracts_only_the_command_line():
    pr = fixture_prompt(ROOT / "tests" / "fixtures" / "claude_bash_sel1.txt")
    assert rules.requests_of(pr) == ["echo from-bash > b.txt"]
    assert rules.is_eligible(pr)
    assert rules.match([{"project": "proj", "request": "echo from-bash > b.txt"}], "/Users/me/proj", pr)


def test_claude_create_prompt_has_no_rule_request():
    pr = fixture_prompt(ROOT / "tests" / "fixtures" / "claude_create_sel1.txt")
    assert rules.requests_of(pr) == [] and not rules.is_eligible(pr)


def test_codex_command_approval_offers_the_command_with_and_without_dollar():
    pr = fixture_prompt(SCREENS / "codex-approve.txt")
    reqs = rules.requests_of(pr)
    assert "$ touch hello.txt" in reqs and "touch hello.txt" in reqs
    assert all("Reason:" not in r for r in reqs)             # the prose explanation is never a rule
    assert rules.is_eligible(pr)


def test_codex_folder_trust_is_never_a_rule():
    pr = fixture_prompt(SCREENS / "codex-trust.txt")
    assert rules.requests_of(pr) == [] and not rules.is_eligible(pr)
    assert rules.match([{"project": "demo", "request": pr["summary"][0]}], "/Users/me/demo", pr) is None


def test_claude_question_is_never_a_rule():
    pr = fixture_prompt(SCREENS / "claude-question.txt")
    assert pr["kind"] == "question"
    assert rules.requests_of(pr) == [] and not rules.is_eligible(pr)
    assert rules.match([{"project": "p", "request": pr["summary"][0]}], "/Users/me/p", pr) is None


def test_non_question_prompts_are_not_rules_when_they_lack_allow_once_or_reject():
    no_once = approve(["run: ls"], options=["Allow always", "Reject"])
    no_reject = approve(["run: ls"], options=["Allow once", "Allow always"])
    assert rules.requests_of(no_once) == [] and rules.requests_of(no_reject) == []
    assert rules.requests_of(approve(["run: ls"], kind="question")) == []


def test_trust_wording_in_a_command_prompt_is_refused():
    assert rules.requests_of(approve(["run: cat x"], labels=["Yes", "Trust this folder?"])) == []
    assert rules.requests_of(approve(["Do you trust this folder?", "run: ls"])) == []


def test_generic_type_labels_are_never_rules():
    assert rules.requests_of(approve(["Bash command", "Shell command"])) == []
    assert rules.requests_of(approve(["Do you want to proceed?", "Bash command"], options=["Allow once", "Allow always", "Reject"])) == []


def test_opencode_arrow_path_and_command_prefix_variants():
    pr = approve(["→ Read rag/.env", "Path: rag/.env"], options=["Allow once", "Allow always", "Reject"])
    assert rules.requests_of(pr) == ["→ Read rag/.env", "Read rag/.env", "Path: rag/.env", "rag/.env"]
    two = approve(["run: rm -rf build"])
    assert rules.requests_of(two) == ["run: rm -rf build", "rm -rf build"]
    bash = approve(["bash pnpm test"])
    assert rules.requests_of(bash) == ["bash pnpm test", "pnpm test"]
    dollar = approve(["$ git status"])
    assert rules.requests_of(dollar) == ["$ git status", "git status"]


def test_overlong_or_control_character_requests_are_not_offered():
    pr = approve(["x" * (rules.REQUEST_MAX + 1), "run: ls\x07"])
    assert rules.requests_of(pr) == []


def test_missing_highlight_is_never_eligible():
    pr = approve(["run: ls"], selected=None)
    assert rules.requests_of(pr) == ["run: ls", "ls"] and not rules.is_eligible(pr)
    assert rules.match([{"project": "p", "request": "run: ls"}], "/Users/me/p", pr) is None


def test_match_is_exact_text_and_scoped_to_the_project():
    pr = fixture_prompt(SCREENS / "codex-approve.txt")
    exact = {"id": "aaaaaaaa", "project": "app", "request": "touch hello.txt"}
    assert rules.match([exact], "/Users/me/app", pr) is exact
    for wrong in ("touch hello", "touch hello.txt ", "TOUCH HELLO.TXT", "touch hello.txt; rm -rf /"):
        assert rules.match([{"id": "bbbbbbbb", "project": "app", "request": wrong}], "/Users/me/app", pr) is None, wrong
    assert rules.match([exact], "/Users/me/other", pr) is None
    assert rules.match([exact], "/Users/me/other/app-sub", pr) is None
    assert rules.match([exact], "/Users/me/other/app", pr) is exact               # any folder named app
    assert rules.match([], "/Users/me/app", pr) is None


# ---------- rule storage ----------
def test_add_trims_validates_and_dedupes():
    rs, r = rules.add([], "  app ", "  run: ls  ", now=1700000000)
    assert r["project"] == "app" and r["request"] == "run: ls" and r["created"] == 1700000000 and r["hits"] == 0
    assert len(r["id"]) == 8 and all(c in "0123456789abcdef" for c in r["id"])
    with pytest.raises(rules.RuleError, match="already a rule"):
        rules.add(rs, "APP", "run: ls")
    with pytest.raises(rules.RuleError, match="already a rule"):
        rules.add(rs, "app", "  run: ls ")
    rs2, r2 = rules.add(rs, "app", "run: pwd")
    assert len(rs2) == 2 and r2["id"] != r["id"]


@pytest.mark.parametrize("bad", ["", "  ", "a/b", "a\\b", ".", "..", "~", "x" * 81, "a\nb", "a\x00b", None, 5])
def test_bad_projects_are_refused(bad):
    with pytest.raises(rules.RuleError):
        rules.clean_project(bad)


@pytest.mark.parametrize("bad", ["", "  ", "two\nlines", "tab\there", "x" * 301, "bell\x07", None, 9])
def test_bad_requests_are_refused(bad):
    with pytest.raises(rules.RuleError):
        rules.clean_request(bad)


def test_remove_by_id_or_by_exact_project_and_request():
    rs, a = rules.add([], "alpha", "run: ls")
    rs, b = rules.add(rs, "beta", "run: pwd")
    left, hit = rules.remove(rs, rid=a["id"])
    assert hit["id"] == a["id"] and [x["id"] for x in left] == [b["id"]]
    left, hit = rules.remove(left, project="BETA", request=" run: pwd ")
    assert hit["id"] == b["id"] and left == []
    left, hit = rules.remove(rs, project="beta", request="run: pwd!")      # not exact: never removed
    assert hit is None and len(left) == 2
    assert rules.remove(rs, rid="ffffffff")[1] is None


def test_rule_list_is_capped():
    rs = []
    for i in range(rules.RULES_MAX):
        rs, _ = rules.add(rs, "app", f"run: cmd{i}")
    assert len(rs) == rules.RULES_MAX
    with pytest.raises(rules.RuleError, match="at most"):
        rules.add(rs, "app", "one more")


def test_bump_counts_hits_and_records_last():
    rs, r = rules.add([], "app", "run: ls")
    rs = rules.bump(rs, r["id"], now=1700000123.456)
    assert rs[0]["hits"] == 1 and rs[0]["last"] == 1700000123.46
    rs = rules.bump(rs, r["id"], now=1700000200)
    assert rs[0]["hits"] == 2
    assert rules.bump(rs, "deadbeef", now=1)[0]["hits"] == 2


def test_save_and_load_roundtrip_ignores_junk_and_keeps_file_private(tmp_path):
    p = tmp_path / "conf" / "rules.json"
    rs, r = rules.add([], "app", "run: ls", now=10)
    rs = rules.bump(rs, r["id"], now=20)
    rules.save(p, rs)
    assert oct(stat.S_IMODE(p.stat().st_mode)) == oct(0o600) if os.name == "posix" else True
    assert rules.load(p) == rs
    p.write_text(json.dumps({"rules": [rs[0], {"id": "nope", "project": "x", "request": "y"}, "junk",
                                       {"id": "12345678", "project": "x", "request": ""}, rs[0]]}))
    assert [x["id"] for x in rules.load(p)] == [r["id"], r["id"]]
    p.write_text("{not json")
    assert rules.load(p) == []
    assert rules.load(tmp_path / "missing.json") == []


def test_no_default_rules_are_shipped():
    assert rules.load(ROOT / "rules.json") == []
    assert not (ROOT / "rules.json").exists()

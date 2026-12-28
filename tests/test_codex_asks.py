"""Questions Codex asks while it goes on working (its request_user_input_async), from real Codex 0.177 screens."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import beacon  # noqa: E402
import prompts  # noqa: E402
import transcripts  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "screens")
LONG = {"title": "Which of these long example options describes best what you want me to do next with the little test folder?",
        "options": ["Leave the folder exactly as it is and stop working on it now, please", "Write a file", "Ask me again later."]}
FRUIT = {"title": "Which fruit do you like?", "options": ["Apple", "Banana", "Cherry"]}


def screen(name):
    with open(os.path.join(HERE, f"codex-ask-{name}.txt")) as f:
        return f.read()


def test_a_folded_question_is_read_from_the_record():
    pr = prompts.parse_prompt(screen("folded"), "", lambda: [FRUIT, LONG])          # the older one was skipped: the screen says 1
    assert pr["kind"] == "question" and pr["summary"] == [LONG["title"]] and pr["labels"][:3] == LONG["options"] and pr["free"] == 3
    assert prompts.parse_prompt(screen("folded"), "", lambda: []) is None
    assert beacon._clean_prompt(pr)["sig"] == pr["sig"]


def test_the_opened_question_is_the_same_question():
    folded = prompts.parse_prompt(screen("folded"), "", lambda: [LONG])
    opened = prompts.parse_prompt(screen("wrapped"), "")
    assert opened["sig"] == folded["sig"] and opened["selected"] == 0
    assert prompts.parse_prompt(screen("choices"), "")["sig"] == prompts.codex_ask(**FRUIT)["sig"]


def test_a_question_that_only_takes_words():
    pr = prompts.parse_prompt(screen("typed"), "")
    assert pr["summary"] == ["Any other wishes?"] and pr["options"] == ["Other"] and pr["free"] == 0
    assert prompts.keys_for_answer(pr, "text", text="more lemons") == ([("text", "more lemons"), ("keys", ["enter"])], None)


class Codex:
    """A stand-in terminal: shift+left opens or goes on, enter answers."""
    def __init__(self, *screens):
        self.screens, self.at, self.sent = list(screens), 0, []

    def __call__(self, *argv):
        self.sent.append(argv[1:2] + argv[3:])
        if argv[3:] in (("shift+left",), ("enter",)):
            self.at = min(self.at + 1, len(self.screens) - 1)
        return True, "ok"

    def look(self):
        return self.screens[self.at]


def answer(codex, pr, **args):
    return beacon.answer_question(codex, "w1:p1", pr, args, codex.look)


def test_answering_opens_it_checks_it_and_picks(monkeypatch):
    monkeypatch.setattr(beacon.time, "sleep", lambda s: None)
    codex = Codex(screen("folded"), screen("wrapped"), "› Ask Codex to do anything")
    assert answer(codex, prompts.codex_ask(**LONG), choice="option", index=1)[0]
    assert codex.sent == [("send-keys", "shift+left"), ("send-keys", "down"), ("send-keys", "enter")]


def test_when_the_next_question_opens_it_goes_back_to_the_message_box(monkeypatch):
    monkeypatch.setattr(beacon.time, "sleep", lambda s: None)
    codex = Codex(screen("choices"), screen("typed"))
    assert answer(codex, prompts.codex_ask(**FRUIT), choice="text", text="a pear")[0]
    assert codex.sent == [("send-keys", "down", "down", "down"), ("send-text", "a pear"), ("send-keys", "enter"), ("send-keys", "shift+right")]


def test_another_question_is_never_answered(monkeypatch):
    monkeypatch.setattr(beacon.time, "sleep", lambda s: None)
    codex = Codex(screen("folded"), screen("wrapped"))
    ok, why = answer(codex, prompts.codex_ask("Delete it all?", ["Yes", "No"]), choice="option", index=0)
    assert not ok and "Couldn't open" in why
    assert ("send-keys", "enter") not in codex.sent and codex.sent[-1] == ("send-keys", "shift+right")


def record(tmp_path):
    d = tmp_path / ".codex" / "sessions" / "2026" / "12" / "28"
    d.mkdir(parents=True)
    sid = "01a2bb32-2fb2-7f33-908f-8ef14e213813"

    def item(**p):
        return json.dumps({"timestamp": "2026-12-28T05:42:46Z", "type": "response_item", "payload": p})
    said = [{"answer": "Banana", "question": FRUIT["title"], "questionItemId": json.dumps([transcripts.ASKED, "c1", 0])}]
    (d / f"rollout-2026-12-28T05-42-00-{sid}.jsonl").write_text("\n".join([
        json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": "/work/shop"}}),
        item(type="function_call", name=transcripts.ASKED, call_id="c1", arguments=json.dumps({"questions": [FRUIT, {"title": "Any other wishes?"}]})),
        item(type="message", role="user", content=[{"type": "input_text", "text": f"{transcripts.ANSWERED}\n{json.dumps(said)}\n</send_user_message_question_reply>"}])]) + "\n")
    return sid


def test_the_record_says_what_is_still_open(tmp_path):
    left = transcripts.codex_waiting(record(tmp_path), "/work/shop", tmp_path)
    assert [(q["title"], q["options"]) for q in left] == [("Any other wishes?", [])]


def test_the_chat_shows_the_question_and_the_answer_as_words(tmp_path):
    items = [i for m in transcripts.read("codex", record(tmp_path), "/work/shop", home=tmp_path)["messages"] for i in m["items"]]
    assert [i["text"] for i in items] == ["Which fruit do you like?\n- Apple\n- Banana\n- Cherry\n\nAny other wishes?", "Banana"]


def test_codex_terminals_in_one_folder_are_told_apart_by_the_chats_name(tmp_path):
    sid = record(tmp_path)
    other = sid.replace("01a2bb32", "01a2bb99")
    f = next((tmp_path / ".codex" / "sessions").rglob("*.jsonl"))
    f.with_name(f.name.replace(sid, other)).write_text(json.dumps({"payload": {"id": other, "cwd": "/work/shop"}}) + "\n")
    (tmp_path / ".codex" / "session_index.jsonl").write_text("".join(json.dumps({"id": i, "thread_name": n}) + "\n" for i, n in (
        (sid, "First name"), (other, "Fix the cart"), (sid, "Pick a fruit"))))

    def pane(title, cwd="/work/shop"):
        return {"agent": "codex", "cwd": cwd, "terminal_title": title}
    got = transcripts.codex_names([pane("[ . ] Action Required | Pick a fruit | shop"), pane("⠋ Fix the cart | shop"), pane("Pick a fruit | home", "/home"),
                                   pane("First name | shop"), pane("shop")], tmp_path)
    assert [(p.get("agent_session") or {}).get("value") for p in got] == [sid, other, None, None, None]

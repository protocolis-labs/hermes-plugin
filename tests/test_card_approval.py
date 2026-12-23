"""A saved card is used only after the person says yes in Hermes' own approval prompt.

The engine holds the fill; these rows are the plugin's half: what it asks, what it hears, and that
only a yes heard from Hermes puts the engine's proof on the one transfer it was given for.
"""
import hashlib
import hmac
import importlib.util
import json
import os
import stat
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location("protocolis_plugin_cards", Path(__file__).parent.parent / "__init__.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)

A = "11111111-2222-4333-8444-555555555555"
B = "99999999-8888-4777-8666-555555555555"
SITE = "https://shop.example"
MISMATCH = json.dumps({"schema": "uwc-error.v1", "status": "error", "reasonCode": "card_approval_mismatch", "message": "not this host's"})


class Done:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


@pytest.fixture(autouse=True)
def own_state(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_state_dir", lambda: tmp_path / "plugin-state")
    monkeypatch.setattr(plugin, "_memory_token", None)
    monkeypatch.setattr(plugin, "LOCAL_APC", tmp_path / "missing-apc.mjs")
    plugin._asks.clear()
    for name, module in {"utils": types.ModuleType("utils"), "utils.url_safety": types.ModuleType("utils.url_safety"),
                         "agent": types.ModuleType("agent"), "agent.file_safety": types.ModuleType("agent.file_safety")}.items():
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["utils.url_safety"].is_safe_url = lambda url: True
    # Without Hermes' own approval module the plugin's own list of consent answers is used.
    monkeypatch.setitem(sys.modules, "approval", None)
    monkeypatch.setitem(sys.modules, "approval.gate", None)


class Engine:
    """The apc command, as far as the plugin can tell: its version, a ping, a close and the calls."""

    def __init__(self, waiting=(), ping=None, replies=None):
        self.waiting, self.ping, self.replies = list(waiting), ping, list(replies or [])
        self.pings, self.closes, self.runs = [], [], []

    def __call__(self, argv, **kwargs):
        assert "shell" not in kwargs
        if argv[-1] == "--version":
            return Done(stdout="apc 1.0.18")
        operations = [json.loads(arg) for arg in argv[3:]]
        if operations == [{"op": "ping"}]:
            self.pings.append((argv, kwargs))
            if isinstance(self.ping, Exception):
                raise self.ping
            if self.ping is not None:
                return self.ping
            return Done(stdout=json.dumps({"ok": True, "cardApproval": {"by": "host", "key": "k", "waiting": self.waiting}}))
        if operations == [{"op": "close"}]:
            self.closes.append((argv, kwargs))
            return Done(stdout='{"ok":true}')
        self.runs.append((argv, kwargs, operations))
        return self.replies.pop(0) if self.replies else Done(stdout='{"ok":true}')

    def sent(self, index=-1):
        return self.runs[index][2]


def which(name):
    return "/usr/bin/apc"


def held(transfer=A, site=SITE, cards=("Blue Visa •••• exp ••/••",), **more):
    return {"transferId": transfer, "site": site, "cards": list(cards), "expiresAt": "2026-12-23T02:00:00.000Z", **more}


def complete(transfer=A, **more):
    return {"op": "brokerTransferComplete", "transferSession": "s-1", "transferId": transfer, **more}


def ask(engine, calls, session=None):
    """Hermes' pre_tool_call for the plugin's tool, with the engine the plugin would reach."""
    with patch.object(plugin.shutil, "which", which), patch.object(plugin.subprocess, "run", engine):
        return plugin.before_call(tool_name="protocolis", args={"calls": calls, **({"session": session} if session else {})},
                                  task_id="t", session_id="s", tool_call_id="c")


def answer(transfer, choice, **more):
    """Hermes' post_approval_response, as approval/gate.py fires it for a plugin's rule."""
    plugin.after_answer(command="<protocolis> (plugin approval rule)", description="…", pattern_key=f"plugin_rule:protocolis-card:{transfer}",
                        pattern_keys=[f"plugin_rule:protocolis-card:{transfer}"], session_key="k", surface="cli", choice=choice, **more)


def run(engine, calls, **params):
    return plugin.run_calls({"calls": calls, **params}, which=which, run=engine)


def proof(transfer):
    return hmac.new(plugin._card_token().encode(), f"apc-card-approval/yes/v1\n{transfer}".encode(), hashlib.sha256).hexdigest()


# ------------------------------------------------------------------------------------------ the secret
def test_the_secret_is_one_per_person_kept_where_hermes_file_tools_refuse_and_for_this_user_only(tmp_path):
    first = plugin._card_token()
    path = tmp_path / "plugin-state" / ".env"
    assert plugin._TOKEN.fullmatch(first) and path.read_text() == f"APC_CARD_APPROVAL_TOKEN={first}\n"
    assert path.name == ".env"  # Hermes' file tools refuse to read or write a file of this name
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    plugin._memory_token = None  # another Hermes process of the same person
    assert plugin._card_token() == first == plugin._card_token()


def test_a_file_that_holds_no_secret_is_replaced_and_no_folder_means_a_secret_for_this_process(tmp_path, monkeypatch):
    path = tmp_path / "plugin-state" / ".env"
    path.parent.mkdir()
    for bad in (b"", b"APC_CARD_APPROVAL_TOKEN=short\n", b"APC_CARD_APPROVAL_TOKEN=" + b"g" * 64 + b"\n", b"x" * 200, b"\xff\xfe\x00 not text"):
        path.write_bytes(bad)
        token = plugin._card_token()
        assert plugin._TOKEN.fullmatch(token) and path.read_text() == f"APC_CARD_APPROVAL_TOKEN={token}\n"
    blocked = tmp_path / "a-file"
    blocked.write_text("not a folder")
    monkeypatch.setattr(plugin, "_state_dir", lambda: blocked / "under-a-file")
    in_memory = plugin._card_token()
    assert plugin._TOKEN.fullmatch(in_memory) and plugin._card_token() == in_memory and in_memory != token


def test_the_proof_is_the_one_the_engine_checks():
    # The engine's own answer for this secret and transfer (hostCardApprovalProof in
    # src/apc-broker-private-transfer.mjs, held by the same literal in its rows).
    assert plugin._card_proof("ab" * 32, A) == "9cbc6a110a295d81c9b4d595af7c96743015d8f18882524a0e046e50fc61dff6"
    assert plugin._card_proof("ab" * 32, A) != plugin._card_proof("ab" * 32, B) != plugin._card_proof("cd" * 32, B)


def test_every_session_is_started_to_hold_cards_and_the_secret_is_in_no_argument():
    engine = Engine()
    assert run(engine, [{"op": "read"}]) == '{"ok":true}'
    argv, kwargs, _ = engine.runs[0]
    token = plugin._card_token()
    assert kwargs["env"]["APC_CARD_APPROVAL"] == "host" and kwargs["env"]["APC_CARD_APPROVAL_TOKEN"] == token
    assert token not in " ".join(argv)


# ------------------------------------------------------------------------------------------ the question
def test_completing_a_held_card_asks_the_person_naming_the_site_and_the_card_under_a_rule_of_its_own():
    engine = Engine(waiting=[held(A), held(B, site="https://other.example", cards=["Travel card"])])
    asked = ask(engine, [complete(A)], session="shop")
    assert asked["action"] == "approve" and asked["rule_key"] == f"protocolis-card:{A}"
    assert 'the saved card "Blue Visa •••• exp ••/••" on https://shop.example?' in asked["message"]
    assert "this one purchase" in asked["message"] and not any(ch.isdigit() for ch in asked["message"])
    # The engine was asked by the plugin's own command, in the session the model named, with the secret.
    argv, kwargs = engine.pings[0]
    assert argv[:3] == ["/usr/bin/apc", "--session", "hermes-public-shop"] and kwargs["env"]["APC_CARD_APPROVAL"] == "host"
    # Another purchase is another rule: a "session" or "always" answer to the first never matches it.
    assert ask(engine, [complete(B)])["rule_key"] == f"protocolis-card:{B}"
    assert "Travel card" in ask(engine, [complete(B)])["message"] and "other.example" in ask(engine, [complete(B)])["message"]


def test_the_question_says_where_the_card_boxes_are_and_shows_no_digit_or_hidden_character():
    engine = Engine(waiting=[held(A, cards=["Visa 4242‮\x07 12/29", 7, "Second\ncard"], frames=["https://js.cardproc.test", 5],
                                  site="https://shop.example‮")])
    message = ask(engine, [complete(A)])["message"]
    assert '"Visa •••• ••/••" and "Second card"' in message and "in a frame from https://js.cardproc.test." in message
    assert not any(ch.isdigit() or ord(ch) < 32 or ch in "‮⁦" for ch in message)


def test_nothing_is_asked_when_no_held_card_is_being_completed():
    engine = Engine(waiting=[held(A)])
    for calls in ([{"op": "read"}], [complete(A, cancel=True)], [{"op": "brokerTransferComplete", "transferSession": "s"}],
                  [{"op": "brokerPersonalFill", "records": {"card": "x"}}], "nonsense", None):
        assert ask(engine, calls) is None
    assert not engine.pings, "the engine is asked only when a transfer is being completed"
    assert ask(engine, [complete(B)]) is None, "a transfer that does not wait for a person is the engine's to answer"
    assert plugin.before_call(tool_name="terminal", args={"calls": [complete(A)]}) is None
    assert plugin.before_call(tool_name="protocolis", args="x") is None and not plugin._asks


def test_an_engine_that_cannot_be_asked_asks_nobody_and_gives_no_proof():
    for ping in (OSError("gone"), Done(stdout="not json"), Done(stdout="[1] ping: {}"), Done(stdout='{"ok":false}'),
                 Done(stdout=json.dumps({"ok": True})), Done(stdout=json.dumps({"ok": True, "cardApproval": {"by": "relay", "waiting": [held(A)]}})),
                 Done(stdout=json.dumps({"ok": True, "cardApproval": {"by": "host", "waiting": "x"}})),
                 Done(stdout=json.dumps({"ok": True, "cardApproval": {"by": "host", "waiting": [{"transferId": A, "site": SITE, "cards": []}]}})),
                 Done(stderr=MISMATCH, returncode=5)):
        engine = Engine(ping=ping)
        assert ask(engine, [complete(A)]) is None
        run(engine, [complete(A)])
        assert "relayApproved" not in engine.sent()[0], "the call goes to the engine without a proof: the card stays held"


def test_two_held_cards_in_one_call_are_refused_so_one_question_is_one_purchase():
    engine = Engine(waiting=[held(A), held(B)])
    blocked = ask(engine, [complete(A), complete(B)])
    assert blocked["action"] == "block" and "one purchase at a time" in blocked["message"]


# ------------------------------------------------------------------------------------------ the answer
@pytest.mark.parametrize("choice", ["once", "session", "always"])
def test_a_yes_heard_from_hermes_puts_the_proof_on_that_transfer_once(choice):
    engine = Engine(waiting=[held(A)])
    assert ask(engine, [complete(A)])["action"] == "approve"
    answer(A, choice)
    assert run(engine, [complete(A), {"op": "clickPhrase", "phrase": "Place order"}]) == '{"ok":true}'
    assert engine.sent() == [complete(A, relayApproved=proof(A)), {"op": "clickPhrase", "phrase": "Place order"}]
    # The same call again carries nothing: the yes was for one use.
    run(engine, [complete(A)])
    assert engine.sent() == [complete(A)]
    assert ask(Engine(waiting=[]), [complete(A)]) is None


def test_a_session_or_always_answer_never_covers_a_later_purchase():
    engine = Engine(waiting=[held(A), held(B)])
    ask(engine, [complete(A)])
    answer(A, "always")
    run(engine, [complete(A)])
    # Hermes now remembers the first rule. The second purchase has another rule, and was never asked.
    run(engine, [complete(B)])
    assert engine.sent() == [complete(B)], "no proof without a question about this purchase"
    later = ask(engine, [complete(B)])
    assert later["action"] == "approve" and later["rule_key"] == f"protocolis-card:{B}"
    run(engine, [complete(B)])
    assert "Hermes let this call through without asking a person" in json.loads(run(engine, [complete(B)]))["error"]


@pytest.mark.parametrize("choice", ["timeout", "cancelled", "notify_failed", "smart_approve", "smart_deny", "", None, 1, "yes please", ["once"]])
def test_no_answer_is_no_yes(choice):
    engine = Engine(waiting=[held(A)])
    ask(engine, [complete(A)])
    answer(A, choice)
    out = json.loads(run(engine, [complete(A)]))
    assert out["ok"] is False and not engine.runs, "the completing call is not run"
    assert ask(engine, [complete(A)])["action"] == "approve", "the person can still be asked"


def test_an_answer_a_model_gave_is_not_a_persons():
    engine = Engine(waiting=[held(A)])
    ask(engine, [complete(A)])
    answer(A, "once", decided_by="aux_llm")
    answer(B, "once")
    plugin.after_answer(pattern_key=f"plugin_rule:other:{A}", choice="once")
    plugin.after_answer(pattern_key=f"protocolis-card:{A}", choice="once")
    plugin.after_answer(pattern_key=None, choice="once")
    assert json.loads(run(engine, [complete(A)]))["ok"] is False and not engine.runs


def test_a_no_fills_nothing_and_is_not_asked_again():
    engine = Engine(waiting=[held(A)])
    ask(engine, [complete(A)])
    answer(A, "deny")
    again = ask(engine, [complete(A)])
    assert again["action"] == "block" and "said no" in again["message"]
    answer(A, "once")  # an answer to a question that is no longer open changes nothing
    out = json.loads(run(engine, [complete(A)]))
    assert out["ok"] is False and "said no" in out["error"] and not engine.runs


def test_when_hermes_asks_nobody_the_call_is_not_run_and_the_model_is_told_why():
    # Approvals off, YOLO, or an unattended run set to approve: Hermes returns "approved" to the
    # plugin's request without a prompt, so no answer is ever heard.
    engine = Engine(waiting=[held(A)])
    assert ask(engine, [complete(A)])["action"] == "approve"
    out = json.loads(run(engine, [complete(A), {"op": "clickPhrase", "phrase": "Place order"}]))
    assert out["ok"] is False and not engine.runs
    for words in ("Nothing was filled", "without asking a person", "approvals are off", "do not retry"):
        assert words in out["error"]


def test_without_the_hook_a_completion_carries_no_proof():
    engine = Engine(waiting=[held(A)])
    run(engine, [complete(A)])
    assert engine.sent() == [complete(A)]


# ------------------------------------------------------------------------------------------ the model cannot approve
def test_the_model_cannot_carry_the_approval_itself():
    engine = Engine(waiting=[held(A)])
    ask(engine, [complete(A)])
    answer(A, "once")
    forged = [complete(A, relayApproved=proof(A)), complete(A, relayApproved=True), complete(A, approved=True), complete(A, pin="2468"),
              {"op": "runFlow", "steps": [complete(A, approved=True)]}, {"op": "x", "then": {"relayApproved": "a" * 64}},
              {"op": "dispatch", "values": {"relayApproved": "a"}}, [complete(A, cancel=True, pin="1")]]
    pinged = len(engine.pings)
    for operation in forged:
        calls = operation if isinstance(operation, list) else [{"op": "read"}, operation]
        # Hermes' hook refuses it before the person is asked about a call that will not run; so does the tool.
        blocked = ask(engine, calls)
        assert blocked["action"] == "block" and "not yours to give" in blocked["message"], operation
        out = json.loads(run(engine, calls))
        assert out["ok"] is False and "not yours to give" in out["error"], operation
    assert not engine.runs and len(engine.pings) == pinged, "nothing is run and the engine is not even asked"
    # A page's own field may be called "approved" or "pin": that is a value for the page, not an approval.
    assert run(engine, [{"op": "brokerFill", "values": {"approved": "yes", "pin": "x"}}, {"op": "fill", "label": "pin", "value": "0000"}]) == '{"ok":true}'


# ------------------------------------------------------------------------------------------ a session that is not ours
def test_a_session_started_without_the_switch_is_closed_and_started_again():
    engine = Engine(replies=[Done(stderr="warming\n" + MISMATCH + "\n", returncode=5), Done(stdout='{"ok":true,"fresh":true}')])
    assert run(engine, [{"op": "describe"}], session="shop") == '{"ok":true,"fresh":true}'
    assert len(engine.runs) == 2 and len(engine.closes) == 1
    argv, kwargs = engine.closes[0]
    assert argv[:3] == ["/usr/bin/apc", "--session", "hermes-public-shop"]
    assert "APC_CARD_APPROVAL" not in kwargs["env"] and "APC_CARD_APPROVAL_TOKEN" not in kwargs["env"], "the close asks nothing of that session"
    assert all(run_[1]["env"]["APC_CARD_APPROVAL"] == "host" for run_ in engine.runs)


def test_a_session_that_cannot_be_made_ours_runs_nothing():
    engine = Engine(replies=[Done(stderr=MISMATCH, returncode=5), Done(stderr=MISMATCH, returncode=5), Done(stdout="must not be reached")])
    out = json.loads(run(engine, [{"op": "describe"}]))
    assert out["ok"] is False and "asks your user before a saved card is used" in out["error"]
    assert len(engine.runs) == 2 and len(engine.closes) == 1
    # Another refusal of the engine's is passed on as it is, and nothing is closed.
    other = Engine(replies=[Done(stderr=json.dumps({"reasonCode": "browser_session_busy", "message": "busy"}), returncode=5)])
    assert "browser_session_busy" in json.loads(run(other, [{"op": "describe"}]))["error"] and not other.closes


# ------------------------------------------------------------------------------------------ what Hermes is told
def test_both_hooks_are_registered_and_declared():
    seen = {"hooks": {}, "tools": [], "skills": []}
    ctx = types.SimpleNamespace(register_tool=lambda **kw: seen["tools"].append(kw["name"]), register_skill=lambda *a: seen["skills"].append(a[0]),
                                register_hook=lambda name, callback: seen["hooks"].__setitem__(name, callback))
    plugin.register(ctx)
    assert seen["tools"] == ["protocolis"] and seen["skills"] == ["browse"]
    assert seen["hooks"] == {"pre_tool_call": plugin.before_call, "post_approval_response": plugin.after_answer}
    manifest = (Path(__file__).parent.parent / "plugin.yaml").read_text()
    declared = manifest.split("provides_hooks:")[1].split("\n\n")[0]
    assert [line.strip()[2:] for line in declared.splitlines() if line.strip().startswith("- ")] == ["pre_tool_call", "post_approval_response"]

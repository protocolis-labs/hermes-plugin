import importlib.util
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("protocolis_plugin", Path(__file__).parent.parent / "__init__.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


class Done:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def call(params, reply=None, which=lambda name: "/usr/bin/apc"):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        if isinstance(reply, Exception):
            raise reply
        return reply or Done(stdout='{"ok":true}')

    return plugin.run_calls(params, which=which, run=run), seen


def test_each_operation_is_one_json_argument_and_no_shell():
    out, seen = call({"calls": [{"op": "navigate", "url": "https://example.com/?a=1&b='x'"}, {"op": "read"}]})
    assert out == '{"ok":true}'
    assert seen["argv"][:3] == ["/usr/bin/apc", "--session", "hermes"]
    assert [json.loads(a) for a in seen["argv"][3:]] == [
        {"op": "navigate", "url": "https://example.com/?a=1&b='x'"}, {"op": "read"}]
    assert "shell" not in seen["kwargs"] and seen["kwargs"]["timeout"] == plugin.DEFAULT_TIMEOUT_S


def test_child_receives_only_cli_settings():
    settings = {"PATH": "/bin", "APC_STATE_ROOT": "/test/state", "APC_SETTINGS_ROOT": "/test/config"}
    host = {
        **settings,
        "HERMES_YOLO_MODE": "1",
        "OPENAI_API_KEY": "test-only",
        "APC_BROKER_PASSPHRASE": "test-only",
        "NODE_OPTIONS": "--inspect",
        "UNRELATED": "test-only",
    }
    with patch.dict(os.environ, host, clear=True):
        _, seen = call({"calls": {"op": "read"}, "env": {"UNRELATED": "override"}})
        assert seen["kwargs"]["env"] == settings
        assert os.environ["UNRELATED"] == "test-only"


def test_empty_environment_still_passes_an_explicit_mapping():
    with patch.dict(os.environ, {}, clear=True):
        _, seen = call({"calls": {"op": "describe"}})
        assert seen["kwargs"]["env"] == {}


def test_session_label_is_cleaned_and_one_operation_may_come_bare():
    _, seen = call({"calls": {"op": "describe"}, "session": "shop; rm -rf / --flag"})
    assert seen["argv"][2] == "shop-rm-rf-flag" and len(seen["argv"]) == 4


def test_bad_calls_never_reach_the_engine():
    for bad in ({}, {"calls": []}, {"calls": ["navigate"]}, {"calls": [{"url": "x"}]},
                {"calls": [{"op": "read"}] * (plugin.MAX_CALLS + 1)}):
        out, seen = call(bad)
        assert json.loads(out)["ok"] is False and not seen


def test_missing_engine_says_how_the_person_installs_it():
    out, seen = call({"calls": [{"op": "read"}]}, which=lambda name: None)
    assert "npm install -g @protocolis/engine" in json.loads(out)["error"] and not seen


def test_timeout_is_reported_as_uncertain_and_bounded():
    out, seen = call({"calls": [{"op": "submit"}], "timeout_seconds": 99999},
                     reply=subprocess.TimeoutExpired("apc", 600))
    assert json.loads(out)["uncertain"] is True and seen["kwargs"]["timeout"] == plugin.MAX_TIMEOUT_S


def test_engine_reply_is_returned_unchanged_and_errors_surface():
    assert call({"calls": [{"op": "read"}]}, reply=Done(stdout="page text ▸ c1 held\n"))[0] == "page text ▸ c1 held"
    out, _ = call({"calls": [{"op": "read"}]}, reply=Done(stderr="terms not accepted", returncode=2))
    assert json.loads(out) == {"ok": False, "error": "terms not accepted"}

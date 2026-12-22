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


def call(params, reply=None, which=lambda name: "/usr/bin/apc", local_entry=None):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        if isinstance(reply, Exception):
            raise reply
        return reply or Done(stdout='{"ok":true}')

    with patch.object(plugin, "LOCAL_APC", local_entry or Path(__file__).parent / "missing-apc.mjs"):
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


def test_navigation_runs_hermes_url_safety_before_engine(monkeypatch):
    checked = []
    monkeypatch.setattr(plugin, "_hermes_is_safe_url", lambda url: checked.append(url) or True)
    out, seen = call({"calls": [{"op": "navigate", "url": "https://example.com/"}]})
    assert out == '{"ok":true}' and seen and checked == ["https://example.com/"]


def test_unsafe_navigation_never_reaches_engine(monkeypatch):
    monkeypatch.setattr(plugin, "_hermes_is_safe_url", lambda url: False)
    for url in ("file:///home/v/.ssh/id_rsa", "view-source:file:///tmp/x", "jar:file:///tmp/x!/index"):
        out, seen = call({"calls": [{"op": "navigate", "url": url}]})
        assert json.loads(out)["ok"] is False and not seen


def test_back_navigation_is_not_an_address_lookup(monkeypatch):
    monkeypatch.setattr(plugin, "_hermes_is_safe_url", lambda url: (_ for _ in ()).throw(AssertionError(url)))
    out, seen = call({"calls": [{"op": "navigate", "url": "back"}]})
    assert out == '{"ok":true}' and seen


def test_upload_requires_owner_configured_folder(tmp_path):
    with patch.dict(os.environ, {}, clear=True):
        out, seen = call({"calls": [{"op": "upload", "path": str(tmp_path / "document.pdf")}]})
    assert "PROTOCOLIS_UPLOAD_ROOT" in json.loads(out)["error"] and not seen


def test_upload_is_contained_and_uses_hermes_read_guard(tmp_path, monkeypatch):
    root = tmp_path / "uploads"
    root.mkdir()
    allowed = root / "document.pdf"
    allowed.write_bytes(b"ok")
    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"no")
    checked = []
    monkeypatch.setattr(plugin, "_hermes_read_guard", lambda path: checked.append(path))
    with patch.dict(os.environ, {"PROTOCOLIS_UPLOAD_ROOT": str(root)}, clear=True):
        out, seen = call({"calls": [{"op": "upload", "paths": [str(allowed)]}]})
        assert out == '{"ok":true}' and seen and checked == [str(allowed)]
        out, seen = call({"calls": [{"op": "upload", "paths": [str(outside)]}]})
    assert "outside" in json.loads(out)["error"] and not seen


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


def test_local_install_prefers_node_entry_with_spaces_and_no_shell(tmp_path):
    entry = tmp_path / "plugin with spaces" / "apc.mjs"
    entry.parent.mkdir()
    entry.touch()
    out, seen = call({"calls": {"op": "read"}}, which={"node": "/bin/node", "apc": "/bin/apc"}.get, local_entry=entry)
    assert out == '{"ok":true}'
    assert seen["argv"] == ["/bin/node", str(entry), "--session", "hermes", '{"op": "read"}']
    assert "shell" not in seen["kwargs"]
    assert seen["kwargs"]["stdin"] == subprocess.DEVNULL


def test_local_install_requires_node_and_never_runs_an_installer(tmp_path):
    entry = tmp_path / "apc.mjs"
    entry.touch()
    out, seen = call({"calls": {"op": "read"}}, which=lambda name: None, local_entry=entry)
    assert "Node.js" in json.loads(out)["error"] and not seen


def test_local_terms_require_owner_setup(tmp_path):
    entry = tmp_path / "apc.mjs"
    entry.touch()
    out, seen = call({"calls": {"op": "read"}}, Done(stderr="run apc --accept-terms", returncode=2),
                         which={"node": "/bin/node"}.get, local_entry=entry)
    assert "npm run setup" in json.loads(out)["error"]
    assert "--accept-terms" not in seen["argv"]

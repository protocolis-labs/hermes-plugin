import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location("protocolis_plugin", Path(__file__).parent.parent / "__init__.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


@pytest.fixture(autouse=True)
def own_state(tmp_path, monkeypatch):
    """The plugin's one stored thing goes to a folder of the test, never the person's."""
    monkeypatch.setattr(plugin, "_state_dir", lambda: tmp_path / "plugin-state")
    monkeypatch.setattr(plugin, "_memory_token", None)
    plugin._asks.clear()


@pytest.fixture(autouse=True)
def hermes(monkeypatch):
    """Hermes' own guards, as modules the plugin imports. Each test may change an answer."""
    guards = types.SimpleNamespace(safe=lambda url: url.startswith("https://"), read=lambda path: None,
                                   denied=lambda path: False)
    url_safety, file_safety = types.ModuleType("utils.url_safety"), types.ModuleType("agent.file_safety")
    url_safety.is_safe_url = lambda url: guards.safe(url)
    file_safety.raise_if_read_blocked = lambda path: guards.read(path)
    file_safety.is_write_denied = lambda path: guards.denied(path)
    for name, module in {"utils": types.ModuleType("utils"), "utils.url_safety": url_safety,
                         "agent": types.ModuleType("agent"), "agent.file_safety": file_safety}.items():
        monkeypatch.setitem(sys.modules, name, module)
    return guards


class Done:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


# Set on every engine process, whatever Hermes' own environment says.
ALWAYS = {"APC_DESTINATIONS_PUBLIC_ONLY": "1", "APC_ENTRY_HINTS_OUTSIDE_LOOKUPS": "off", "APC_AGENT_NAME": "Hermes"}


def card_host():
    """What a session is started with, so the engine holds every saved-card fill for the person's yes."""
    return {"APC_CARD_APPROVAL": "host", "APC_CARD_APPROVAL_TOKEN": plugin._card_token()}


def call(params, reply=None, which=lambda name: "/usr/bin/apc", local_entry=None, version="apc 1.0.23"):
    seen = {}

    def run(argv, **kwargs):
        if argv[-1] == "--version":
            assert kwargs["env"].items() >= ALWAYS.items() and "APC_CARD_APPROVAL_TOKEN" not in kwargs["env"]
            return Done(stdout=version)
        seen["argv"], seen["kwargs"] = argv, kwargs
        if isinstance(reply, Exception):
            raise reply
        return reply or Done(stdout='{"ok":true}')

    with patch.object(plugin, "LOCAL_APC", local_entry or Path(__file__).parent / "missing-apc.mjs"):
        return plugin.run_calls(params, which=which, run=run), seen


def test_each_operation_is_one_json_argument_and_no_shell():
    out, seen = call({"calls": [{"op": "navigate", "url": "https://example.com/?a=1&b='x'"}, {"op": "read"}]})
    assert out == '{"ok":true}'
    assert seen["argv"][:3] == ["/usr/bin/apc", "--session", "hermes-public-default"]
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
        assert seen["kwargs"]["env"] == {**settings, **ALWAYS, **card_host()}
        assert os.environ["UNRELATED"] == "test-only"


def test_empty_environment_still_passes_an_explicit_mapping():
    with patch.dict(os.environ, {}, clear=True):
        _, seen = call({"calls": {"op": "describe"}})
        assert seen["kwargs"]["env"] == {**ALWAYS, **card_host()}


def test_session_label_is_cleaned_and_one_operation_may_come_bare():
    _, seen = call({"calls": {"op": "describe"}, "session": "shop; rm -rf / --flag"})
    assert seen["argv"][2] == "hermes-public-shop-rm-rf-flag" and len(seen["argv"]) == 4


def test_bad_calls_never_reach_the_engine():
    for bad in ({}, {"calls": []}, {"calls": ["navigate"]}, {"calls": [{"url": "x"}]},
                {"calls": [{"op": "read"}] * (plugin.MAX_CALLS + 1)}):
        out, seen = call(bad)
        assert json.loads(out)["ok"] is False and not seen


def refused(operation, words, **kwargs):
    out, seen = call({"calls": [operation]}, **kwargs)
    assert json.loads(out)["ok"] is False and words in json.loads(out)["error"] and not seen, out


def test_every_address_goes_through_hermes_url_safety(hermes):
    checked = []
    hermes.safe = lambda url: checked.append(url) or "inside" not in url
    good = {"op": "navigate", "url": "https://example.com/"}
    assert call({"calls": [good]})[0] == '{"ok":true}' and checked == ["https://example.com/"]
    for operation in ({"op": "navigate", "url": "https://inside.test/"}, {"op": "download", "url": "https://inside.test/a", "path": "/tmp/a"},
                      {"op": "readDocument", "url": "https://inside.test/a.pdf"}, {"op": "identityTab", "action": "claim", "url": "https://inside.test/"},
                      {"op": "runFlow", "startUrl": "https://inside.test/"}, {"op": "x", "steps": [{"url": "https://inside.test/"}]},
                      {"op": "download", "url": "//inside.test/a", "path": "/tmp/a"}, {"op": "navigate", "url": ["https://inside.test/"]}):
        refused(operation, "address")


def test_file_addresses_are_refused_inside_wrappers_even_if_hermes_allows_them(hermes):
    hermes.safe = lambda url: True
    for url in ("file:///etc/passwd", " FILE:///etc/passwd", "view-source:file:///tmp/x", "jar:file:///tmp/x!/index",
                "view-source:view-source:file:///tmp/x", "view-source:jar:file:///x!/y"):
        refused({"op": "navigate", "url": url}, "address")
        refused({"op": "readDocument", "url": url}, "address")


def test_back_and_page_relative_addresses_are_not_lookups(hermes):
    hermes.safe = lambda url: (_ for _ in ()).throw(AssertionError(url))
    for operation in ({"op": "navigate", "url": "back"}, {"op": "readDocument", "url": "/files/a.pdf"}):
        assert call({"calls": [operation]})[0] == '{"ok":true}'


def test_upload_requires_a_folder_the_owner_set_aside(tmp_path):
    operation = {"op": "upload", "path": str(tmp_path / "document.pdf")}
    with patch.dict(os.environ, {"HOME": str(tmp_path / "home")}, clear=True):
        refused(operation, "PROTOCOLIS_UPLOAD_ROOT")
        for root in ("uploads", str(tmp_path / "home"), str(tmp_path), "/"):
            with patch.dict(os.environ, {"PROTOCOLIS_UPLOAD_ROOT": root}):
                refused(operation, "PROTOCOLIS_UPLOAD_ROOT")


def test_files_are_contained_guarded_and_sent_as_the_path_that_was_checked(tmp_path, hermes):
    root = tmp_path / "uploads"
    root.mkdir()
    allowed, outside, link, alias = root / "document.pdf", tmp_path / "id_rsa", root / "link", root / "alias.pdf"
    allowed.write_bytes(b"ok")
    outside.write_bytes(b"no")
    link.symlink_to(outside)
    alias.symlink_to(allowed)
    checked = []
    hermes.read = checked.append
    with patch.dict(os.environ, {"PROTOCOLIS_UPLOAD_ROOT": str(root)}):
        _, seen = call({"calls": [{"op": "upload", "paths": [str(allowed), str(alias)]}]})
        assert json.loads(seen["argv"][3])["paths"] == [str(allowed)] * 2 and checked == [str(allowed)] * 2
        for path in (str(outside), str(link), str(root / ".." / "id_rsa"), "document.pdf", 7):
            # The engine sends files under more than one operation name.
            for operation in ({"op": "upload", "path": path}, {"op": "upload", "paths": [str(allowed), path]},
                              {"op": "identityPage", "action": "upload", "paths": [path]}, {"op": "x", "then": {"path": path}}):
                refused(operation, "was not run")

        def block(path):
            raise ValueError(f"Access denied: {path}")
        hermes.read = block
        refused({"op": "upload", "path": str(allowed)}, "refused by Hermes file safety")
        assert str(allowed) not in call({"calls": [{"op": "upload", "path": str(allowed)}]})[0]


def test_saved_files_go_through_hermes_write_guard(tmp_path, hermes):
    target = str(tmp_path / "report.pdf")
    operation = {"op": "download", "path": target}
    assert json.loads(call({"calls": [operation]})[1]["argv"][3])["path"] == target
    hermes.denied = lambda path: path == target
    refused(operation, "refused by Hermes file safety")
    hermes.denied = lambda path: False
    with patch.dict(os.environ, {"HOME": "/home/someone"}):
        for path in ("/home/someone/.bashrc", "/home/someone/.config/autostart/a.desktop", "/home/someone/Downloads/../.bashrc", "/etc/a"):
            refused({"op": "screenshot", "path": path}, "saved only in Downloads")
        assert call({"calls": [{"op": "download", "path": "/home/someone/Downloads/a.pdf"}]})[0] == '{"ok":true}'


def test_without_hermes_guards_nothing_is_opened_sent_or_saved(tmp_path, monkeypatch):
    for name in ("utils.url_safety", "agent.file_safety"):
        monkeypatch.setitem(sys.modules, name, None)
    (tmp_path / "a").touch()
    monkeypatch.setenv("PROTOCOLIS_UPLOAD_ROOT", str(tmp_path))
    refused({"op": "navigate", "url": "https://example.com/"}, "address")
    refused({"op": "upload", "path": str(tmp_path / "a")}, "file safety")
    refused({"op": "download", "path": str(tmp_path / "b")}, "file safety")


def test_an_engine_without_the_public_only_switch_is_refused():
    for version in ("apc 1.0.22", "apc 1.0.21", "apc 1.0.20", "apc 1.0.19", "apc 1.0.16", "apc 1.0.15", "apc 0.10.15.33", "", "nonsense"):
        refused({"op": "read"}, "1.0.23 or later", version=version)
    assert call({"calls": {"op": "read"}}, version="apc 1.1.0")[0] == '{"ok":true}'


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
    assert seen["argv"] == ["/bin/node", str(entry), "--session", "hermes-public-default", '{"op": "read"}']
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

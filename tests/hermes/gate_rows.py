#!/usr/bin/env python3
"""The plugin against Hermes' REAL plugin manager and approval gate (no model, no browser).

    HERMES_AGENT_DIR=/path/to/hermes-agent <the python Hermes runs with> tests/hermes/gate_rows.py

Each scene is a fresh Hermes process with its own empty HERMES_HOME and HOME, the plugin installed
and enabled there, and a stand-in `apc` on PATH. Hermes' own code loads the plugin, calls its
pre_tool_call hook, runs the approval gate and fires post_approval_response; a scripted "person"
answers the CLI prompt. Then the plugin's tool is called the way Hermes calls it after an approval.
Prints one line a row and exits 1 on the first row that does not hold.
"""
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent.parent
SITE = "https://shop.example"


def scene(name, config, env_extra):
    """Run this file again as one scene, in a home of its own."""
    root = Path(tempfile.mkdtemp(prefix=f"protocolis-gate-{name}-"))
    try:
        home, hermes_home, bin_dir = root / "home", root / "hermes", root / "bin"
        target = hermes_home / "plugins" / "protocolis"
        target.mkdir(parents=True)
        for item in ("__init__.py", "plugin.yaml"):
            shutil.copy(PLUGIN / item, target / item)
        shutil.copytree(PLUGIN / "skills", target / "skills")
        home.mkdir()
        bin_dir.mkdir()
        shutil.copy(HERE / "fake_apc.py", bin_dir / "apc")
        (bin_dir / "apc").chmod(0o755)
        (hermes_home / "config.yaml").write_text("plugins:\n  enabled:\n    - protocolis\n" + config, encoding="utf-8")
        (root / "state.json").write_text(json.dumps({"waiting": []}), encoding="utf-8")
        env = {"PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin", "HOME": str(home), "HERMES_HOME": str(hermes_home),
               "XDG_STATE_HOME": str(root / "xdg-state"), "TMPDIR": str(root), "LANG": "C.UTF-8",
               "HERMES_AGENT_DIR": os.environ["HERMES_AGENT_DIR"], "GATE_SCENE": name, "GATE_ROOT": str(root), **env_extra}
        done = subprocess.run([sys.executable, str(Path(__file__).resolve())], env=env, capture_output=True, text=True, timeout=300)
        sys.stdout.write(done.stdout)
        if done.returncode != 0:
            sys.stdout.write(f"SCENE {name} FAILED (exit {done.returncode})\n{done.stderr[-3000:]}\n")
        return done.returncode == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main_all():
    scenes = [("person", "", {"HERMES_INTERACTIVE": "1"}), ("yolo", "", {"HERMES_INTERACTIVE": "1", "HERMES_YOLO_MODE": "1"}),
              ("off", "approvals:\n  mode: \"off\"\n", {"HERMES_INTERACTIVE": "1"}), ("nobody", "", {})]
    results = [scene(*each) for each in scenes]
    print(f"{sum(results)} of {len(results)} scenes hold")
    sys.exit(0 if all(results) else 1)


# ---------------------------------------------------------------------------------------------- one scene
def row(holds, words):
    print(f"{'ok  ' if holds else 'FAIL'} [{os.environ['GATE_SCENE']}] {words}", flush=True)
    if not holds:
        sys.exit(1)


def main_scene():
    name, root = os.environ["GATE_SCENE"], Path(os.environ["GATE_ROOT"])
    sys.path.insert(0, os.environ["HERMES_AGENT_DIR"])
    from hermes_cli import plugins
    from tools.terminal_tool import set_approval_callback

    plugins.discover_plugins(force=True)
    manager = plugins.get_plugin_manager()
    loaded = {item["name"]: item for item in manager.list_plugins()}
    row("protocolis" in loaded and loaded["protocolis"].get("enabled"), f"Hermes loaded the plugin: {loaded.get('protocolis')}")
    hooks = getattr(manager, "_hooks", {})
    row(all(hooks.get(hook) for hook in ("pre_tool_call", "post_approval_response")), "both hooks are registered with Hermes")
    module = sys.modules[next(key for key, value in sys.modules.items() if getattr(value, "CARD_RULE", None) == "protocolis-card:"
                              and getattr(value, "TOOL", None) == "protocolis")]

    asked = []
    answers = []

    def person(command, description, **options):
        asked.append({"command": command, "description": description, **options})
        return answers.pop(0)

    set_approval_callback(person)

    def waiting(*rows):
        (root / "state.json").write_text(json.dumps({"waiting": [
            {"transferId": transfer, "site": SITE, "cards": [card], "expiresAt": "2026-12-23T02:00:00.000Z"} for transfer, card in rows]}), encoding="utf-8")

    def engine_log():
        try:
            return [json.loads(line) for line in (root / "apc.log").read_text(encoding="utf-8").splitlines()]
        except FileNotFoundError:
            return []

    def model_calls(transfer, extra=None):
        """One tool call of the model's, as Hermes handles it: hooks and gate first, the tool only if not blocked."""
        args = {"calls": [{"op": "brokerTransferComplete", "transferSession": "s-1", "transferId": transfer, **(extra or {})}]}
        blocked, _ = plugins._dispatch_pre_tool_call_hooks("protocolis", args, turn_id="turn", tool_call_id=f"call-{transfer}", session_id="sess")
        before = len(engine_log())
        result = None if blocked else json.loads(module.run_calls(args))
        return blocked, result, engine_log()[before:]

    def proof(transfer):
        token = (Path(os.environ["XDG_STATE_HOME"]) / "protocolis-hermes" / ".env").read_text().strip().split("=", 1)[1]
        return hmac.new(token.encode(), f"apc-card-approval/yes/v1\n{transfer}".encode(), hashlib.sha256).hexdigest()

    if name == "person":
        waiting(("t-once", "Blue Visa ••••"))
        answers.append("once")
        blocked, result, sent = model_calls("t-once")
        row(blocked is None and len(asked) == 1, "a held card: Hermes put one question to the person")
        row('saved card "Blue Visa ••••" on https://shop.example?' in asked[0]["description"], f"the question names the card and the site: {asked[0]['description']!r}")
        row(result == {"ok": True, "ran": 1} and sent[0]["operations"][0].get("relayApproved") == proof("t-once"), "after the yes the completing call carries the engine's proof for that transfer")
        row(sent[0]["card"]["APC_CARD_APPROVAL"] == "host" and sent[0]["card"]["APC_CARD_APPROVAL_TOKEN"] not in json.dumps(sent[0]["operations"]), "the session is started to hold cards; the secret is in no operation")

        waiting(("t-session", "Blue Visa ••••"), ("t-next", "Blue Visa ••••"), ("t-third", "Blue Visa ••••"))
        answers.append("session")
        blocked, result, sent = model_calls("t-session")
        row(blocked is None and len(asked) == 2 and sent[0]["operations"][0].get("relayApproved") == proof("t-session"), "a 'session' answer approves that purchase")
        answers.append("always")
        blocked, result, sent = model_calls("t-next")
        row(len(asked) == 3, "the next purchase is asked again although the person answered 'session' before")
        row(blocked is None and sent[0]["operations"][0].get("relayApproved") == proof("t-next"), "an 'always' answer approves that purchase")
        answers.append("deny")
        blocked, result, sent = model_calls("t-third")
        row(len(asked) == 4, "the purchase after an 'always' answer is asked again too")
        row(isinstance(blocked, str) and result is None and sent == [], f"a no blocks the call; the engine is sent nothing: {blocked!r}")
        blocked, result, sent = model_calls("t-third")
        row(len(asked) == 4 and isinstance(blocked, str) and "said no" in blocked and sent == [], "asked again by the model, the same purchase is refused without asking the person again")

        waiting(("t-silent", "Blue Visa ••••"))
        answers.append("timeout")
        blocked, result, sent = model_calls("t-silent")
        row(len(asked) == 5 and isinstance(blocked, str) and sent == [], f"no answer in time blocks the call: {blocked!r}")
        row("relayApproved" not in json.dumps(module.run_calls({"calls": [{"op": "brokerTransferComplete", "transferSession": "s-1", "transferId": "t-silent"}]})) and
            all("relayApproved" not in json.dumps(item["operations"]) for item in engine_log()[-1:] if item["operations"][0].get("transferId") == "t-silent"),
            "a completion that reaches the tool without a heard yes carries no proof")

        blocked, result, sent = model_calls("t-once", {"relayApproved": proof("t-once")})
        row(isinstance(blocked, str) and "not yours to give" in blocked and result is None and sent == [] and len(asked) == 5,
            "the model's own relayApproved is refused before anyone is asked, and nothing is sent")

        waiting()
        blocked, result, sent = model_calls("t-not-held")
        row(blocked is None and len(asked) == 5 and "relayApproved" not in sent[0]["operations"][0], "a transfer that does not wait for a person asks nobody and carries no proof")
    elif name in ("yolo", "off"):
        waiting(("t-1", "Blue Visa ••••"))
        blocked, result, sent = model_calls("t-1")
        row(blocked is None and asked == [], "Hermes approved the plugin's request without asking anyone")
        row(result is not None and result.get("ok") is False and "without asking a person" in result.get("error", "") and sent == [],
            f"the completing call is not run and the model is told why: {result}")
        blocked, result, sent = model_calls("t-1")
        row(asked == [] and result.get("ok") is False and sent == [], "a second try is the same: nothing is sent to the engine")
    elif name == "nobody":
        waiting(("t-1", "Blue Visa ••••"))
        blocked, result, sent = model_calls("t-1")
        row(isinstance(blocked, str) and "BLOCKED" in blocked and result is None and sent == [] and asked == [], f"with nobody to ask, Hermes blocks the call: {str(blocked)[:140]!r}")
    row(not (Path(os.environ["HOME"]) / ".local").exists(), "nothing was written under the home folder outside the plugin's state folder")


if __name__ == "__main__":
    if "HERMES_AGENT_DIR" not in os.environ:
        sys.exit("set HERMES_AGENT_DIR to a Hermes checkout and run this with the python Hermes runs with")
    main_scene() if os.environ.get("GATE_SCENE") else main_all()

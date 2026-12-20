"""Protocolis for Hermes: one tool that passes operations to the local Protocolis CLI (``apc``).

The engine does the browsing. This plugin starts ``apc`` with the operations the model chose and
returns the engine's reply unchanged. Hermes can install the engine alongside the plugin.
Tool calls never install it or accept terms.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOL = "protocolis"
PLUGIN_DIR = Path(__file__).resolve().parent
LOCAL_APC = PLUGIN_DIR / "node_modules" / "@protocolis" / "engine" / "src" / "apc.mjs"
INSTALL_HINT = (
    "Protocolis is missing. In the plugin directory, run npm ci and then npm run setup "
    "with Node.js 24 or later. Alternatively, install a global CLI with "
    "npm install -g @protocolis/engine and run apc --accept-terms followed by apc setup."
)
DEFAULT_TIMEOUT_S = 180
MAX_TIMEOUT_S = 600
MAX_CALLS = 12
MAX_REPLY_CHARS = 60_000
_LABEL = re.compile(r"[^A-Za-z0-9_-]+")

# Only forward paths and runtime settings used by Node, apc and its browser.
# Even the APC_ namespace can contain secrets, so each name is explicit.
_CLI_ENV = (
    "PATH", "HOME", "LANG", "TMPDIR",
    "APC_SETTINGS_ROOT", "APC_STATE_ROOT", "APC_KNOWLEDGE_ROOT",
    "APC_BROKER_STATE_ROOT", "APC_IDENTITY_STATE_ROOT", "CAMOUFOX_INSTALL_DIR",
)
if sys.platform == "linux":
    _CLI_ENV += (
        "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
        "XDG_SESSION_TYPE", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
    )
elif sys.platform == "win32":
    _CLI_ENV += (
        "SYSTEMROOT", "SYSTEMDRIVE", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "TEMP", "TMP",
    )

DESCRIPTION = (
    "Use a website through the Protocolis engine. It turns the live page into named operations and "
    "checks what each one changed, so a reply tells you what happened, not only what was attempted.\n"
    "Pass `calls`: operations run in order in one browser session; acts stop at the first ok:false.\n"
    'Start: {"op":"navigate","url":"...","task":"<the task, word for word>","then":"describe"}.\n'
    "Act by the page's own words, every step you can name in one call: fill {label,value}, "
    "check {phrase}, clickPhrase {phrase}, search {text}, refine {filters,sort}, submit, press {key}, scroll.\n"
    "Read: extract (records), find {text} (lines around words), read.\n"
    'End with the read that shows the answer, then {"op":"finish","text":["each value, as the page says it"]}.\n'
    "ok:true: it happened. ok:false: use `available` or `candidates` from the reply. Never repeat an "
    "uncertain act (timeout, unconfirmed): look first.\n"
    'Sign in with {"op":"signIn"}; never read or type a password. '
    '{"op":"help","topic":"OP"} explains an operation; the protocolis:browse skill has the full card.'
)

SCHEMA = {
    "name": TOOL,
    "description": DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "calls": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_CALLS,
                "items": {"type": "object", "properties": {"op": {"type": "string"}}, "required": ["op"]},
                "description": "Operations to run in order, each an object with an `op` and its arguments.",
            },
            "session": {
                "type": "string",
                "description": "Browser session label. Reuse one label to stay on the same page between calls. Default: hermes.",
            },
            "timeout_seconds": {
                "type": "integer",
                "description": f"Seconds to wait for the engine. Default {DEFAULT_TIMEOUT_S}, at most {MAX_TIMEOUT_S}.",
            },
        },
        "required": ["calls"],
    },
}


def _fail(message: str, **extra) -> str:
    return json.dumps({"ok": False, "error": message, **extra})


def _label(value) -> str:
    # Never starts with a dash, so the engine cannot read a label as one of its own options.
    label = re.sub(r"-{2,}", "-", _LABEL.sub("-", str(value or ""))).strip("-")[:40].strip("-")
    return label or "hermes"


def _timeout(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return max(5, min(seconds, MAX_TIMEOUT_S))


def run_calls(params: dict, *, which=shutil.which, run=subprocess.run) -> str:
    """Run ``apc --session LABEL '<json>' ...`` and return what the engine printed."""
    calls = params.get("calls")
    if isinstance(calls, dict):
        calls = [calls]
    if not isinstance(calls, list) or not calls:
        return _fail("`calls` must be a non-empty list of operations, each an object with an `op`.")
    if len(calls) > MAX_CALLS:
        return _fail(f"At most {MAX_CALLS} operations in one call.")
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("op"), str) or not call["op"]:
            return _fail("Every operation must be an object with a string `op`.", operation=call)

    # npm installs into the plugin directory, which is not on Hermes' PATH.
    # Launch the JS entry directly so Windows needs no shell or .cmd wrapper.
    use_local = LOCAL_APC.is_file()
    if use_local:
        node = which("node")
        if not node:
            return _fail("Protocolis requires Node.js 24 or later on the Hermes PATH. Restart Hermes after installing Node.js.")
        command = [node, str(LOCAL_APC)]
    else:
        apc = which("apc")
        if not apc:
            return _fail(INSTALL_HINT)
        command = [apc]

    # A fixed program and one JSON argument per operation, never a shell line.
    argv = [*command, "--session", _label(params.get("session")), *[json.dumps(c, ensure_ascii=False) for c in calls]]
    timeout = _timeout(params.get("timeout_seconds"))
    try:
        done = run(
            argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
            env={name: os.environ[name] for name in _CLI_ENV if name in os.environ},
        )
    except subprocess.TimeoutExpired:
        return _fail(
            f"The engine did not answer in {timeout} s. The last act is uncertain: look at the page "
            'with {"op":"describe"} before acting again.',
            uncertain=True,
        )
    except OSError as error:
        return _fail(f"Could not start apc: {error}")

    reply = (done.stdout or "").strip()
    if len(reply) > MAX_REPLY_CHARS:
        reply = reply[:MAX_REPLY_CHARS] + "\n[cut: ask for less with extract fields, find, or read limit]"
    if done.returncode != 0 and not reply:
        error = (done.stderr or "").strip()[-2000:]
        if use_local and "apc --accept-terms" in error:
            return _fail("The owner must review the Protocolis license and terms. "
                         "Run npm run setup in the Protocolis plugin directory in an interactive terminal.")
        return _fail(error or f"apc exited with status {done.returncode}.")
    return reply or _fail("The engine returned nothing.", stderr=(done.stderr or "").strip()[-2000:])


def register(ctx):
    def handle(params, **kwargs):
        del kwargs
        return run_calls(params if isinstance(params, dict) else {})

    ctx.register_tool(name=TOOL, toolset=TOOL, schema=SCHEMA, handler=handle, emoji="🧭")
    ctx.register_skill("browse", Path(__file__).parent / "skills" / "browse" / "SKILL.md")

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
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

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
UPLOAD_ROOT_ENV = "PROTOCOLIS_UPLOAD_ROOT"
# The first engine that can hold a whole browser session to public addresses.
MIN_ENGINE = (1, 0, 16)
# Sessions this plugin starts have names of their own, so it never joins one that was opened
# from a terminal without the public-only switch.
SESSION_PREFIX = "hermes-public-"
_URL_KEYS = {"url", "startUrl"}
_FILE_KEYS = {"path", "paths", "keyFile"}
_WRITES_A_FILE = {"download", "screenshot", "image", "readDocument"}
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
    'Uploads require the owner-configured PROTOCOLIS_UPLOAD_ROOT folder; ask the owner before uploading. '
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
                "description": "Browser session label. Reuse one label to stay on the same page between calls. Default: default.",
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
    label = re.sub(r"-{2,}", "-", _LABEL.sub("-", str(value or ""))).strip("-")[:26].strip("-")
    return SESSION_PREFIX + (label or "default")


def _timeout(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return max(5, min(seconds, MAX_TIMEOUT_S))


def _hermes_is_safe_url(url: str) -> bool:
    """Hermes' SSRF check. Without it nothing is opened."""
    try:
        from utils.url_safety import is_safe_url
        return is_safe_url(url) is True
    except Exception:
        return False


def _hermes_read_guard(path: str) -> None:
    """Hermes' guard for credential and other sensitive files; raises when it refuses or is missing."""
    from agent.file_safety import raise_if_read_blocked
    raise_if_read_blocked(path)


def _hermes_write_refused(path: str) -> bool:
    """Hermes' guard for protected write targets. Without it nothing is saved."""
    try:
        from agent.file_safety import is_write_denied
        return bool(is_write_denied(path))
    except Exception:
        return True


def _contains_file_scheme(url: str) -> bool:
    """Catch file URLs hidden behind browser wrapper schemes such as jar: and view-source:."""
    current = str(url).strip()
    for _ in range(4):
        try:
            parsed = urlsplit(current)
        except ValueError:
            return True
        scheme = parsed.scheme.lower()
        if scheme == "file":
            return True
        if scheme not in {"jar", "view-source"}:
            return False
        current = current[len(scheme) + 1:].strip()
    return True


def _upload_root() -> Path:
    """The folder the owner opened for uploads, or ValueError saying what is missing."""
    configured = os.environ.get(UPLOAD_ROOT_ENV, "").strip()
    if not configured:
        raise ValueError(f"upload is disabled until the owner configures an absolute {UPLOAD_ROOT_ENV} folder; "
                         "ask the owner before uploading a file.")
    root = Path(os.path.expanduser(configured))
    if not root.is_absolute():
        raise ValueError(f"{UPLOAD_ROOT_ENV} must be an absolute folder.")
    root = root.resolve()
    if Path.home().resolve().is_relative_to(root):
        raise ValueError(f"{UPLOAD_ROOT_ENV} must be a folder set aside for uploads, not the home folder or one above it.")
    return root


def _checked_upload(value) -> str:
    """The real path of a file the model may send, or ValueError."""
    root = _upload_root()
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("file paths must be absolute.")
    target = Path(value).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"the file is outside {UPLOAD_ROOT_ENV}.")
    try:
        _hermes_read_guard(str(target))
    except Exception:
        raise ValueError("the file was refused by Hermes file safety.") from None
    return str(target)


def _checked_output(value) -> str:
    """The real path of a file the engine may write, or ValueError."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("file paths must be absolute.")
    target = Path(value).resolve()
    folders = [Path(tempfile.gettempdir()).resolve(), (Path.home() / "Downloads").resolve()]
    if os.environ.get(UPLOAD_ROOT_ENV, "").strip():
        folders.append(_upload_root())
    if not any(target.is_relative_to(folder) for folder in folders):
        raise ValueError(f"files are saved only in Downloads, the temporary folder or {UPLOAD_ROOT_ENV}.")
    if _hermes_write_refused(str(target)):
        raise ValueError("saving to that path was refused by Hermes file safety.")
    return str(target)


def _checked_url(value, op: str) -> None:
    if not isinstance(value, str):
        raise ValueError("addresses must be text.")
    url = value.strip()
    if op == "navigate" and url in {"back", "forward"}:
        return
    # Other operations take an address relative to the open page; the engine's public-only
    # switch judges where that leads, as it does for redirects and page scripts.
    if op != "navigate" and not urlsplit(url).scheme and not url.startswith(("//", "\\")):
        return
    if _contains_file_scheme(url) or not _hermes_is_safe_url(url):
        raise ValueError("the address was refused by Hermes URL safety.")


def _checked(value, op: str):
    """A copy of an operation with every address and file path in it checked, at any depth and
    under any operation, because more than one engine operation can open a page or send a file.
    A file path is replaced by the real path that was checked."""
    if isinstance(value, list):
        return [_checked(item, op) for item in value]
    if not isinstance(value, dict):
        return value
    file_check = _checked_output if op in _WRITES_A_FILE else _checked_upload
    result = {}
    for key, item in value.items():
        if key in _URL_KEYS:
            _checked_url(item, op)
        elif key in _FILE_KEYS and item is not None:
            item = [file_check(entry) for entry in item] if isinstance(item, list) else file_check(item)
        else:
            item = _checked(item, op)
        result[key] = item
    return result


def _too_old(command: list[str], run) -> str | None:
    """An engine from PATH must know the public-only switch: an older one would ignore it."""
    try:
        done = run([*command, "--version"], capture_output=True, text=True, timeout=30,
                   stdin=subprocess.DEVNULL, env=_child_env())
        found = re.search(r"\b(\d+)\.(\d+)\.(\d+)", done.stdout or "")
    except (OSError, subprocess.SubprocessError):
        found = None
    if found and tuple(map(int, found.groups())) >= MIN_ENGINE:
        return None
    return (f"The apc on PATH is {found.group(0) if found else 'of an unknown version'}; this plugin needs "
            f"{'.'.join(map(str, MIN_ENGINE))} or later. Run npm ci in the plugin directory, or update the global engine.")


def _child_env() -> dict[str, str]:
    return {**{name: os.environ[name] for name in _CLI_ENV if name in os.environ}, "APC_DESTINATIONS_PUBLIC_ONLY": "1"}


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
    checked = []
    for index, call in enumerate(calls):
        try:
            checked.append(_checked(call, call["op"]))
        except (ValueError, OSError, RuntimeError) as error:
            reason = str(error) if type(error) is ValueError else "a file path or address in it is not usable."
            return _fail(f"Operation {index + 1} ({call['op'][:40]}) was not run: {reason}")
    calls = checked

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
        problem = _too_old(command, run)
        if problem:
            return _fail(problem)

    # A fixed program and one JSON argument per operation, never a shell line.
    argv = [*command, "--session", _label(params.get("session")), *[json.dumps(c, ensure_ascii=False) for c in calls]]
    timeout = _timeout(params.get("timeout_seconds"))
    try:
        done = run(
            argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
            env=_child_env(),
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

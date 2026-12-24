"""Protocolis for Hermes: one tool that passes operations to the local Protocolis CLI (``apc``).

The engine does the browsing. This plugin starts ``apc`` with the operations the model chose and
returns the engine's reply unchanged. Hermes can install the engine alongside the plugin.
Tool calls never install it or accept terms.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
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
# The first engine that can also be started with its lookups to outside services off.
MIN_ENGINE = (1, 0, 21)
# Sessions this plugin starts have names of their own, so it never joins one that was opened
# from a terminal without the public-only switch.
SESSION_PREFIX = "hermes-public-"
_URL_KEYS = {"url", "startUrl"}
_FILE_KEYS = {"path", "paths", "keyFile"}
_WRITES_A_FILE = {"download", "screenshot", "image", "readDocument"}
_LABEL = re.compile(r"[^A-Za-z0-9_-]+")
# A saved card is used only after the person says yes in the chat. The engine holds every card fill in a
# session started with this switch and a secret; only a proof made from the secret ends the hold.
CARD_SWITCH_ENV, CARD_TOKEN_ENV = "APC_CARD_APPROVAL", "APC_CARD_APPROVAL_TOKEN"
CARD_RULE = "protocolis-card:"  # then the transfer's id: a rule of its own for every purchase
_HERMES_RULE = "plugin_rule:" + CARD_RULE  # how Hermes names that rule to its approval observers
_COMPLETE = "brokerTransferComplete"
_APPROVAL_KEYS = ("relayApproved", "approved", "pin")  # the approval factor: never the model's to give
_TOKEN = re.compile(r"[a-f0-9]{64}")
_TOKEN_LINE = re.compile(CARD_TOKEN_ENV + r"=([a-f0-9]{64})\n?")
_ASK_MEMORY_S = 900  # a question outlives the engine's six-minute hold and its delivery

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
    "A saved card waits for your user: when a fill answers broker_relay_required, call brokerTransferComplete "
    "with its transferSession and transferId, and they are asked yes or no in the chat. "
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


def _state_dir() -> Path:
    """Where the plugin keeps the one thing it stores: per person, not per Hermes profile, because
    every Hermes process of a person shares the engine's browser sessions."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "protocolis-hermes"


_token_lock = threading.Lock()
_memory_token: str | None = None


def _card_token() -> str:
    """The secret the engine checks before a held card is filled. One per person, so two Hermes
    processes can use the same browser session. It is kept in a file named `.env`, which Hermes' own
    file tools refuse to read or write, with access for this user only. It goes to the engine in its
    environment and never into an operation, a reply or a log. If no file can be kept, the secret
    lasts as long as this Hermes process.

    What it does not do: a model that also has a terminal runs as this user. It can read this file,
    or run apc itself without the plugin's switch. The secret keeps the approval out of what the
    model can do THROUGH THIS TOOL; it is no wall against code running as the same user."""
    global _memory_token
    path = _state_dir() / ".env"
    with _token_lock:
        for attempt in range(4):
            try:
                found = _TOKEN_LINE.fullmatch(path.read_bytes().decode("utf-8", "replace"))
                if found:
                    return found.group(1)
                if attempt < 2:  # another process may be writing it right now
                    time.sleep(0.05)
                    continue
            except FileNotFoundError:
                pass
            except OSError:
                break
            token = secrets.token_hex(32)
            line = f"{CARD_TOKEN_ENV}={token}\n".encode()
            try:
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if attempt < 2:
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                else:  # what is there is not a secret: replace it whole
                    fd = os.open(path.with_name(f".env.{os.getpid()}"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(fd, line)
                finally:
                    os.close(fd)
                if attempt >= 2:
                    os.replace(path.with_name(f".env.{os.getpid()}"), path)
                return token
            except FileExistsError:
                continue  # another process made it first: read theirs
            except OSError:
                break
        if _memory_token is None:
            _memory_token = secrets.token_hex(32)
        return _memory_token


def _card_proof(token: str, transfer_id: str) -> str:
    """What the engine accepts for ONE held transfer, and only from the holder of the secret."""
    return hmac.new(token.encode(), f"apc-card-approval/yes/v1\n{transfer_id}".encode(), hashlib.sha256).hexdigest()


def _child_env(card_host: bool = True) -> dict[str, str]:
    env = {**{name: os.environ[name] for name in _CLI_ENV if name in os.environ},
           "APC_DESTINATIONS_PUBLIC_ONLY": "1", "APC_ENTRY_HINTS_OUTSIDE_LOOKUPS": "off",
           "APC_AGENT_NAME": "Hermes"}  # the name the engine's History shows beside each action
    if card_host:
        # With these the engine holds every saved-card fill of the session, and refuses to send a
        # command to a session that was started without them.
        env[CARD_SWITCH_ENV], env[CARD_TOKEN_ENV] = "host", _card_token()
    return env


def _too_old(command: list[str], run) -> str | None:
    """An engine from PATH must know the plugin's switches: an older one would ignore them."""
    try:
        done = run([*command, "--version"], capture_output=True, text=True, timeout=30,
                   stdin=subprocess.DEVNULL, env=_child_env(card_host=False))
        found = re.search(r"\b(\d+)\.(\d+)\.(\d+)", done.stdout or "")
    except (OSError, subprocess.SubprocessError):
        found = None
    if found and tuple(map(int, found.groups())) >= MIN_ENGINE:
        return None
    return (f"The apc on PATH is {found.group(0) if found else 'of an unknown version'}; this plugin needs "
            f"{'.'.join(map(str, MIN_ENGINE))} or later. Run npm ci in the plugin directory, or update the global engine.")


def _engine(which, run) -> tuple[list[str] | None, bool, str | None]:
    """The engine's command, whether it is the plugin's own copy, and what is wrong when there is none."""
    # npm installs into the plugin directory, which is not on Hermes' PATH.
    # Launch the JS entry directly so Windows needs no shell or .cmd wrapper.
    if LOCAL_APC.is_file():
        node = which("node")
        if not node:
            return None, True, "Protocolis requires Node.js 24 or later on the Hermes PATH. Restart Hermes after installing Node.js."
        return [node, str(LOCAL_APC)], True, None
    apc = which("apc")
    if not apc:
        return None, False, INSTALL_HINT
    return [apc], False, _too_old([apc], run)


# ---------------------------------------------------------------------------------------------
# A saved card is used only after the person says yes in Hermes' own approval prompt.
#
# The engine holds the fill (the model sees broker_relay_required and a transfer id). When the model
# completes that transfer, `before_call` asks the engine what waits and returns Hermes' approval
# request, under a rule that carries the transfer's id. `after_answer` hears the person's answer
# from Hermes. Only for a yes heard there does `run_calls` add the proof the engine checks.
# Where Hermes lets the call through without asking anyone (approvals off, YOLO, an unattended run
# set to approve) no yes is heard, the proof is not made, and nothing is filled.
# All of this binds what goes through this tool. A model with a terminal on the same machine can run
# the engine without the plugin; Hermes' approval of terminal commands is what stands there.

_NOT_YOURS = ("Nothing was run: `{factor}` is not yours to give. Only your user approves a saved card, in the chat; "
              "call brokerTransferComplete with the transferSession and transferId alone.")
_asks_lock = threading.Lock()
_asks: dict[str, dict] = {}  # transfer id -> {"answer": None | "yes" | "no" | "used", "at": seconds}


def _complete_ids(calls) -> list[str]:
    """The transfers the model's operations would complete, each once, in order."""
    found: list[str] = []
    for call in calls if isinstance(calls, list) else [calls]:
        if (isinstance(call, dict) and call.get("op") == _COMPLETE and call.get("cancel") is not True
                and isinstance(call.get("transferId"), str) and call["transferId"] not in found):
            found.append(call["transferId"])
    return found


def _approval_factor(value) -> str | None:
    """The key by which an operation tries to carry the approval itself, at any depth, or None."""
    if isinstance(value, list):
        return next((key for key in map(_approval_factor, value) if key), None)
    if not isinstance(value, dict):
        return None
    if "relayApproved" in value:
        return "relayApproved"
    if value.get("op") == _COMPLETE:
        for key in _APPROVAL_KEYS:
            if key in value:
                return key
    return next((key for key in map(_approval_factor, value.values()) if key), None)


def _plain(value, limit: int = 120) -> str:
    """Engine words for a prompt: one line, nothing that hides or reorders text."""
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in str(value))
    return " ".join(text.split())[:limit]


def _waiting_cards(label: str, *, which=None, run=None) -> dict[str, dict]:
    """What the engine holds for this plugin's question in that session, by transfer id. Asked of the
    engine itself by a command of the plugin's own (never read from a reply the model saw). Empty when
    the engine cannot be asked or the session is not this plugin's."""
    which, run = which or shutil.which, run or subprocess.run
    command, _, problem = _engine(which, run)
    if problem or not command:
        return {}
    try:
        done = run([*command, "--session", label, json.dumps({"op": "ping"})], capture_output=True, text=True,
                   timeout=20, stdin=subprocess.DEVNULL, env=_child_env())
        said = json.loads((done.stdout or "").strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    approval = said.get("cardApproval") if isinstance(said, dict) and said.get("ok") is True else None
    rows = approval.get("waiting") if isinstance(approval, dict) and approval.get("by") == "host" else None
    waiting = {}
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, dict) and isinstance(row.get("transferId"), str) and isinstance(row.get("site"), str)
                and isinstance(row.get("cards"), list) and row["cards"]):
            waiting[row["transferId"]] = row
    return waiting


def _question(row: dict) -> str:
    cards = [_plain(card, 64) for card in row["cards"][:4] if isinstance(card, str)]
    # The engine already left every digit out of a card's title; a digit here would be a fault.
    cards = [re.sub(r"\d", "•", card) for card in cards if card] or ["a saved card"]
    named = " and ".join(f'"{card}"' for card in cards)
    frames = [_plain(frame) for frame in row.get("frames", []) if isinstance(frame, str)][:4]
    inside = f" Its boxes are in a frame from {', '.join(frames)}." if frames else ""
    return (f"Use the saved card {named} on {_plain(row['site'])}?{inside} Protocolis fills it into the page only "
            "if you say yes. Any yes covers this one purchase, also if you choose session or always.")


def before_call(tool_name: str = "", args=None, **_ignored):
    """Hermes `pre_tool_call`: ask the person before a held saved-card fill is completed."""
    if tool_name != TOOL or not isinstance(args, dict):
        return None
    factor = _approval_factor(args.get("calls"))
    if factor:  # refused here, before anyone is asked about a call that will not run
        return {"action": "block", "message": _NOT_YOURS.format(factor=factor)}
    ids = _complete_ids(args.get("calls"))
    if not ids:
        return None
    waiting = _waiting_cards(_label(args.get("session")))
    held = [transfer for transfer in ids if transfer in waiting]
    if not held:
        return None  # nothing of these waits for a person here: the engine answers the call itself
    if len(held) > 1:
        return {"action": "block", "message": "Nothing was run. Complete one waiting saved-card transfer per call, "
                                             "so your user is asked about one purchase at a time."}
    transfer = held[0]
    now = time.monotonic()
    with _asks_lock:
        for old in [key for key, ask in _asks.items() if now - ask["at"] > _ASK_MEMORY_S]:
            del _asks[old]
        ask = _asks.get(transfer)
        if ask and ask["answer"] == "no":
            return {"action": "block", "message": "Nothing was filled. Your user said no to using this saved card "
                                                 "here. Do not ask again for this transfer; tell them what you need."}
        if ask and ask["answer"] == "yes":
            return None  # their yes for this transfer was heard and not used yet
        _asks[transfer] = {"answer": None, "at": now}
    return {"action": "approve", "message": _question(waiting[transfer]), "rule_key": CARD_RULE + transfer}


def _is_consent(choice) -> bool:
    """The three answers Hermes documents as a yes. Anything else is not one."""
    return isinstance(choice, str) and choice.strip().lower() in {"once", "session", "always"}


def after_answer(pattern_key: str = "", choice=None, decided_by=None, **_ignored):
    """Hermes `post_approval_response`: hear the person's answer to this plugin's own question.
    An answer a model gave (Hermes' smart approvals name who decided) is not a person's."""
    if not isinstance(pattern_key, str) or not pattern_key.startswith(_HERMES_RULE):
        return None
    transfer = pattern_key[len(_HERMES_RULE):]
    with _asks_lock:
        ask = _asks.get(transfer)
        if ask is None or ask["answer"] is not None:
            return None  # only an open question of this plugin's can be answered, and once
        if decided_by not in (None, "", "user", "human"):
            return None
        if _is_consent(choice):
            ask["answer"] = "yes"
        elif isinstance(choice, str) and choice.strip().lower() == "deny":
            ask["answer"] = "no"
    return None


def _with_card_proofs(calls: list[dict]) -> tuple[list[dict], str | None]:
    """The operations with the proof added where the person's yes was heard, or why nothing runs."""
    out = []
    for call in calls:
        transfer = call.get("transferId") if call.get("op") == _COMPLETE and call.get("cancel") is not True else None
        if isinstance(transfer, str):
            with _asks_lock:
                ask = _asks.get(transfer)
                answer = ask["answer"] if ask else "unasked"
                if answer == "yes":
                    ask["answer"] = "used"
            if answer == "yes":
                call = {**call, "relayApproved": _card_proof(_card_token(), transfer)}
            elif answer == "no":
                return [], "Nothing was filled. Your user said no to using this saved card here."
            elif answer is None:
                return [], ("Nothing was filled. Hermes let this call through without asking a person (approvals are off, "
                            "YOLO is on, or this run is unattended), and a saved card is used only after a person says yes "
                            "in the chat. Tell your user; do not retry and do not look for another way to enter the card.")
        out.append(call)
    return out, None


def _refusal_code(done) -> str | None:
    """The engine's own reason when it sent nothing (its last line on stderr)."""
    for line in reversed((getattr(done, "stderr", "") or "").strip().splitlines()):
        try:
            said = json.loads(line)
        except ValueError:
            continue
        return said.get("reasonCode") if isinstance(said, dict) else None
    return None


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
    factor = _approval_factor(calls)
    if factor:
        return _fail(_NOT_YOURS.format(factor=factor))
    checked = []
    for index, call in enumerate(calls):
        try:
            checked.append(_checked(call, call["op"]))
        except (ValueError, OSError, RuntimeError) as error:
            reason = str(error) if type(error) is ValueError else "a file path or address in it is not usable."
            return _fail(f"Operation {index + 1} ({call['op'][:40]}) was not run: {reason}")
    calls, problem = _with_card_proofs(checked)
    if problem:
        return _fail(problem)

    command, use_local, problem = _engine(which, run)
    if problem or not command:
        return _fail(problem or INSTALL_HINT)

    # A fixed program and one JSON argument per operation, never a shell line.
    label = _label(params.get("session"))
    argv = [*command, "--session", label, *[json.dumps(c, ensure_ascii=False) for c in calls]]
    timeout = _timeout(params.get("timeout_seconds"))
    try:
        done = run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=_child_env())
        if done.returncode != 0 and _refusal_code(done) == "card_approval_mismatch":
            # The session under this name was not started by this plugin's switch and secret (an older
            # plugin's, or one opened by hand): the engine sent it nothing. Close it and start our own.
            run([*command, "--session", label, json.dumps({"op": "close"})], capture_output=True, text=True,
                timeout=60, stdin=subprocess.DEVNULL, env=_child_env(card_host=False))
            done = run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=_child_env())
            if done.returncode != 0 and _refusal_code(done) == "card_approval_mismatch":
                return _fail("Nothing was run. The browser session under this name could not be restarted as one that "
                             "asks your user before a saved card is used. Use another session name, or ask your user to "
                             "close it (apc sessions).")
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
    ctx.register_hook("pre_tool_call", before_call)
    ctx.register_hook("post_approval_response", after_answer)

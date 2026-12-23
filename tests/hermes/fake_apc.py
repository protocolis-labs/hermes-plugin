#!/usr/bin/env python3
"""A stand-in for the apc command, for the rows that run Hermes' real approval gate: it says its
version, answers the plugin's ping with what "waits", and writes every other invocation down."""
import json
import os
import sys
from pathlib import Path

# The plugin hands its engine a short list of environment names, so this finds its files by its own place.
ROOT = Path(__file__).resolve().parent.parent
state = json.loads((ROOT / "state.json").read_text(encoding="utf-8"))
argv = sys.argv[1:]
if argv == ["--version"]:
    print("apc 1.0.17")
    sys.exit(0)
operations = [json.loads(arg) for arg in argv[2:]]
record = {"session": argv[1], "operations": operations,
          "card": {name: os.environ.get(name) for name in ("APC_CARD_APPROVAL", "APC_CARD_APPROVAL_TOKEN")}}
if operations == [{"op": "ping"}]:
    print(json.dumps({"ok": True, "cardApproval": {"by": "host", "key": "k", "waiting": state["waiting"]}}))
    sys.exit(0)
with open(ROOT / "apc.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\n")
print(json.dumps({"ok": True, "ran": len(operations)}))

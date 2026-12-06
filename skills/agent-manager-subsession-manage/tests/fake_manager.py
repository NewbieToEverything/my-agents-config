#!/usr/bin/env python3
"""Tiny fake agent-manager CLI used by the unit tests."""
import json
import os
import sys
from pathlib import Path

state_path = Path(os.environ["FAKE_MANAGER_STATE"])
calls_path = Path(os.environ["FAKE_MANAGER_CALLS"])
state = json.loads(state_path.read_text())
command = sys.argv[1] if len(sys.argv) > 1 else ""

if command == "sessions":
    print(json.dumps(state["sessions"]))
    raise SystemExit(0)

if command in {"kill", "archive"}:
    session_id = sys.argv[2]
    with calls_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"command": command, "session": session_id}) + "\n")
    row = next((item for item in state["sessions"] if item["id"] == session_id), None)
    if row is None:
        print(json.dumps({"ok": False, "error": "unknown"}))
        raise SystemExit(2)
    if command == "kill":
        row["running"] = False
        row["status"] = "dead"
    else:
        row["archived"] = True
    state_path.write_text(json.dumps(state))
    print(json.dumps(row))
    raise SystemExit(0)

print(json.dumps({"ok": False, "error": "unsupported"}))
raise SystemExit(2)

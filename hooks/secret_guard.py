#!/usr/bin/env python3
"""PreToolUse guard for the Read and Grep tools: asks before reading a known credential file
(see secret_rules.py). Bash commands are covered by iac_guard.py, which uses the same rules.

Set GLUEOPS_SECRET_GUARD=off to turn it off.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secret_rules  # noqa: E402


def main():
    if os.environ.get("GLUEOPS_SECRET_GUARD", "").lower() == "off":
        return 0
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    tool = payload.get("tool_name")
    ti = payload.get("tool_input") or {}
    if tool == "Read":
        path = ti.get("file_path")
    elif tool == "Grep":
        path = ti.get("path")
    else:
        return 0
    what = secret_rules.secret_path(path or "")
    if not what:
        return 0
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": (
                f"GlueOps secret guard: {path} holds {what}. Its content would go into the conversation. "
                "Approve only if reading it is necessary; prefer checking key names or shape (e.g. jq 'keys')."
            ),
        }
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())

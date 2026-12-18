from __future__ import annotations

import json
import re
import sys

import local

GATEWAY_PORTS = {str(local.GATEWAY_PORT), str(local.read_json(local.GATEWAY_FILE).get("port", local.GATEWAY_PORT))}
RULES = [
    (re.compile(re.escape(str(local.STATE.parent))), "collab's local state"),
    (re.compile(r"\.local/state/collab\b|local-token"), "collab's local state"),
    (re.compile(rf"(?:127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0):(?:{'|'.join(sorted(GATEWAY_PORTS))})\b"),
     "the collab gateway"),
    (re.compile(r"collab-invite:"), "a collab invite link"),
    (re.compile(local.SHORT_INVITE.pattern.removesuffix("/?") + r"(?![\w-])"), "a collab invite link"),
    (re.compile(r"\bsecret-tool\b|\bkwallet-query\b|\bsecurity\s+(?:find|dump|export)-|\bcmdkey\b|"
                r"Get-StoredCredential|\bkeyring\s+(?:get|del)\b|keyring\.get_password"), "the OS keychain"),
]
COMMAND_RULES = [
    # collab and collab-lite: commands that make invite links (invite, task new), sign in, or change the team
    (re.compile(r"(?:^|[\s;&|(`])(?:\S*/)?collab(?:-lite)?(?:\s+--profile\s+\S+)?\s+"
                r"(?:invite|join|remove|team|login|logout|ui|setup|admin|leave|account|task|name)\b"),
     "a collab team command"),
]


TOUCH_FIELDS = ("command", "file_path", "path", "notebook_path", "pattern", "glob", "url")


def main() -> None:
    event = json.load(sys.stdin)
    tool_input = event.get("tool_input") or {}
    touched = [tool_input[k] for k in TOUCH_FIELDS if isinstance(tool_input.get(k), str)]
    text = "\n".join(touched)
    command = tool_input.get("command", "") if isinstance(tool_input.get("command"), str) else ""
    found = [what for pattern, what in RULES if pattern.search(text)]
    found += [what for pattern, what in COMMAND_RULES if pattern.search(command)]
    if found:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"collab: agents may not use {found[0]}. Ask the developer to do this in their "
                                        "own terminal or the collab UI.",
        }}))


if __name__ == "__main__":
    main()

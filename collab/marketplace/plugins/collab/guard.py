"""Collab guard hook: Claude agents must not reach collab's secrets or change the team.

Claude Code runs it before every tool call (PreToolUse) in every session where the collab plugin is installed. It
checks what a call touches (the files and folders it opens, the URLs it fetches, the shell command it runs), not text
it writes into a file, so docs and code that mention these things can still be edited. It refuses calls that touch:
- collab's local state (the gateway's local token, settings, sync state) or the gateway's address,
- invite links (they carry the team key's secret),
- the collab commands that sign in, change teams or open the UI,
- the OS keychain's command line tools, where collab's keys are kept.
So an agent misled by text it read (prompt injection) cannot create an invite for an attacker, remove members, change
admins, leave or delete a team or the account, or read the keys. The developer runs these commands in their own terminal or the UI.
"""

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
    (re.compile(r"\bsecret-tool\b|\bkwallet-query\b|\bsecurity\s+(?:find|dump|export)-|\bcmdkey\b|"
                r"Get-StoredCredential|\bkeyring\s+(?:get|del)\b|keyring\.get_password"), "the OS keychain"),
]
# Only in shell commands: documents may mention these commands.
COMMAND_RULES = [
    (re.compile(r"(?:^|[\s;&|(`])(?:\S*/)?collab(?:\s+--profile\s+\S+)?\s+"
                r"(?:invite|join|remove|team|login|logout|ui|setup|admin|leave|account)\b"), "a collab team command"),
]


# The fields of a tool call that name what it touches; file contents (content, new_string, old_string) are left out.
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

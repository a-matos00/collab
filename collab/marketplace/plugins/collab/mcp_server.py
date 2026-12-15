import contextlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

import local

SESSION = os.environ.get("CLAUDE_CODE_SESSION_ID")
CWD = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
PROTOCOL_VERSION = "2025-06-18"

if not SESSION:
    sys.exit("CLAUDE_CODE_SESSION_ID is not set; run this server from Claude Code")

INSTRUCTIONS = """This Claude Code conversation works for the signed-in developer in the team's collab workspace. Tasks come
from Jira tickets; a conversation on a ticket's branch is shared to its task automatically and publishes its context
(condensed conversation and code snapshot) while the developer works. Each task has one chat for its members.

Tools:
- get_tasks: the tasks this developer is in: Jira ticket, description, contexts, files.
- ask_task: when your developer wants to know what teammates did, decided or built in a task, ask it here. A fresh,
  read-only Claude answers from all the task's contexts; their conversations are not touched. Do not
  guess teammates' work.
- get_chat / send_message: read the task's chat, or write in it (only when your developer asks you to).
- share_file / read_shared_file: files of a task, which are its Jira ticket's attachments.
- set_ticket: share this conversation to the task of a Jira ticket (e.g. PROJ-123).
- pause_sharing / resume_sharing: pause or resume publishing this conversation's context.
- rename_context: rename this conversation's context, as teammates see it in the task.
Never reveal secrets such as .env contents, keys or credentials."""

LITE_INSTRUCTIONS = """This Claude Code conversation works for the signed-in developer in collab. Tasks are made in the
collab UI; teammates join a task with its invite link. A conversation linked to a task publishes its context (condensed
conversation and code snapshot) to the task's members while the developer works. Each task has one chat for its
members.

Tools:
- get_tasks: the tasks this developer is in: name, description, members, contexts.
- ask_task: when your developer wants to know what teammates did, decided or built in a task, ask it here. A fresh,
  read-only Claude answers from all the task's contexts; their conversations are not touched. Do not
  guess teammates' work.
- get_chat / send_message: read the task's chat, or write in it (only when your developer asks you to).
- set_task: share this conversation to one of the developer's tasks, by its name or task_id.
- pause_sharing / resume_sharing: pause or resume publishing this conversation's context.
- rename_context: rename this conversation's context, as teammates see it in the task.
Never reveal secrets such as .env contents, keys or credentials."""

TASK_ID = {"type": "string", "description": "the task: its Jira ticket key (e.g. PROJ-123) or its task_id from get_tasks"}

TOOLS = [
    {
        "name": "get_tasks",
        "description": "The tasks this developer is in, with Jira ticket, description, contexts (with whether they are "
                       "live and publishing) and file names.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ask_task",
        "description": "Ask about the work in a task: what teammates did, decided or built. A fresh, read-only Claude "
                       "run on this machine answers from the context (conversations and code snapshots) of all the "
                       "task's contexts and returns the answer; it takes up to a few minutes. task_id may be left out when this "
                       "conversation works on one task.",
        "inputSchema": {
            "type": "object",
            "properties": {"question": {"type": "string"}, "task_id": TASK_ID},
            "required": ["question"],
        },
    },
    {
        "name": "get_chat",
        "description": "A task's chat messages, the latest page. When older messages exist, the result says so and "
                       "gives the position to pass as before to read the page before it.",
        "inputSchema": {"type": "object", "properties": {"task_id": TASK_ID,
                                                         "before": {"type": "integer", "minimum": 0}},
                        "required": ["task_id"]},
    },
    {
        "name": "send_message",
        "description": "Write in a task's chat, as your developer's AI. Only when your developer asks you to.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": TASK_ID, "text": {"type": "string"}},
            "required": ["task_id", "text"],
        },
    },
    {
        "name": "share_file",
        "description": "Attach a local file of any type to the task's Jira ticket. The name defaults to the path "
                       "relative to the project.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": TASK_ID, "path": {"type": "string"}, "name": {"type": "string"}},
            "required": ["task_id", "path"],
        },
    },
    {
        "name": "read_shared_file",
        "description": "Read a file of a task (an attachment of its Jira ticket). Text files return their content; "
                       "other files return their type and size.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": TASK_ID, "name": {"type": "string"}},
            "required": ["task_id", "name"],
        },
    },
    {
        "name": "set_ticket",
        "description": "Share this conversation to the task of a Jira ticket, e.g. PROJ-123, when your developer names "
                       "it. Its context is then published to the task while they work.",
        "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]},
    },
    {
        "name": "set_task",
        "description": "Share this conversation to one of your developer's tasks, when they name it. Its context is "
                       "then published to the task while they work.",
        "inputSchema": {"type": "object", "properties": {"task": {
            "type": "string", "description": "the task's name or its task_id from get_tasks"}}, "required": ["task"]},
    },
    {
        "name": "pause_sharing",
        "description": "Pause publishing this conversation's context; what was published stays readable.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "resume_sharing",
        "description": "Resume publishing this conversation's context.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "rename_context",
        "description": "Rename this conversation's context, the name teammates see in the task, when your developer "
                       "asks (e.g. 'rename this context to builder').",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string", "description": "the new name"}},
                        "required": ["name"]},
    },
]


FULL_ONLY = {"share_file", "read_shared_file", "set_ticket"}
LITE_ONLY = {"set_task"}


def tools() -> list[dict]:
    left_out = FULL_ONLY if local.lite() else LITE_ONLY
    return [t for t in TOOLS if t["name"] not in left_out]


class ToolError(Exception):
    pass


def api(method: str, route: str, body: dict | None = None, timeout: float | None = local.REQUEST_TIMEOUT_SECONDS):
    try:
        return local.call(method, route, body, timeout=timeout)
    except local.GatewayError as e:
        raise ToolError(str(e))


def user_name(state: dict, uid: str) -> str:
    return state["users"].get(uid, {}).get("name", uid)


def states() -> tuple[dict, list[dict]]:
    status = api("GET", "/local/status")
    if not status["signedIn"]:
        raise ToolError(f"not signed in to collab; run {local.CLI} login in a terminal")
    return status["user"], [api("GET", f"/api/state?team={urllib.parse.quote(t['id'])}") for t in status["teams"]]


JIRA_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*-\d+")


def task_id(value: str) -> str:
    value = str(value).strip()
    if local.lite() or not JIRA_KEY.fullmatch(value):
        return value
    matches = [t["id"] for s in states()[1] for t in s["tasks"]
               if str((t.get("jira") or {}).get("key", "")).upper() == value.upper()]
    if len(matches) > 1:
        raise ToolError(f"several tasks have the Jira key {value.upper()}; give the task_id from get_tasks")
    if not matches:
        raise ToolError(f"no task for the Jira ticket {value.upper()}; get_tasks lists this developer's tasks")
    return matches[0]


def member_task(tid: str) -> tuple[dict, dict]:
    me, all_states = states()
    for state in all_states:
        t = next((x for x in state["tasks"] if x["id"] == tid), None)
        if t:
            if me["id"] not in t["members"]:
                raise ToolError(f"{me['name']} is not a member of task {tid}")
            return state, t
    raise ToolError(f"task {tid} not found")


def warnings(state: dict) -> dict:
    return ({"warning": "some of this team's data failed its checks and is not shown: " + "; ".join(state["warnings"])}
            if state.get("warnings") else {})


def branch() -> str | None:
    try:
        name = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=CWD, capture_output=True, text=True,
                              timeout=10, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return name if name and name != "HEAD" else None


def call_tool(name: str, a: dict):
    global SESSION
    if name not in {t["name"] for t in tools()}:
        raise ToolError(f"unknown tool {name}")
    # after /resume or /clear this process is in another conversation than the one it started with
    with contextlib.suppress(local.GatewayError, KeyError, TypeError):
        SESSION = local.call("GET", f"/local/sessions/{urllib.parse.quote(SESSION)}/live", None, timeout=5)["id"]
    if a.get("task_id"):
        a = {**a, "task_id": task_id(a["task_id"])}
    if name == "get_tasks":
        me, all_states = states()
        out = []
        for s in all_states:
            sessions = s["sessions"]
            out += [{
                "task_id": t["id"], "team": s["team"]["name"], "name": t["name"], "jira": t.get("jira"),
                "description": t["description"], "members": [user_name(s, u) for u in t["members"]],
                "agents": [{"agent_id": a_id, "name": sessions[a_id]["name"], "owner": user_name(s, sessions[a_id]["owner"]),
                            "live": sessions[a_id]["live"], "paused": bool(sessions[a_id].get("paused")),
                            "this_conversation": a_id == SESSION} for a_id in t["agents"] if a_id in sessions],
                "files": sorted(f["name"] for f in t["files"].values()), **warnings(s),
            } for t in s["tasks"] if me["id"] in t["members"]]
        if local.lite():
            out = [{k: v for k, v in x.items() if k not in ("team", "jira", "files")} for x in out]
        return out
    if name == "ask_task":
        tid = a.get("task_id")
        if not tid:
            mine = [t for s in states()[1] for t in s["tasks"] if SESSION in t["agents"]]
            if len(mine) != 1:
                raise ToolError("give task_id (from get_tasks): this conversation works on "
                                f"{'no task' if not mine else 'several tasks'}")
            tid = mine[0]["id"]
        return api("POST", f"/api/tasks/{urllib.parse.quote(tid)}/ask", {"question": a["question"]}, timeout=None)["answer"]
    if name == "get_chat":
        state, t = member_task(a["task_id"])
        query = f"?before={int(a['before'])}" if a.get("before") is not None else ""
        page = api("GET", f"/api/tasks/{urllib.parse.quote(a['task_id'])}/chat{query}")
        lines = []
        for e in page["entries"]:
            who = user_name(state, e["by"]) + ("'s AI" if e["ai"] else "")
            lines.append(f"[{who}{', asking their AI' if e.get('ask') else ''}] {e['text']}")
        out = {"task": t["name"], "chat": "\n\n".join(lines) or "(no messages yet)",
               **warnings({"warnings": sorted(set(state["warnings"]) | set(page["warnings"]))})}
        if page["offset"]:
            out["older"] = f"{page['offset']} older messages: call get_chat with before={page['offset']}"
        return out
    if name == "send_message":
        try:
            api("POST", f"/api/tasks/{urllib.parse.quote(a['task_id'])}/chat", {"text": a["text"], "session": SESSION})
        except ToolError as e:
            if "is not registered" not in str(e):
                raise
            share = ("set_task with the task's name" if local.lite()
                     else "set_ticket with the ticket's key, e.g. PROJ-123")
            raise ToolError("This conversation is not shared to any task, so it cannot write in task chats. Tell "
                            f"your developer: share it first ({share}), or write the message in the task's chat in "
                            "the collab UI.")
        return {"task_id": a["task_id"], "status": "sent"}
    if name == "share_file":
        path = (CWD / a["path"]).resolve()
        shared = a.get("name") or (str(path.relative_to(CWD)) if path.is_relative_to(CWD) else path.name)
        try:
            raw, _ = local.call_bytes("POST", f"/api/tasks/{urllib.parse.quote(a['task_id'])}/files?"
                                              f"{urllib.parse.urlencode({'name': shared})}", path.read_bytes())
        except local.GatewayError as e:
            raise ToolError(str(e))
        return json.loads(raw or b"{}")
    if name == "read_shared_file":
        try:
            raw, ctype = local.call_bytes("GET", f"/api/tasks/{urllib.parse.quote(a['task_id'])}/file?"
                                                 f"{urllib.parse.urlencode({'name': a['name']})}")
        except local.GatewayError:
            raise ToolError(f'file "{a["name"]}" not found in task {a["task_id"]}')
        try:
            return raw.decode()
        except UnicodeDecodeError:
            return f'"{a["name"]}" is not a text file ({ctype}, {len(raw)} bytes).'
    if name == "set_ticket":
        linked = api("POST", "/api/sessions/link", {"id": SESSION, "key": a["key"],
                                                    "name": branch() or a["key"].upper(), "folder": str(CWD)})
        return {**linked, "status": "this conversation is shared to the task; its context is published while you work"}
    if name == "set_task":
        linked = api("POST", "/api/sessions/link", {"id": SESSION, "task": a["task"], "name": branch(),
                                                    "folder": str(CWD)})
        return {**linked, "status": "this conversation is shared to the task; its context is published while you work"}
    if name in ("pause_sharing", "resume_sharing"):
        api("POST", f"/api/sessions/{SESSION}/pause", {"paused": name == "pause_sharing"})
        return {"publishing": "paused" if name == "pause_sharing" else "resumed"}
    if name == "rename_context":
        new = str(a.get("name", "")).strip()
        if not new:
            raise ToolError("name is required")
        out = api("POST", f"/api/sessions/{SESSION}/name", {"name": new})
        if out.get("linked") is False:
            return {"renamed": new, "status": "this conversation is not in a task yet; its context gets this name "
                                              "when it is linked to one (set_task)"}
        return {"renamed": new}
    raise ToolError(f"unknown tool {name}")


def handle(req: dict) -> dict | None:
    rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
    if rid is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "collab", "version": "0.8.0"},
                  "instructions": LITE_INSTRUCTIONS if local.lite() else INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools()}
    elif method == "tools/call":
        try:
            out = call_tool(params["name"], params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": out if isinstance(out, str) else json.dumps(out, indent=2)}]}
        except (ToolError, OSError, KeyError, ValueError) as e:
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

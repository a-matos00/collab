"""Fresh Claude runs for Ask AI: a separate, read-only `claude -p` on this laptop answers a question about a task from
what its agents published (condensed conversations and code snapshots) and the task's chat. Used by the gateway,
which gathers and decrypts the material; nothing here talks to the collab server."""

import asyncio
import json
import os
import sys
from pathlib import Path

MIRROR_REMOTE = "origin"  # the git remote teammates' code snapshots are pushed to (see sync.py)
CONTEXT_CHARS = 60_000  # most characters of one agent's diff given to a fresh Claude run
TOOL_TEXT_CHARS = 2_000  # most characters of one error in a rendered conversation

# The fresh run may only read: the project's files and the agents' snapshot commits through git.
READ_TOOLS = ["Read", "Grep", "Glob", "Bash(git show:*)", "Bash(git diff:*)", "Bash(git ls-tree:*)", "Bash(git log:*)"]

ASK_PROMPT = """You answer a developer's question about the work on a task that several developers build together, each
with a Claude Code agent. You only read; you never change files.

Below: the task; for each agent its condensed conversation (developer prompts, agent answers, one line per tool call,
errors) and its code snapshot commit with the uncommitted diff; the task's chat. Answer from this material.
Read more code of a snapshot with `git show <commit>:<path>` and list its files with
`git ls-tree -r --name-only <commit>`; run each git command on its own (loops, pipes, cd and && are refused).
Name the agents and files your answer is based on. When the material does not answer the question, say so.
Answer in English, concisely."""


class FreshRunError(Exception):
    pass


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... ({len(text) - limit} more characters)"


def user_name(state: dict, uid: str) -> str:
    return state["users"].get(uid, {}).get("name", uid)


def describe(state: dict, sid: str) -> str:
    s = state["sessions"].get(sid)
    return f'{user_name(state, s["owner"])}\'s agent "{s["name"]}"' if s else "a removed agent"


def chat_text(t: dict, state: dict) -> str:
    lines = []
    for e in t["chat"]["entries"]:
        who = f"{user_name(state, e['by'])}'s AI" if e["ai"] else user_name(state, e["by"])
        lines.append(f"[{who}{', asking their AI' if e.get('ask') else ''}] {e['text']}")
    return "\n\n".join(lines) or "(no messages yet)"


def task_text(t: dict) -> str:
    j = t.get("jira") or {}
    parts = [f'Task "{t["name"]}" (task {t["id"]})' + (f", Jira ticket {j['key']} ({j['status']})" if j else "")]
    if t.get("description"):
        parts.append(f"Description:\n{t['description']}")
    return "\n\n".join(parts)


def render_entry(record: dict) -> list[str]:
    """One condensed record of a teammate's conversation (see sync.py condense()) as readable text."""
    role, text = record.get("role"), record.get("text", "")
    if role in ("tool", "edit"):
        return [f"[{'edited ' if role == 'edit' else ''}{text}]"]
    if role == "error":
        return [f"[error] {clip(text, TOOL_TEXT_CHARS)}"]
    labels = {"developer": "developer", "agent": "agent", "summary": "summary of earlier conversation"}
    return [f"[{labels[role]}]\n{text}"] if role in labels else []


async def git(cwd: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    out, err = await proc.communicate()
    if proc.returncode:
        raise FreshRunError(f"git {args[0]}: {err.decode(errors='replace').strip()}")
    return out.decode(errors="replace")


async def is_repository(folder: Path) -> bool:
    try:
        await git(folder, "rev-parse", "--git-dir")
        return True
    except (FreshRunError, OSError):
        return False


async def snapshot_commit(cwd: Path, ctx: dict) -> str:
    """An agent's latest code snapshot, fetched from the project's git remote when it is not here yet."""
    try:
        await git(cwd, "cat-file", "-e", f"{ctx['commit']}^{{commit}}")
        return ctx["commit"]
    except FreshRunError:
        pass
    try:
        await git(cwd, "fetch", "--quiet", "--no-write-fetch-head", MIRROR_REMOTE, ctx["ref"])
        await git(cwd, "cat-file", "-e", f"{ctx['commit']}^{{commit}}")
    except FreshRunError as e:
        raise FreshRunError(f"fetching {ctx['ref']} from {MIRROR_REMOTE} failed ({e}); the agent works in "
                            f"{ctx.get('remote')}")
    return ctx["commit"]


async def agent_material(state: dict, sid: str, ctx: dict | None, cwd: Path | None) -> str:
    """One agent's condensed conversation and code snapshot with its uncommitted diff."""
    who = describe(state, sid)
    if ctx is None:
        return f"### {who}\n(its context cannot be read)"
    parts = []
    for line in ctx["data"].splitlines():
        try:
            parts.extend(render_entry(json.loads(line)))
        except (json.JSONDecodeError, AttributeError):
            continue
    code = "no code snapshot (its project has no git remote)"
    if ctx.get("commit"):
        if cwd is None:
            code = f"code snapshot {ctx['commit']} cannot be read: no clone of its project on this laptop"
        else:
            try:
                commit = await snapshot_commit(cwd, ctx)
                diff = await git(cwd, "show", "--format=", "--stat", "--patch", commit)
                code = (f"code snapshot: commit {commit} (its developer's working tree, including uncommitted changes; "
                        f"its parent is the commit they had checked out). Its changes against that parent:\n\n"
                        f"{clip(diff, CONTEXT_CHARS) or '(none)'}")
            except FreshRunError as e:
                code = f"code snapshot {ctx['commit']} cannot be read here: {e}"
    return f"### {who}\n{code}\n\nConversation:\n\n" + ("\n\n".join(parts) or "(empty)")


async def run_claude(prompt: str, cwd: Path, config_dir: str | None) -> str:
    """A separate Claude Code run on this laptop, under this developer's own Claude login (config_dir): no session
    saved, no MCP servers, only reading tools. Returns its text answer."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COLLAB_"))}
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
    args = ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
            "--permission-mode", "dontAsk", "--tools", "Read,Grep,Glob,Bash", "--allowedTools", *READ_TOOLS]
    try:
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        raise FreshRunError(f"cannot start claude: {e}")
    out, err = await proc.communicate(prompt.encode())
    try:
        run = json.loads(out)
    except json.JSONDecodeError:
        raise FreshRunError(f"claude exited with {proc.returncode}: {err.decode(errors='replace').strip()[-500:]}")
    for denied in run.get("permission_denials") or []:
        print(f"collab gateway: fresh run: denied {denied.get('tool_name')} "
              f"{json.dumps(denied.get('tool_input'))[:300]}", file=sys.stderr, flush=True)
    if run.get("is_error"):
        raise FreshRunError(f"claude failed: {str(run.get('result'))[:500]}")
    return str(run.get("result") or "").strip()

"""Collab context sync: publishes a shared Claude Code conversation's transcript and code to the collab server.

Everything goes through this laptop's collab gateway (local.py, gateway.py), which encrypts the conversation with the
team key before it leaves the laptop. The code snapshot goes to the project's own git remote, never to the server.

The sync runs in the gateway (Sync, run_locked below, used by gateway.py). The plugin's hooks only tell the gateway
that a conversation changed (`sync.py hook`, event JSON on stdin): after every turn (Stop, StopFailure), after every
file edit (PostToolUse on Edit|Write|NotebookEdit) and when the session ends (SessionEnd). The gateway also syncs when
a conversation is shared or resumed and whenever the collab server becomes reachable again.

`sync.py start` runs when a collab session starts (SessionStart): it shares the session to the task of the Jira
ticket whose key is in the git branch name (e.g. PROJ-123-login) and shows the task chat's link, or, without a key,
has Claude ask the developer once which ticket it is. In lite mode (no Jira) it lists the developer's tasks to choose
from by name.

One sync, only while the conversation is shared on the server:
1. Transcript: the complete lines of the session's JSONL transcript after the last uploaded byte offset, condensed to
   what tells a teammate's agent about the work (see condense()), with secrets replaced with [REDACTED].
2. Code: a snapshot commit of the working tree including uncommitted and untracked files (not gitignored files,
   not .env files), made with a temporary index (git add, write-tree, commit-tree) so the developer's branch,
   index and history are untouched. Its parent is HEAD. It is pushed to refs/mirror/<user>/<session id>
   on the project's MIRROR_REMOTE.
3. Both go to the server in one request, so the server always holds a matching pair of conversation and code.

The upload offset only advances when the server confirms, so the transcript file itself is the local queue: when the
server is down nothing is lost, and the next sync uploads everything since the last confirmed offset. Each sync
also checks that the already uploaded part of the transcript is unchanged (sha256 of the bytes before the offset);
when Claude Code rewrote the transcript, the whole file is uploaded again as a new generation, which replaces the
server's copy. When the conversation is no longer shared, the mirror ref is deleted from the remote.

Uses only the Python standard library. Never blocks Claude Code: hooks run async and failures go to the log file.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import local

STATE_DIR = local.STATE / "sync"
LOG = STATE_DIR / "sync.log"

MIRROR_REMOTE = "origin"
SERVER_TIMEOUT_SECONDS = 30  # the gateway forwards to the server
PUSH_TIMEOUT_SECONDS = 60
FINAL_MESSAGE_WAIT_SECONDS = 10  # at Stop, the final assistant message may not be in the transcript yet
FINAL_MESSAGE_POLL_SECONDS = 0.25

# Version of the uploaded format (condense()). A server copy in another format is replaced by a full upload.
# 4: records carry no timestamps, so teammates cannot see when each prompt and answer was written.
FORMAT = 4
EDIT_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
ERROR_TEXT_CHARS = 2_000  # most characters of a tool call summary or error line kept
COLLAB_TOOL_PREFIX = "mcp__plugin_collab_"  # the collab plugin's own tools: chat traffic, not work
SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)

REDACTED = "[REDACTED]"

# Secret patterns after gitleaks' rules. A pattern with a group redacts only the group; otherwise the whole match.
SECRET_PATTERNS = [re.compile(p) for p in (
    r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b",  # AWS access key id
    r"(?i)aws.{0,20}?(?:secret|private).{0,20}?['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})\b",  # AWS secret key
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b",  # GitHub tokens
    r"\bgithub_pat_[A-Za-z0-9_]{60,}\b",
    r"\bglpat-[A-Za-z0-9_-]{20,}\b",  # GitLab
    r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b",  # Slack
    r"https://hooks\.slack\.com/services/[A-Za-z0-9/]+",
    r"\bAIza[0-9A-Za-z_-]{35}\b",  # Google API key
    r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b",  # Stripe
    r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b",  # Anthropic, OpenAI
    r"\bnpm_[A-Za-z0-9]{36}\b",
    r"\bpypi-[A-Za-z0-9_-]{50,}\b",
    r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b",  # SendGrid
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",  # JWT
    r"[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:([^\s@/'\"]{3,})@",  # password in a URL
    # NAME=value where the name says it is a secret (env files, shell exports)
    r"\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIALS?)[A-Z0-9_]*"
    r"\s*[:=]\s*['\"]?([^\s'\"]{8,})",
    # password = "value", "apiKey": "value" in code and config files: quoted values only
    r"(?i)['\"]?\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret|auth[_-]?token)"
    r"['\"]?\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]",
    r"collab-invite:\S+#([A-Za-z0-9_-]{20,})",  # the secret of a collab invite link
    r"\bATATT3[A-Za-z0-9_=-]{100,}",  # Atlassian API token (collab's Jira token)
)]


def log(text: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


# ---------- redaction ----------


def redact_text(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(0).replace(m.group(1), REDACTED) if m.group(1) else m.group(0), text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def condense(entry: dict, tools: dict) -> list[dict]:
    """What one transcript line tells about the work, as records {"role", "text"} (no time: teammates do not see when
    the developer worked):
    - "developer": a prompt the developer typed (not system reminders, collab channel messages or subagent reports),
    - "agent": the agent's answer text,
    - "edit": the path of a file the agent edited or wrote (its content is in the code mirror),
    - "tool": one line for any other tool call, e.g. "read src/auth.ts" or "ran `pytest` (run the tests)",
    - "error": a failed tool call: its first and last output lines, e.g. the error and a test summary,
    - "summary": the summary Claude Code writes when it compacts the conversation.
    Everything else (line metadata, thinking, file contents, command output, the collab plugin's own tool calls) is
    left out. tools: tool use id -> tool name of calls awaiting their result, to name failed ones."""
    if entry.get("isSidechain"):
        return []
    kind = entry.get("type")
    if kind == "summary":
        return [{"role": "summary", "text": entry.get("summary", "")}]
    content = (entry.get("message") or {}).get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else []
    out = []
    if kind == "assistant":
        for b in blocks:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text", "").strip():
                out.append({"role": "agent", "text": b["text"].strip()})
            elif b.get("type") == "tool_use":
                tools[b.get("id")] = b.get("name", "")
                line = tool_line(b.get("name", ""), b.get("input") or {})
                if line:
                    out.append({"role": "edit" if b.get("name") in EDIT_TOOLS else "tool", "text": line})
    elif kind == "user":
        if entry.get("isCompactSummary"):
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            return [{"role": "summary", "text": text.strip()}]
        typed = not entry.get("isMeta") and (entry.get("origin") or {"kind": "human"}).get("kind") == "human"
        for b in blocks:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and typed:
                text = SYSTEM_REMINDER.sub("", b.get("text", "")).strip()
                if text and not text.startswith("<channel "):
                    out.append({"role": "developer", "text": text})
            elif b.get("type") == "tool_result":
                tool = tools.pop(b.get("tool_use_id"), "")  # answered: only calls awaiting a result stay
                if not b.get("is_error") or tool.startswith(COLLAB_TOOL_PREFIX):
                    continue
                result = b.get("content")
                if isinstance(result, list):
                    result = "\n".join(r.get("text", "") for r in result if isinstance(r, dict))
                lines = [ln.strip() for ln in str(result or "").splitlines() if ln.strip()]
                text = " ... ".join(dict.fromkeys(lines[:1] + lines[-1:]))  # first and last line, once if the same
                out.append({"role": "error", "text": f"{tool or 'tool'} failed: {text[:ERROR_TEXT_CHARS]}"})
    return out


def tool_line(name: str, args: dict) -> str | None:
    """One line telling what a tool call did; None for calls that say nothing about the work."""
    if name.startswith(COLLAB_TOOL_PREFIX) or name in ("ToolSearch", "TodoWrite"):
        return None
    if name in EDIT_TOOLS:
        return args.get("file_path") or args.get("notebook_path")
    if name == "Bash":
        command = (args.get("command") or "").strip().splitlines()
        line = f"ran `{command[0] if command else ''}`" + (f" ({args['description']})" if args.get("description") else "")
    elif name == "Read":
        line = f"read {args.get('file_path', '')}"
    elif name in ("Grep", "Glob"):
        line = f"searched {args.get('pattern', '')}" + (f" in {args['path']}" if args.get("path") else "")
    elif name == "WebFetch":
        line = f"fetched {args.get('url', '')}"
    elif name == "WebSearch":
        line = f"searched the web for {args.get('query', '')}"
    elif name in ("Agent", "Task"):
        line = f"delegated: {args.get('description', '')}"
    else:
        line = f"used {name}"
    return line[:ERROR_TEXT_CHARS]


def conversation_lines(raw: bytes, tools: dict) -> str:
    """The condensed, redacted records of complete transcript lines, one JSON object per line."""
    out = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        for record in condense(entry, tools):
            record["text"] = redact_text(record["text"])
            out.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    return "".join(out)


# ---------- server ----------


class ServerUnavailable(Exception):
    pass


def request(method: str, route: str, body: dict | None = None) -> tuple[int, dict]:
    """A request through the gateway: (HTTP status, JSON body). ServerUnavailable when the gateway or the server
    cannot be reached."""
    try:
        return 200, local.call(method, route, body, timeout=SERVER_TIMEOUT_SECONDS)
    except local.GatewayError as e:
        if e.status in (0, 502):
            raise ServerUnavailable(str(e)) from e
        return e.status, {"detail": str(e)}


def signed_in_user() -> dict | None:
    """The signed-in developer {id, name, email}, or None."""
    status = local.call("GET", "/local/status", timeout=SERVER_TIMEOUT_SECONDS)
    return status.get("user") if status.get("signedIn") else None


# ---------- git ----------


def git(project: Path, *args: str, env: dict | None = None, timeout: float | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def repo_root(project: Path) -> Path | None:
    try:
        return Path(git(project, "rev-parse", "--show-toplevel"))
    except (RuntimeError, OSError):
        return None


def has_remote(root: Path) -> bool:
    return MIRROR_REMOTE in git(root, "remote").split()


def mirror_ref(user: str, session: str) -> str:
    return f"refs/mirror/{re.sub(r'[^A-Za-z0-9._-]', '-', user).strip('.') or 'user'}/{session}"


def push_env(root: Path) -> dict:
    """Pushes must never wait for a password or passphrase in a background hook."""
    env = {"GIT_TERMINAL_PROMPT": "0"}
    try:
        configured = git(root, "config", "--get", "core.sshCommand")
    except RuntimeError:
        configured = ""
    if not configured and "GIT_SSH_COMMAND" not in os.environ:
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


def head(root: Path) -> str | None:
    try:
        return git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    except RuntimeError:
        return None  # no commits yet


def working_tree(root: Path) -> str:
    """The tree of the working tree: tracked and untracked files, without gitignored and .env files. Built in a
    temporary index, so the developer's index, branch and history are untouched."""
    real_index = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    with tempfile.TemporaryDirectory(prefix="collab-mirror-") as d:
        index = Path(d) / "index"
        if real_index.exists():
            shutil.copyfile(real_index, index)  # starts from the developer's index so unchanged files are not rehashed
        env = {"GIT_INDEX_FILE": str(index)}
        git(root, "add", "--all", "--", ".", env=env)
        git(root, "rm", "--cached", "-r", "-q", "--ignore-unmatch", "--",
            ":(glob)**/.env", ":(glob)**/.env.*", env=env)
        return git(root, "write-tree", env=env)


def remote_url(root: Path) -> str:
    """The mirror remote's URL without credentials."""
    url = git(root, "remote", "get-url", MIRROR_REMOTE)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme and "@" in parts.netloc:
        return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))
    return url


# ---------- local state ----------


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def prefix_hash(transcript: Path, end: int) -> str:
    h = hashlib.sha256()
    if end <= 0:
        return h.hexdigest()
    remaining = end
    with transcript.open("rb") as f:
        while remaining > 0:
            chunk = f.read(min(remaining, 1 << 20))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    return h.hexdigest()


def complete_end(transcript: Path, start: int) -> tuple[int, bytes]:
    """The byte offset after the last complete line, and the bytes from start up to it."""
    with transcript.open("rb") as f:
        f.seek(start)
        raw = f.read()
    cut = raw.rfind(b"\n") + 1
    return start + cut, raw[:cut]


# ---------- sync ----------


class Sync:
    def __init__(self, user: dict, session: str, transcript: Path, project: Path):
        self.user, self.session = user, session  # user: {id, name}
        self.transcript, self.project = transcript, project
        self.state_path = STATE_DIR / f"{session}.json"
        self.state = load_state(self.state_path)

    def save(self) -> None:
        save_state(self.state_path, self.state)

    def run(self) -> None:
        # A conflict means the server's copy changed between reading its status and uploading (another sync of this
        # session from a second machine, or the server restored from a backup); the second attempt starts from it.
        for _ in range(2):
            status, info = request("GET", f"/api/sessions/{self.session}/context/status")
            if status == 404 or (status == 200 and not info.get("shared")):
                self.stopped()
                return
            if status != 200:
                raise RuntimeError(f"status: HTTP {status} {info.get('detail', '')}")
            if info.get("paused"):  # by its owner, or all its tickets are done; resumes where it stopped
                return
            self.resume_point(info)
            if self.upload():
                return
        raise RuntimeError("upload conflict persists; retrying at the next sync")

    def resume_point(self, server: dict) -> None:
        """Where to continue uploading: the confirmed offset, unless the server's copy or the transcript differs, in
        which case the whole transcript is uploaded again as a new generation that replaces the server's copy."""
        generation, offset = self.state.get("generation", 0), self.state.get("offset", 0)
        server_generation, server_end = server.get("generation", 0), server.get("end", 0)
        size = self.transcript.stat().st_size if self.transcript.exists() else 0
        if server_end and server.get("format") != FORMAT:
            generation, offset = max(server_generation, generation) + 1, 0  # the server's copy has an older format
        elif server_generation == generation and server_end == offset:
            if offset and (offset > size or prefix_hash(self.transcript, offset) != self.state.get("hash")):
                generation, offset = generation + 1, 0  # Claude Code rewrote the transcript
        elif server_generation == generation and server_end <= size:
            offset = server_end  # the server confirmed an upload whose confirmation did not arrive here
        else:
            generation, offset = max(server_generation, generation) + 1, 0  # the copies differ
        if offset == 0:
            self.state["tools"] = {}
        self.state.update(generation=generation, offset=offset, hash=prefix_hash(self.transcript, offset))

    def upload(self) -> bool:
        """Upload the new transcript lines with the current code; False on a conflict with the server's copy."""
        offset = self.state["offset"]
        end, raw = complete_end(self.transcript, offset) if self.transcript.exists() else (offset, b"")
        tools = dict(self.state.get("tools") or {})  # tool names of earlier chunks, to name errors in this one
        commit = self.mirror()
        body = {
            "generation": self.state["generation"], "offset": offset, "end": end,
            "data": conversation_lines(raw, tools), "format": FORMAT, "commit": commit,
            "ref": self.state["mirror"]["ref"] if commit else None,
            "remote": self.state["mirror"]["remote"] if commit else None,
        }
        status, info = request("POST", f"/api/sessions/{self.session}/context", body)
        if status == 409:
            return False
        if status in (403, 404):  # unshared meanwhile
            self.stopped()
            return True
        if status != 200:
            raise RuntimeError(f"upload: HTTP {status} {info.get('detail', '')}")
        self.state.update(offset=end, hash=prefix_hash(self.transcript, end), tools=tools)
        self.save()
        return True

    def mirror(self) -> str | None:
        """Snapshot the working tree and push it to the mirror ref; the commit, or None without a git remote."""
        root = repo_root(self.project)
        if not root or not has_remote(root):
            return None
        tree, parent = working_tree(root), head(root)
        last = self.state.get("mirror") or {}
        if last.get("tree") == tree and last.get("parent") == parent and last.get("root") == str(root):
            return last["commit"]  # unchanged since the last pushed snapshot
        ident = {"GIT_AUTHOR_NAME": self.user["name"], "GIT_AUTHOR_EMAIL": "",
                 "GIT_COMMITTER_NAME": self.user["name"], "GIT_COMMITTER_EMAIL": ""}
        commit = git(root, "commit-tree", tree, *(["-p", parent] if parent else []),
                     "-m", f"collab mirror of session {self.session}", env=ident)
        ref = mirror_ref(self.user["id"], self.session)
        git(root, "push", "--quiet", "--no-verify", MIRROR_REMOTE, f"+{commit}:{ref}",
            env=push_env(root), timeout=PUSH_TIMEOUT_SECONDS)
        self.state["mirror"] = {"tree": tree, "parent": parent, "commit": commit, "root": str(root), "ref": ref,
                                "remote": remote_url(root)}
        self.save()
        return commit

    def stopped(self) -> None:
        """Not shared (never, or no longer): remove the mirror from the remote and forget the upload position."""
        mirror = self.state.get("mirror") or {}
        if mirror.get("commit"):
            root = Path(mirror["root"])
            git(root, "push", "--quiet", "--no-verify", MIRROR_REMOTE, f":{mirror['ref']}",
                env=push_env(root), timeout=PUSH_TIMEOUT_SECONDS)
        if self.state:
            self.state_path.unlink(missing_ok=True)
            self.state = {}


def run_locked(sync: Sync) -> None:
    """Runs syncs of one session one at a time. A sync requested while another runs is done by the running one
    right after it finishes, so bursts of edits cost one sync each, never more, and none is skipped."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    pending = STATE_DIR / f"{sync.session}.pending"
    pending.touch()
    while True:
        with (STATE_DIR / f"{sync.session}.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # the running sync sees the pending mark
            while pending.exists():
                pending.unlink(missing_ok=True)
                sync.state = load_state(sync.state_path)
                try:
                    sync.run()
                except ServerUnavailable as e:
                    log(f"{sync.session}: server unavailable ({e}); will retry")
                    return
                except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                    log(f"{sync.session}: {e}")
                    return
        if not pending.exists():
            return


def wait_for_final_message(transcript: Path, message: str) -> None:
    """At Stop the transcript may not contain the final assistant message yet; wait until it does."""
    expected = message.strip()
    if not expected:
        return
    deadline = time.monotonic() + FINAL_MESSAGE_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            with transcript.open("rb") as f:
                f.seek(max(0, transcript.stat().st_size - len(message.encode()) * 8 - 65536))
                tail = f.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            return
        for line in reversed(tail):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") != "assistant":
                continue
            content = (entry.get("message") or {}).get("content")
            texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"] \
                if isinstance(content, list) else [content or ""]
            if any(t.strip() == expected for t in texts):
                return
            break
        time.sleep(FINAL_MESSAGE_POLL_SECONDS)


TICKET_KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-[1-9][0-9]*)(?![0-9])")  # Jira keys are upper case
LINK_FIRST = ("collab: before your first request, send this conversation's Jira ticket key (e.g. PROJ-123), or "
              "\"no ticket\" to work without sharing.")


def session_start(event: dict, no_ticket: bool) -> dict:
    """At the start of a collab session: share it to the task of the ticket in the branch name and show the task
    chat's link, or say that the first prompt must name the ticket (the UserPromptSubmit hook holds prompts until
    then). no_ticket: the developer said earlier that this conversation has none. The hook output for Claude Code."""
    session, source = event.get("session_id"), event.get("source")
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())
    try:
        if not signed_in_user():
            return {"systemMessage": f"collab: not signed in; run {local.CLI} login in a terminal"}
        base = local.base_url()
        status, info = request("GET", f"/api/sessions/{session}/context/status")
        if status == 200 and info.get("shared") and info.get("tasks"):
            if source == "compact":
                return {}
            urls = " ".join(f"{base}/?task={urllib.parse.quote(t)}" for t in info["tasks"])
            state = "publishing paused" if info.get("paused") else "context is published while you work"
            return {"systemMessage": f"collab: shared ({state}). Task chat: {urls}"}
        if no_ticket:
            return {}
        if local.lite():  # no ticket keys: the gateway lists the developer's tasks to choose from
            r = local.call("POST", "/local/prompt", {"session": session, "prompt": ""}, timeout=SERVER_TIMEOUT_SECONDS)
            return {"systemMessage": r["message"]} if r.get("block") else {}
        try:
            name = git(project, "rev-parse", "--abbrev-ref", "HEAD")
        except (RuntimeError, OSError):
            name = ""
        match = TICKET_KEY.search(name)
        if not match:
            return {"systemMessage": LINK_FIRST}
        status, info = request("POST", "/api/sessions/link", {"id": session, "key": match[1], "name": name,
                                                              "folder": str(project)})
        if status != 200:
            return {"systemMessage": f"collab: not shared: {info.get('detail', f'HTTP {status}')}"}
        return {"systemMessage": f"this conversation is now linked to the {match[1]} task, its context gets "
                                 f"synchronized to the collab server while you work. Open task chat at {info['url']}"}
    except (ServerUnavailable, local.GatewayError) as e:
        return {"systemMessage": f"collab: this session is not shared yet: {e}"}


def prompt_gate(event: dict) -> None:
    """Hold the prompt (print the hook's block decision) until the conversation is linked to a ticket or the developer
    said it has none. When the gateway cannot be reached the prompt goes on: collab never locks Claude Code."""
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())
    try:
        branch = git(project, "rev-parse", "--abbrev-ref", "HEAD")
    except (RuntimeError, OSError):
        branch = None
    try:
        r = local.call("POST", "/local/prompt", {"session": event["session_id"], "prompt": event.get("prompt", ""),
                                                 "project": str(project), "branch": branch},
                       timeout=SERVER_TIMEOUT_SECONDS)
    except local.GatewayError as e:
        log(f"prompt check: {e}")
        return
    if r.get("block"):
        print(json.dumps({"decision": "block", "reason": r.get("message", "")}))


def claude_pid() -> int | None:
    """The Claude Code process this hook runs for: the nearest parent process named claude (a hook may run through a
    shell). The gateway shows the conversation as open while it runs."""
    pid = os.getppid()
    for _ in range(4):
        try:
            out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=5, stdin=subprocess.DEVNULL).stdout.split(None, 1)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if len(out) < 2:
            return None
        if Path(out[1].strip()).name == "claude":
            return pid
        pid = int(out[0])
    return None


def tell_gateway(event: dict) -> dict:
    """Tell the gateway that a conversation changed; it syncs it (and knows it is open until it ends)."""
    if not event.get("session_id") or not event.get("transcript_path"):
        return {}
    return local.call("POST", "/local/sync", {
        "session": event["session_id"], "transcript": event["transcript_path"],
        "project": os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd(),
        "configDir": os.environ.get("CLAUDE_CONFIG_DIR"), "pid": claude_pid(), "event": event.get("hook_event_name"),
        "lastMessage": event.get("last_assistant_message")}, timeout=SERVER_TIMEOUT_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(prog="sync.py")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("hook", help="run from a Claude Code hook; the event JSON is on stdin")
    sub.add_parser("start", help="run from the SessionStart hook; the event JSON is on stdin")
    sub.add_parser("prompt", help="run from the UserPromptSubmit hook; the event JSON is on stdin")
    args = parser.parse_args()

    if not local.server_url():
        log(f"the collab server is not set; run {local.CLI} setup")
        return
    event = json.load(sys.stdin)
    collab_session = bool(os.environ.get("COLLAB_LAUNCHED") and event.get("session_id"))  # started with collab
    if args.mode == "prompt":
        if collab_session:
            prompt_gate(event)
        return
    try:
        reported = tell_gateway(event)
    except local.GatewayError as e:
        log(f"gateway: {e}")
        return
    if args.mode == "start" and collab_session:
        print(json.dumps(session_start(event, bool(reported.get("noTicket")))))


if __name__ == "__main__":
    main()

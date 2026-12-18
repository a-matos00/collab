from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import github
import local

STATE_DIR = local.STATE / "sync"
LOG = STATE_DIR / "sync.log"

MIRROR_REMOTE = "origin"
SERVER_TIMEOUT_SECONDS = 30
PUSH_TIMEOUT_SECONDS = 60
FINAL_MESSAGE_WAIT_SECONDS = 10
FINAL_MESSAGE_POLL_SECONDS = 0.25

FORMAT = 4
EDIT_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
ERROR_TEXT_CHARS = 2_000
COLLAB_TOOL_PREFIX = "mcp__plugin_collab_"
SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)

REDACTED = "[REDACTED]"

SECRET_PATTERNS = [re.compile(p) for p in (
    r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b",
    r"(?i)aws.{0,20}?(?:secret|private).{0,20}?['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})\b",
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b",
    r"\bgithub_pat_[A-Za-z0-9_]{60,}\b",
    r"\bglpat-[A-Za-z0-9_-]{20,}\b",
    r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b",
    r"https://hooks\.slack\.com/services/[A-Za-z0-9/]+",
    r"\bAIza[0-9A-Za-z_-]{35}\b",
    r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b",
    r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b",
    r"\bnpm_[A-Za-z0-9]{36}\b",
    r"\bpypi-[A-Za-z0-9_-]{50,}\b",
    r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b",
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
    r"[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:([^\s@/'\"]{3,})@",
    r"\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIALS?)[A-Z0-9_]*"
    r"\s*[:=]\s*['\"]?([^\s'\"]{8,})",
    r"(?i)['\"]?\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret|auth[_-]?token)"
    r"['\"]?\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]",
    r"collab-invite:\S+#([A-Za-z0-9_-]{20,})",
    # a short invite link: the server, 6 characters of invite id, then 10 of secret
    r"https?://[^/\s]+/[abcdefghijkmnpqrstuvwxyz23456789]{6}([abcdefghijkmnpqrstuvwxyz23456789]{10})(?![\w-])",
    r"\bATATT3[A-Za-z0-9_=-]{100,}",
)]


def log(text: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def redact_text(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(0).replace(m.group(1), REDACTED) if m.group(1) else m.group(0), text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def condense(entry: dict, tools: dict) -> list[dict]:
    if entry.get("isSidechain"):
        return []
    kind = entry.get("type")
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
                tool = tools.pop(b.get("tool_use_id"), "")
                if not b.get("is_error") or tool.startswith(COLLAB_TOOL_PREFIX):
                    continue
                result = b.get("content")
                if isinstance(result, list):
                    result = "\n".join(r.get("text", "") for r in result if isinstance(r, dict))
                lines = [ln.strip() for ln in str(result or "").splitlines() if ln.strip()]
                text = " ... ".join(dict.fromkeys(lines[:1] + lines[-1:]))
                out.append({"role": "error", "text": f"{tool or 'tool'} failed: {text[:ERROR_TEXT_CHARS]}"})
    return out


def tool_line(name: str, args: dict) -> str | None:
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


def compacted(raw: bytes) -> bool:
    for line in raw.splitlines():
        if b'"isCompactSummary"' not in line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and entry.get("isCompactSummary") is True:
            return True
    return False


def custom_title(raw: bytes) -> str | None:
    """The newest name the conversation was given in Claude Code (/rename), if any in raw."""
    title = None
    for line in raw.splitlines():
        if b'"custom-title"' not in line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and entry.get("type") == "custom-title" and str(entry.get("customTitle", "")).strip():
            title = str(entry["customTitle"]).strip()
    return title


def conversation_lines(raw: bytes, tools: dict) -> str:
    out = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("isCompactSummary"):
            out = []
        for record in condense(entry, tools):
            record["text"] = redact_text(record["text"])
            out.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    return "".join(out)


class ServerUnavailable(Exception):
    pass


def request(method: str, route: str, body: dict | None = None) -> tuple[int, dict]:
    try:
        return 200, local.call(method, route, body, timeout=SERVER_TIMEOUT_SECONDS)
    except local.GatewayError as e:
        if e.status in (0, 502):
            raise ServerUnavailable(str(e)) from e
        return e.status, {"detail": str(e)}


def signed_in_user() -> dict | None:
    status = local.call("GET", "/local/status", timeout=SERVER_TIMEOUT_SECONDS)
    return status.get("user") if status.get("signedIn") else None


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


def push_env(root: Path) -> dict:
    env = {"GIT_TERMINAL_PROMPT": "0"}
    try:
        configured = git(root, "config", "--get", "core.sshCommand")
    except RuntimeError:
        configured = ""
    if not configured and "GIT_SSH_COMMAND" not in os.environ:
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


def pushed_branch(root: Path) -> tuple[str, str] | None:
    """The commit and remote ref of the current branch's upstream on origin, as last pushed or fetched."""
    try:
        branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        if git(root, "config", "--get", f"branch.{branch}.remote") != MIRROR_REMOTE:
            return None
        ref = git(root, "config", "--get", f"branch.{branch}.merge")
        return git(root, "rev-parse", "--verify", "-q", "@{upstream}^{commit}"), ref
    except RuntimeError:
        return None


def remote_url(root: Path) -> str:
    url = git(root, "remote", "get-url", MIRROR_REMOTE)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme and "@" in parts.netloc:
        return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))
    return url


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
    with transcript.open("rb") as f:
        f.seek(start)
        raw = f.read()
    cut = raw.rfind(b"\n") + 1
    return start + cut, raw[:cut]


class Sync:
    def __init__(self, user: dict, session: str, transcript: Path, project: Path):
        self.user, self.session = user, session
        self.transcript, self.project = transcript, project
        self.state_path = STATE_DIR / f"{session}.json"
        self.state = load_state(self.state_path)
        self.unshared = False

    def save(self) -> None:
        save_state(self.state_path, self.state)

    def run(self) -> None:
        if self.continues():
            # lite: nothing pauses a conversation, so a sync that goes on from where the last one ended needs no status
            # first; when the server disagrees it answers 409, and the status is read as usual
            if self.upload():
                return
        for _ in range(2):
            status, info = request("GET", f"/api/sessions/{self.session}/context/status")
            if status == 404 or (status == 200 and not info.get("shared")):
                self.stopped()
                return
            if status != 200:
                raise RuntimeError(f"status: HTTP {status} {info.get('detail', '')}")
            if info.get("paused"):
                return
            self.resume_point(info)
            if self.upload():
                return
        raise RuntimeError("upload conflict persists; retrying at the next sync")

    def continues(self) -> bool:
        """The last upload ended where this one starts, written in this format, and the transcript up to there is
        unchanged."""
        st = self.state
        if not local.lite() or not st.get("offset") or st.get("format") != FORMAT or not st.get("hash"):
            return False
        try:
            size = self.transcript.stat().st_size
        except OSError:
            return False
        return st["offset"] <= size and prefix_hash(self.transcript, st["offset"]) == st["hash"]

    def resume_point(self, server: dict) -> None:
        generation, offset = self.state.get("generation", 0), self.state.get("offset", 0)
        server_generation, server_end = server.get("generation", 0), server.get("end", 0)
        size = self.transcript.stat().st_size if self.transcript.exists() else 0
        if server_end and server.get("format") != FORMAT:
            generation, offset = max(server_generation, generation) + 1, 0
        elif server_generation == generation and server_end == offset:
            if offset and (offset > size or prefix_hash(self.transcript, offset) != self.state.get("hash")):
                generation, offset = generation + 1, 0
        elif server_generation == generation and server_end <= size:
            offset = server_end
        else:
            generation, offset = max(server_generation, generation) + 1, 0
        if offset == 0:
            self.state["tools"] = {}
        self.state.update(generation=generation, offset=offset, hash=prefix_hash(self.transcript, offset))

    def upload(self) -> bool:
        offset = self.state["offset"]
        end, raw = complete_end(self.transcript, offset) if self.transcript.exists() else (offset, b"")
        if offset and compacted(raw):
            # the conversation was compacted: replace the stored context with the summary and what follows it
            self.state.update(generation=self.state["generation"] + 1, offset=0, tools={})
            offset = 0
            end, raw = complete_end(self.transcript, 0)
        tools = dict(self.state.get("tools") or {})
        code = self.code()
        if offset and end == offset and code == self.state.get("code") and self.state.get("format") == FORMAT:
            return True  # nothing new since the last upload: no empty chunk for the server and every teammate
        body = {
            "generation": self.state["generation"], "offset": offset, "end": end,
            "data": conversation_lines(raw, tools), "format": FORMAT, **(code or {"commit": None}),
        }
        status, info = request("POST", f"/api/sessions/{self.session}/context", body)
        if status == 409:
            return False
        if status in (403, 404):
            self.stopped()
            return True
        if status != 200:
            raise RuntimeError(f"upload: HTTP {status} {info.get('detail', '')}")
        self.state.update(offset=end, hash=prefix_hash(self.transcript, end), tools=tools, code=code, format=FORMAT)
        title = custom_title(raw)
        if title and title != self.state.get("title"):
            status, _info = request("POST", f"/api/sessions/{self.session}/name", {"name": title})
            if status == 200:
                self.state["title"] = title
        self.save()
        return True

    def code(self) -> dict | None:
        self.drop_mirror()
        root = repo_root(self.project)
        if not root or not has_remote(root):
            return None
        try:
            github.autopush(root, push_env(root))
        except (OSError, subprocess.TimeoutExpired) as e:
            log(f"{self.session}: pushing new commits failed ({e})")
        pushed = pushed_branch(root)
        if not pushed:
            return None
        return {"commit": pushed[0], "ref": pushed[1], "remote": remote_url(root)}

    def drop_mirror(self) -> None:
        # conversations synced by older versions pushed a snapshot ref of their own; remove it
        mirror = self.state.get("mirror")
        if mirror is None:
            return
        if mirror.get("commit"):
            root = Path(mirror["root"])
            try:
                git(root, "push", "--quiet", "--no-verify", MIRROR_REMOTE, f":{mirror['ref']}",
                    env=push_env(root), timeout=PUSH_TIMEOUT_SECONDS)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                log(f"{self.session}: removing the old snapshot ref failed ({e}); will retry")
                return
        del self.state["mirror"]
        self.save()

    def stopped(self) -> None:
        self.unshared = True
        self.drop_mirror()
        if self.state:
            self.state_path.unlink(missing_ok=True)
            self.state = {}


def run_locked(sync: Sync) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    pending = STATE_DIR / f"{sync.session}.pending"
    pending.touch()
    while True:
        with (STATE_DIR / f"{sync.session}.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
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


TICKET_KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-[1-9][0-9]*)(?![0-9])")
LINK_FIRST = ("collab: before your first request, send this conversation's Jira ticket key (e.g. PROJ-123), or "
              "\"no ticket\" to work without sharing.")


def session_start(event: dict, no_ticket: bool, launched: bool = True) -> dict:
    """launched: started with collab's command; otherwise a plain `claude`, which collab joins only in a project folder
    linked to a task before, and leaves alone everywhere else."""
    session, source = event.get("session_id"), event.get("source")
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())
    try:
        if not signed_in_user():
            return {"systemMessage": f"collab: not signed in; run {local.CLI} login in a terminal"} if launched else {}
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
        if local.lite() and source == "startup" and os.environ.get("COLLAB_TASK"):
            # the terminal just created or joined this task: link the new conversation to it without asking again
            status, info = request("POST", "/api/sessions/link", {"id": session, "task": os.environ["COLLAB_TASK"], "lazy": True,
                                                                  "folder": str(project)})
            if status == 200:
                return {"systemMessage": f"collab: linked to {info['key']}. Chat: {info['url']}"}
        if local.lite():
            folder = local.call("GET", f"/local/folder?path={urllib.parse.quote(str(project))}",
                                timeout=SERVER_TIMEOUT_SECONDS)
            if folder.get("task") and source != "compact":
                status, info = request("POST", "/api/sessions/link", {"id": session, "task": folder["task"], "lazy": True,
                                                                      "folder": str(project)})
                if status == 200:
                    return {"systemMessage": f"collab: linked to {info['key']}. Chat: {info['url']}"}
            if folder.get("known") or not launched:
                return {}
            r = local.call("POST", "/local/prompt", {"session": session, "prompt": "", "project": str(project)},
                           timeout=SERVER_TIMEOUT_SECONDS)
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
        return {"systemMessage": f"collab: this session is not shared yet: {e}"} if launched else {}


def prompt_gate(event: dict) -> None:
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
    collab_session = bool(os.environ.get("COLLAB_LAUNCHED") and event.get("session_id"))
    if args.mode == "prompt":
        if str(event.get("prompt", "")).lstrip().startswith("/"):
            # a slash command such as /resume is not work in this conversation: it neither links it to a task nor
            # waits for one
            return
        if local.lite() and event.get("session_id"):
            try:
                local.call("POST", "/local/prompted", {"session": event["session_id"]}, timeout=SERVER_TIMEOUT_SECONDS)
            except local.GatewayError as e:
                log(f"gateway: {e}")
        if collab_session:
            prompt_gate(event)
        return
    try:
        reported = tell_gateway(event)
    except local.GatewayError as e:
        log(f"gateway: {e}")
        return
    if args.mode == "start" and (collab_session or (local.lite() and event.get("session_id"))):
        print(json.dumps(session_start(event, bool(reported.get("noTicket")), launched=collab_session)))


if __name__ == "__main__":
    main()

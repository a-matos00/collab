import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.parse
from pathlib import Path

MIRROR_REMOTE = "origin"
CONTEXT_CHARS = 60_000
# what Ask AI's prompt may hold, about 100k tokens: the rest of the model's context is left for the code it reads
ASK_CHARS = 400_000
CHAT_CHARS = 40_000
MIN_AGENT_CHARS = 20_000
TOOL_TEXT_CHARS = 2_000

READ_TOOLS = ["Read", "Grep", "Glob"]
GIT_READ_COMMANDS = ("show", "diff", "ls-tree", "log")

ASK_PROMPT = """You answer a developer's question about the work on a task that several developers build together, each
with Claude Code. You only read; you never change files.

Below: the task, with its repository and its branches, and documents (like a functional spec) when it has them; for
each context (a linked Claude Code conversation) its condensed form (developer prompts, Claude's answers, one line per
tool call, errors) and the branch it is on now, with that branch's changes; the task's chat. Answer from this
material. Uncommitted and unpushed work is not in the code, only in the conversation.
Developers work on their own branches, and a conversation may have moved between branches: when it talks about work
that is not on the branch it is on now, look for it on the other branches listed under the repository.
The repository folder is inside your working folder, with every pushed branch as origin/<branch>. Read code with
`git -C <folder> show origin/<branch>:<path>` (or a commit instead of origin/<branch>), list files with
`git -C <folder> ls-tree -r --name-only origin/<branch>`, and see a branch's history with
`git -C <folder> log origin/<branch>`; run each git command on its own (loops, pipes, cd and && are refused).
Name the documents, contexts and files your answer is based on. When the material does not answer the question, say so.
Answer in English, concisely."""


FETCH_LOCK = asyncio.Lock()


class FreshRunError(Exception):
    pass


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... ({len(text) - limit} more characters)"


def user_name(state: dict, uid: str) -> str:
    return state["users"].get(uid, {}).get("name", uid)


def describe(state: dict, sid: str) -> str:
    s = state["sessions"].get(sid)
    return f'{user_name(state, s["owner"])}\'s context "{s["name"]}"' if s else "a removed context"


def newest(blocks: list[str], limit: int) -> tuple[list[str], int]:
    """The newest blocks that fit in `limit` characters, and how many older ones did not."""
    kept, used = [], 0
    for block in reversed(blocks):
        used += len(block) + 2
        if used > limit:
            break
        kept.append(block)
    return kept[::-1], len(blocks) - len(kept)


def agent_share(agents: int) -> int:
    """The characters each agent's material gets in Ask AI's prompt."""
    return max(MIN_AGENT_CHARS, (ASK_CHARS - CHAT_CHARS) // max(1, agents))


def chat_text(t: dict, state: dict) -> str:
    lines = []
    for e in t["chat"]["entries"]:
        who = f"{user_name(state, e['by'])}'s AI" if e["ai"] else user_name(state, e["by"])
        lines.append(f"[{who}{', asking their AI' if e.get('ask') else ''}] {e['text']}")
    kept, left_out = newest(lines, CHAT_CHARS)
    note = [f"({left_out} older messages left out to fit)"] if left_out else []
    return "\n\n".join(note + kept) or "(no messages yet)"


def conversation_text(parts: list[str], limit: int) -> str:
    """The conversation within `limit` characters: a compaction summary at its start stays, then the newest entries."""
    head = []
    if parts and parts[0].startswith("[summary of earlier conversation]"):
        head, parts = [clip(parts[0], limit // 4)], parts[1:]
    kept, left_out = newest(parts, limit - sum(len(h) + 2 for h in head))
    note = [f"({left_out} older entries left out to fit)"] if left_out else []
    return "\n\n".join(head + note + kept)


def task_text(t: dict) -> str:
    j = t.get("jira") or {}
    parts = [f'Task "{t["name"]}" (task {t["id"]})' + (f", Jira ticket {j['key']} ({j['status']})" if j else "")]
    if t.get("description"):
        parts.append(f"Description:\n{t['description']}")
    return "\n\n".join(parts)


DOC_CHARS = 120_000


DOCS_FOLDER = "docs"


def docs_text(docs: list[dict]) -> str:
    """The files attached to a task when it was made, like a functional spec: text within DOC_CHARS in all, and other
    files (PDFs, images, office documents) by where they are in the working folder, for Claude to open with Read."""
    each = DOC_CHARS // max(1, sum(1 for d in docs if d.get("text")))

    def one(d: dict) -> str:
        where = f"the file is in your working folder: {DOCS_FOLDER}/{d['name']}"
        if not d.get("text"):
            return f"({where}; open it with Read when it may help)"
        return (f"({where}; its text:)\n" if d.get("data") else "") + clip(str(d["text"]), each)

    return "\n\n".join(f'### {d.get("name", "document")}\n{one(d)}' for d in docs)


def write_docs(docs: list[dict], folder: Path) -> None:
    """Puts the task's non-text documents into Ask AI's working folder, where its Read tool can open them."""
    for d in docs:
        if d.get("data"):
            path = (folder / DOCS_FOLDER / d["name"]).resolve()
            if not path.is_relative_to((folder / DOCS_FOLDER).resolve()):
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(d["data"]))


MAX_BRANCHES = 40


async def repo_text(repos: "Repos", remote: str) -> str:
    """The task's repository: where Ask AI reads it, its default branch and its pushed branches, newest first. A
    remote is a URL or a GitHub owner/name."""
    url = f"https://github.com/{remote}.git" if re.fullmatch(r"[\w.-]+/[\w.-]+", remote) else remote
    shown = remote_key(url)
    try:
        path = await repos.for_remote(url)
        with contextlib.suppress(FreshRunError):
            async with FETCH_LOCK:
                await git(path, "fetch", "--quiet", "--prune", MIRROR_REMOTE)
        default = None
        for ref in (f"{MIRROR_REMOTE}/HEAD", f"{MIRROR_REMOTE}/main", f"{MIRROR_REMOTE}/master"):
            with contextlib.suppress(FreshRunError):
                default = (await git(path, "rev-parse", "--abbrev-ref", ref)).strip()
                break
        branches = []
        with contextlib.suppress(FreshRunError):
            listed = await git(path, "for-each-ref", "--sort=-committerdate", f"--count={MAX_BRANCHES + 1}",
                               "--format=%(refname) %(committerdate:short) %(subject)",
                               f"refs/remotes/{MIRROR_REMOTE}/")
            branches = [b.removeprefix("refs/remotes/") for b in listed.splitlines()
                        if b and not b.startswith(f"refs/remotes/{MIRROR_REMOTE}/HEAD ")]
        lines = [f"\nRepository: {shown}, repository folder {repos.name(path)}"
                 + (f", default branch {default}" if default else "")]
        if branches:
            lines.append("Branches (newest first: name, date of its last commit, its message):")
            lines += [f"- {b}" for b in branches[:MAX_BRANCHES]]
            if len(branches) > MAX_BRANCHES:
                lines.append(f"(older branches left out; list them with git -C {repos.name(path)} log --all)")
        return "\n".join(lines)
    except FreshRunError as e:
        return f"\nRepository: {shown} (it cannot be read here: {e})"


def render_entry(record: dict) -> list[str]:
    role, text = record.get("role"), record.get("text", "")
    if role in ("tool", "edit"):
        return [f"[{'edited ' if role == 'edit' else ''}{text}]"]
    if role == "error":
        return [f"[error] {clip(text, TOOL_TEXT_CHARS)}"]
    labels = {"developer": "developer", "agent": "Claude", "summary": "summary of earlier conversation"}
    return [f"[{labels[role]}]\n{text}"] if role in labels else []


async def git(cwd: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    out, err = await proc.communicate()
    if proc.returncode:
        raise FreshRunError(f"git {args[0]}: {err.decode(errors='replace').strip()}")
    return out.decode(errors="replace")


def remote_key(url: str) -> str:
    """One spelling per repository: git@host:org/repo.git, https://user@host/org/repo and ssh://host/org/repo match."""
    url = url.strip()
    if "://" in url:
        parts = urllib.parse.urlsplit(url)
        host, path = (parts.hostname or "").lower(), parts.path
    elif m := re.match(r"^(?:[^@/]+@)?([^:/]+):(.+)$", url):
        host, path = m[1].lower(), m[2]
    else:
        return os.path.realpath(os.path.expanduser(url))
    path = path.strip("/")
    return f"{host}/{path[:-4] if path.endswith('.git') else path}"


class Repos:
    """Finds, for an agent's remote, a clone on this laptop whose origin is that remote; when there is none, makes
    a partial clone of it (commits and trees; file contents come when read) in `clone_dir`."""

    def __init__(self, candidates: list[Path], clone_dir: Path):
        self.candidates, self.clone_dir = candidates, clone_dir
        self.found: dict[str, Path] = {}
        self.names: dict[Path, str] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def origin_key(self, folder: Path) -> str | None:
        try:
            return remote_key((await git(folder, "remote", "get-url", MIRROR_REMOTE)).strip())
        except (FreshRunError, OSError):
            return None

    async def for_remote(self, remote: str) -> Path:
        key = remote_key(remote)
        async with self.locks.setdefault(key, asyncio.Lock()):
            if key not in self.found:
                self.found[key] = await self.find(key) or await self.clone(remote, key)
            return self.found[key]

    async def find(self, key: str) -> Path | None:
        for folder in self.candidates:
            try:
                root = Path((await git(folder, "rev-parse", "--show-toplevel")).strip())
            except (FreshRunError, OSError):
                continue
            if await self.origin_key(root) == key:
                return root
        return None

    async def clone(self, remote: str, key: str) -> Path:
        path = self.clone_dir / hashlib.sha256(key.encode()).hexdigest()[:16]
        if await self.origin_key(path) == key:
            return path
        shutil.rmtree(path, ignore_errors=True)
        tmp = path.with_name(path.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        self.clone_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        print(f"collab gateway: cloning {remote} for Ask AI", file=sys.stderr, flush=True)
        try:
            await git(self.clone_dir, "clone", "--quiet", "--filter=blob:none", "--no-checkout", remote, str(tmp))
        except (FreshRunError, OSError) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise FreshRunError(f"no clone of {remote} on this laptop, and cloning it failed ({e})")
        tmp.rename(path)
        return path

    def name(self, repo: Path) -> str:
        """A short name for a repository: Ask AI reads it as a link of that name in its working folder, so its git
        commands never carry a path that would need quoting (a space in it fails the permission rules)."""
        return self.names.setdefault(repo, f"repo{len(self.names) + 1}")

    def used(self) -> dict[str, Path]:
        return {name: repo for repo, name in self.names.items()}

    def link(self, folder: Path) -> None:
        for name, repo in self.used().items():
            (folder / name).symlink_to(repo, target_is_directory=True)


async def has_commit(repo: Path, commit: str) -> bool:
    try:
        await git(repo, "cat-file", "-e", f"{commit}^{{commit}}")
        return True
    except FreshRunError:
        return False


async def snapshot_commit(repo: Path, ctx: dict) -> str:
    """The recorded commit of the agent's branch; when it is gone from the remote (the branch was rebased or amended
    and force-pushed), the branch's current commit there."""
    if await has_commit(repo, ctx["commit"]):
        return ctx["commit"]
    try:
        async with FETCH_LOCK:
            await git(repo, "fetch", "--quiet", "--no-write-fetch-head", MIRROR_REMOTE, ctx["ref"])
        if await has_commit(repo, ctx["commit"]):
            return ctx["commit"]
        listed = (await git(repo, "ls-remote", MIRROR_REMOTE, ctx["ref"])).split()
    except FreshRunError as e:
        raise FreshRunError(f"fetching {ctx['ref']} from {MIRROR_REMOTE} failed ({e}); the context works in "
                            f"{ctx.get('remote')}")
    if listed and await has_commit(repo, listed[0]):
        return listed[0]
    raise FreshRunError(f"{ctx['ref']} is no longer on {ctx.get('remote')}")


async def agent_material(state: dict, sid: str, ctx: dict | None, repos: Repos, share: int = ASK_CHARS) -> str:
    who = describe(state, sid)
    if ctx is None:
        return f"### {who}\n(its context cannot be read)"
    parts = []
    for line in ctx["data"].splitlines():
        try:
            parts.extend(render_entry(json.loads(line)))
        except (json.JSONDecodeError, AttributeError):
            continue
    code = "no pushed code (its branch has no upstream on origin)"
    if ctx.get("commit"):
        branch = re.sub(r"^refs/heads/", f"{MIRROR_REMOTE}/", ctx.get("ref") or "")
        where = f"on branch {branch} now, at commit {ctx['commit']}"
        try:
            if not ctx.get("remote"):
                raise FreshRunError("its remote is unknown")
            repo = await repos.for_remote(ctx["remote"])
            commit = await snapshot_commit(repo, ctx)
            if commit != ctx["commit"]:
                where = (f"on branch {branch} now, at commit {commit} (its recorded commit {ctx['commit']} is no "
                         f"longer on the remote: the branch was rewritten since)")
            where += f", repository folder {repos.name(repo)}"
            base = None
            # origin/HEAD is missing in clones that were made with git init and a remote added later
            for default in (f"{MIRROR_REMOTE}/HEAD", f"{MIRROR_REMOTE}/main", f"{MIRROR_REMOTE}/master"):
                try:
                    base = (await git(repo, "merge-base", default, commit)).strip()
                    break
                except FreshRunError:
                    continue
            if base is None:
                code = f"code: {where} (pushed work only; its default branch is unknown here, so no diff is shown)"
            elif base != commit:
                diff = await git(repo, "diff", "--stat", "--patch", base, commit)
                code = (f"code: {where} (pushed work only). Its changes against the default branch:\n\n"
                        f"{clip(diff, min(CONTEXT_CHARS, share // 3)) or '(none)'}")
            else:
                code = f"code: {where} (pushed work only; no changes against the default branch)"
        except FreshRunError as e:
            code = f"code: {where}; it cannot be read here: {e}"
    head = f"### {who}\n{code}\n\nConversation:\n\n"
    return head + (conversation_text(parts, share - len(head)) or "(empty)")


async def run_claude(prompt: str, cwd: Path, config_dir: str | None, repos: list[str] = ()) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COLLAB_"))}
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
    args = ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
            "--permission-mode", "dontAsk", "--tools", "Read,Grep,Glob,Bash", "--allowedTools", *READ_TOOLS,
            *(f"Bash(git -C {repo} {command}:*)" for repo in repos for command in GIT_READ_COMMANDS)]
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

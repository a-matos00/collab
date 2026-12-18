from __future__ import annotations

"""GitHub through its own command line tool (gh): a private repository for a task's folder, teammates added to it as
they join, and their invitations accepted for them. Everything here is best effort: without gh, or signed out of it,
collab works as before and only code sharing is missing."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

AUTOPUSH = "collab.autopush"  # git config flag on repositories collab made or cloned: their commits are pushed for you
IGNORED = """# kept out of git by collab: secrets and what is rebuilt
.env
.env.*
*.pem
*.key
id_rsa*
id_ed25519*
node_modules/
.venv/
venv/
__pycache__/
dist/
build/
.DS_Store
"""
REPO_URL = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def gh(*args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def git(folder: Path, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def installed() -> bool:
    return shutil.which("gh") is not None


def login() -> str | None:
    """The GitHub login gh is signed in with, or None."""
    if not installed():
        return None
    try:
        r = gh("api", "user", "-q", ".login", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def repo_of(folder: str | Path) -> str | None:
    """owner/name of the folder's GitHub origin, or None."""
    try:
        r = git(Path(folder), "config", "--get", "remote.origin.url", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = REPO_URL.search(r.stdout.strip()) if r.returncode == 0 else None
    return m[1] if m else None


def repo_name(name: str) -> str:
    return re.sub(r"[^\w.-]+", "-", name).strip("-.") or "project"


def create(folder: Path, name: str) -> str:
    """Make folder a git repository with a first commit, create a private GitHub repository for it and push. Secrets
    and build output are kept out by a .gitignore when the folder has none. Returns owner/name."""
    if git(folder, "rev-parse", "--git-dir").returncode != 0:
        run(git(folder, "init", "-q", "-b", "main"))
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text(IGNORED)
    if git(folder, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        run(git(folder, "add", "-A"))
        who = [] if has_identity(folder) else ["-c", "user.name=collab", "-c", "user.email=collab@localhost"]
        run(git(folder, *who, "commit", "-q", "--allow-empty", "-m", "Start"))
    run(gh("repo", "create", repo_name(name), "--private", "--source", str(folder), "--remote", "origin", "--push",
           timeout=300))
    run(git(folder, "config", AUTOPUSH, "true"))
    repo = repo_of(folder)
    if not repo:
        raise RuntimeError("the repository was created, but the folder's origin is not on GitHub")
    return repo


def has_identity(folder: Path) -> bool:
    return git(folder, "config", "user.email").returncode == 0


def run(r: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"{r.args[0]} failed")
    return r


def add(repo: str, user: str) -> bool:
    """Give a teammate write access to the repository (GitHub sends them an invitation, which their collab accepts)."""
    try:
        r = gh("api", "-X", "PUT", f"repos/{repo}/collaborators/{user}", "-f", "permission=push", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def accept(repo: str) -> bool:
    """Accept a pending invitation to the repository. True when this login can use it (accepted now or before)."""
    try:
        r = gh("api", "user/repository_invitations", timeout=30)
        for invite in json.loads(r.stdout or "[]") if r.returncode == 0 else []:
            if invite.get("repository", {}).get("full_name", "").lower() == repo.lower():
                gh("api", "-X", "PATCH", f"user/repository_invitations/{invite['id']}", timeout=30)
        return gh("api", f"repos/{repo}", "-q", ".full_name", timeout=30).returncode == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def wait_for_access(repo: str, seconds: float = 45, poll: float = 3) -> bool:
    end = time.monotonic() + seconds
    while True:
        if accept(repo):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(poll)


def clone(repo: str, folder: Path) -> None:
    """Clone into folder when it is empty; the clone pushes its commits like the creator's."""
    run(gh("repo", "clone", repo, str(folder), timeout=600))
    run(git(folder, "config", AUTOPUSH, "true"))


def autopush(root: Path, env: dict | None = None) -> bool:
    """Push the current branch when this repository asked for it (collab made or cloned it) and it has commits the
    remote lacks. Only commits are pushed, never uncommitted changes."""
    if git(root, "config", "--get", AUTOPUSH, timeout=10).stdout.strip() != "true":
        return False
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=10).stdout.strip()
    if not branch:
        return False
    upstream = git(root, "rev-parse", "--abbrev-ref", "@{upstream}", timeout=10)
    if upstream.returncode == 0:
        ahead = git(root, "rev-list", "--count", "@{upstream}..HEAD", timeout=10).stdout.strip()
        if ahead in ("", "0"):
            return False
        args = ["push", "--quiet", "--no-verify"]
    else:
        args = ["push", "--quiet", "--no-verify", "-u", "origin", branch]
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})
    return r.returncode == 0

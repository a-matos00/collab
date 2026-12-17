"""What a conversation shares as context: compaction, the pushed code it points to, and how Ask AI reads that code."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import fresh
import sync
from conftest import ROOT

IDENT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **IDENT}).stdout.strip()


def user(text: str) -> str:
    return json.dumps({"type": "user", "message": {"content": text}})


def agent(text: str) -> str:
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def compact(text: str) -> str:
    return json.dumps({"type": "user", "isCompactSummary": True, "message": {"content": text}})


def lines(*entries: str) -> bytes:
    return ("\n".join(entries) + "\n").encode()


@pytest.fixture
def origin(tmp_path):
    """A bare origin with main and a pushed feature branch, and a working clone of it."""
    bare, work = tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(tmp_path, "init", "-q", str(work))
    git(work, "remote", "add", "origin", str(bare))
    (work / "x").write_text("a\n")
    git(work, "add", "x")
    git(work, "commit", "-qm", "init")
    git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
    git(work, "checkout", "-qb", "feat")
    (work / "x").write_text("a\nb\n")
    git(work, "commit", "-qam", "feature")
    git(work, "push", "-q", "-u", "origin", "feat")
    return bare, work


# compaction

def test_compaction_keeps_only_the_summary_and_what_follows():
    raw = lines(user("A"), agent("B"), compact("summary of A and B"), user("C"))
    records = [json.loads(r) for r in sync.conversation_lines(raw, {}).splitlines()]
    assert records == [{"role": "summary", "text": "summary of A and B"}, {"role": "developer", "text": "C"}]
    assert sync.compacted(raw) and not sync.compacted(lines(user("A"), agent("B")))


def test_a_conversation_started_after_making_a_task_is_linked_to_it(tmp_path, monkeypatch):
    import local
    sent = []

    def fake_request(method, route, body=None):
        sent.append((route, body))
        if route.endswith("/context/status"):
            return 404, {}
        return 200, {"key": "Refund flow", "url": "https://x/?task=t9"}

    monkeypatch.setattr(sync, "request", fake_request)
    monkeypatch.setattr(sync, "signed_in_user", lambda: {"id": "u"})
    monkeypatch.setattr(local, "base_url", lambda: "http://127.0.0.1:4100")
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("COLLAB_TASK", "t9")
    out = sync.session_start({"session_id": "s1", "source": "startup"}, False)
    assert out["systemMessage"].startswith("collab: linked to Refund flow")
    assert sent[-1] == ("/api/sessions/link", {"id": "s1", "task": "t9", "lazy": True,
                                                         "folder": str(tmp_path)})


@pytest.mark.parametrize("folder, launched, linked, message", [
    ({"known": True, "task": "t1", "name": "Refund flow"}, False, True, "collab: linked to Refund flow"),
    ({"known": False, "task": None}, False, False, None),
    ({"known": True, "task": None}, True, False, None),
])
def test_a_plain_claude_joins_collab_only_in_a_linked_folder(folder, launched, linked, message, tmp_path, monkeypatch):
    import local
    sent = []

    def fake_request(method, route, body=None):
        sent.append(route)
        if route.endswith("/context/status"):
            return 404, {}
        return 200, {"key": "Refund flow", "url": "https://x/?task=t1"}

    monkeypatch.setattr(sync, "request", fake_request)
    monkeypatch.setattr(sync, "signed_in_user", lambda: {"id": "u"})
    monkeypatch.setattr(local, "base_url", lambda: "http://127.0.0.1:4100")
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(local, "call", lambda m, r, b=None, timeout=None: (
        folder if r.startswith("/local/folder?") else pytest.fail(f"asked {r}")))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.delenv("COLLAB_TASK", raising=False)
    out = sync.session_start({"session_id": "s1", "source": "startup"}, False, launched=launched)
    assert ("/api/sessions/link" in sent) == linked
    assert out.get("systemMessage", "").startswith(message) if message else out == {}


def test_a_compaction_replaces_the_stored_context(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "STATE_DIR", tmp_path / "state")
    (tmp_path / "state").mkdir()
    sent = []
    monkeypatch.setattr(sync, "request", lambda method, route, body=None: sent.append(body) or (200, {}))
    transcript = tmp_path / "t.jsonl"
    first = lines(user("A"), agent("B"))
    transcript.write_bytes(first)
    s = sync.Sync({"id": "u", "name": "U"}, "s", transcript, tmp_path)
    s.state = {"generation": 1, "offset": len(first)}
    transcript.write_bytes(first + lines(compact("summary"), user("C")))
    assert s.upload()
    body = sent[-1]
    assert (body["generation"], body["offset"], body["end"]) == (2, 0, transcript.stat().st_size)
    assert [json.loads(r)["role"] for r in body["data"].splitlines()] == ["summary", "developer"]


@pytest.mark.parametrize("lite", [True, False])
def test_a_sync_asks_for_the_status_only_when_it_cannot_go_on_and_sends_nothing_empty(lite, tmp_path, monkeypatch):
    import local
    monkeypatch.setattr(sync, "STATE_DIR", tmp_path / "state")
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(local, "lite", lambda: lite)
    server = {"generation": 0, "end": 0, "format": sync.FORMAT}
    routes, conflict = [], []

    def fake_request(method, route, body=None):
        routes.append(route.rsplit("/", 1)[-1])
        if route.endswith("/status"):
            return 200, {"shared": True, "tasks": ["t"], **server}
        if conflict or body["generation"] != server["generation"] and body["offset"] or (
                body["generation"] == server["generation"] and body["offset"] != server["end"]):
            conflict.clear()
            return 409, {"detail": "conflict"}
        server.update(generation=body["generation"], end=body["end"])
        return 200, {}

    monkeypatch.setattr(sync, "request", fake_request)
    transcript = tmp_path / "t.jsonl"
    transcript.write_bytes(lines(user("A"), agent("B")))
    s = sync.Sync({"id": "u", "name": "U"}, "s", transcript, tmp_path)

    def run() -> list[str]:
        routes.clear()
        sync.run_locked(s)
        return list(routes)

    assert run() == ["status", "context"]
    transcript.write_bytes(transcript.read_bytes() + lines(user("C")))
    assert run() == (["context"] if lite else ["status", "context"])
    assert run() == ([] if lite else ["status"])  # nothing new: no empty chunk
    assert server["end"] == transcript.stat().st_size
    # the server has something else (e.g. sharing stopped and started again): the status says where to go on
    transcript.write_bytes(transcript.read_bytes() + lines(agent("D")))
    conflict.append(True)
    assert run() == (["context", "status", "context"] if lite else ["status", "context", "status", "context"])
    assert server["end"] == transcript.stat().st_size


# pushed code

def test_only_pushed_code_is_shared(origin, tmp_path, monkeypatch):
    bare, work = origin
    pushed = git(work, "rev-parse", "HEAD")
    (work / "x").write_text("unpushed\n")
    git(work, "commit", "-qam", "local only")
    (work / "x").write_text("uncommitted\n")
    monkeypatch.setattr(sync, "STATE_DIR", tmp_path / "state")
    s = sync.Sync({"id": "u", "name": "U"}, "s", tmp_path / "t.jsonl", work)
    assert s.code() == {"commit": pushed, "ref": "refs/heads/feat", "remote": str(bare)}


def test_a_branch_without_upstream_shares_no_code(origin, tmp_path, monkeypatch):
    _bare, work = origin
    git(work, "checkout", "-qb", "never-pushed")
    monkeypatch.setattr(sync, "STATE_DIR", tmp_path / "state")
    assert sync.Sync({"id": "u", "name": "U"}, "s", tmp_path / "t.jsonl", work).code() is None


def test_old_snapshot_refs_are_removed(origin, tmp_path, monkeypatch):
    bare, work = origin
    ref = "refs/mirror/u/s"
    git(work, "push", "-q", "origin", f"HEAD:{ref}")
    monkeypatch.setattr(sync, "STATE_DIR", tmp_path / "state")
    (tmp_path / "state").mkdir()
    s = sync.Sync({"id": "u", "name": "U"}, "s", tmp_path / "t.jsonl", work)
    s.state = {"mirror": {"commit": git(work, "rev-parse", "HEAD"), "root": str(work), "ref": ref}}
    s.code()
    assert "mirror" not in s.state
    assert ref not in git(bare, "for-each-ref", "--format=%(refname)")


# Ask AI reading code

@pytest.mark.parametrize("url", ["git@github.com:Org/repo.git", "https://user@github.com/Org/repo",
                                 "ssh://git@GitHub.com/Org/repo.git/"])
def test_remote_spellings_of_one_repository_match(url):
    assert fresh.remote_key(url) == "github.com/Org/repo"


STATE = {"users": {}, "sessions": {"s": {"owner": "u", "name": "agent"}}}


def material(origin, repos: fresh.Repos, commit: str) -> str:
    bare, _work = origin
    ctx = {"data": "", "commit": commit, "ref": "refs/heads/feat", "remote": str(bare)}
    return asyncio.run(fresh.agent_material(STATE, "s", ctx, repos))


def test_ask_ai_uses_a_clone_of_the_same_repository(origin, tmp_path):
    _bare, work = origin
    unrelated = tmp_path / "unrelated"
    git(tmp_path, "init", "-q", str(unrelated))
    git(unrelated, "remote", "add", "origin", str(tmp_path / "other.git"))
    repos = fresh.Repos([unrelated, work], tmp_path / "clones")
    text = material(origin, repos, git(work, "rev-parse", "HEAD"))
    assert "repository folder repo1" in text and "+b" in text
    assert repos.used() == {"repo1": work}


def test_ask_ai_clones_a_repository_it_does_not_have(origin, tmp_path):
    _bare, work = origin
    repos = fresh.Repos([], tmp_path / "clones")
    text = material(origin, repos, git(work, "rev-parse", "HEAD"))
    [clone] = repos.used().values()
    assert clone.parent == tmp_path / "clones" and "repository folder repo1" in text and "+b" in text
    assert asyncio.run(fresh.Repos([], tmp_path / "clones").for_remote(str(origin[0]))) == clone


def test_a_rewritten_branch_shows_its_current_commit(origin, tmp_path):
    bare, work = origin
    old = git(work, "rev-parse", "HEAD")
    git(work, "commit", "-q", "--amend", "-m", "rewritten")
    git(work, "push", "-qf", "origin", "feat")
    git(bare, "gc", "-q", "--prune=now")
    new = git(work, "rev-parse", "HEAD")
    text = material(origin, fresh.Repos([], tmp_path / "clones"), old)
    assert f"at commit {new}" in text and f"recorded commit {old} is no longer on the remote" in text


# Caddy beside the server

CADDY_EXIT = """
import os, signal, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from collab import https
https.caddy = lambda data_dir: Path(sys.argv[2])
proc = https.start("https://example.com", 8000, Path(sys.argv[3]))
time.sleep(0.3)
if sys.argv[4] == "shutdown":
    https.stopping.set()
os.kill(proc.pid, signal.SIGTERM)
time.sleep(https.STOP_GRACE_SECONDS + 1)
"""


@pytest.mark.parametrize("why, code", [("shutdown", 0), ("crash", 1)])
def test_caddy_stopping_ends_the_server_only_when_it_crashed(tmp_path, why, code):
    fake = tmp_path / "caddy"
    fake.write_text("#!/bin/sh\nexec sleep 30\n")
    fake.chmod(0o755)
    r = subprocess.run([sys.executable, "-c", CADDY_EXIT, str(ROOT), str(fake), str(tmp_path), why], timeout=30)
    assert r.returncode == code


# Ask AI's prompt stays within the model's context

def test_a_long_conversation_keeps_its_summary_and_newest_entries(monkeypatch):
    records = [{"role": "summary", "text": "what happened before"}] + [
        {"role": "developer", "text": f"step {i} " + "x" * 1000} for i in range(100)]
    ctx = {"data": "".join(json.dumps(r) + "\n" for r in records)}
    text = asyncio.run(fresh.agent_material(STATE, "s", ctx, fresh.Repos([], Path("/nonexistent")), 20_000))
    assert len(text) <= 20_000
    assert "what happened before" in text and "step 99 " in text and "step 0 " not in text
    assert "older entries left out to fit" in text


def test_the_chat_keeps_its_newest_messages():
    entries = [{"by": "u", "ai": False, "text": f"message {i} " + "y" * 1000} for i in range(100)]
    text = fresh.chat_text({"chat": {"entries": entries}}, {"users": {}})
    assert len(text) <= fresh.CHAT_CHARS + 100 and "message 99 " in text and "message 0 " not in text


def test_every_agent_gets_a_share_of_the_prompt():
    assert fresh.agent_share(1) == fresh.ASK_CHARS - fresh.CHAT_CHARS
    assert fresh.agent_share(4) * 4 <= fresh.ASK_CHARS
    assert fresh.agent_share(1000) == fresh.MIN_AGENT_CHARS


def test_ask_ai_reads_repositories_through_short_names(origin, tmp_path):
    _bare, work = origin
    spaced = tmp_path / "my projects" / "work"
    spaced.parent.mkdir()
    work.rename(spaced)
    repos = fresh.Repos([spaced], tmp_path / "clones")
    material(origin, repos, git(spaced, "rev-parse", "HEAD"))
    run = tmp_path / "run"
    run.mkdir()
    repos.link(run)
    assert git(run / "repo1", "rev-parse", "--show-toplevel") == str(spaced)


@pytest.mark.parametrize("prompt, linked", [("/resume", False), ("  /resume 1234", False), ("fix the bug", True)])
def test_a_slash_command_does_not_link_a_conversation(prompt, linked, monkeypatch):
    import io

    import local
    calls = []
    monkeypatch.setattr(local, "server_url", lambda: "https://collab.example.com")
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(local, "call", lambda method, route, body=None, timeout=None: calls.append(route) or {})
    monkeypatch.delenv("COLLAB_LAUNCHED", raising=False)
    monkeypatch.setattr(sys, "argv", ["sync.py", "prompt"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s1", "prompt": prompt})))
    sync.main()
    assert (calls == ["/local/prompted"]) is linked


def test_the_name_given_with_rename_in_claude_code_is_read_from_the_transcript():
    lines = [{"type": "user", "message": {"content": "hi"}},
             {"type": "custom-title", "customTitle": "first", "sessionId": "s"},
             {"type": "custom-title", "customTitle": "  Webhooks ", "sessionId": "s"}]
    raw = "\n".join(json.dumps(x) for x in lines).encode()
    assert sync.custom_title(raw) == "Webhooks"
    assert sync.custom_title(b'{"type": "user"}') is None

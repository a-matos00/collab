"""The `collab` command's parsing and team commands, and the redaction of secrets from published context."""

import pytest
import sync

from collab import launcher

# ---------- secrets never leave the laptop in published context ----------

SECRETS = {
    "aws key id": "AKIAABCDEFGHIJKLMNOP",
    "github token": "ghp_" + "a1B2" * 9,
    "gitlab token": "glpat-" + "x" * 20,
    "slack token": "xoxb-1234567890-abcdef",
    "google key": "AIza" + "B" * 35,
    "stripe key": "sk_live_" + "c" * 24,
    "anthropic key": "sk-ant-" + "d" * 30,
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlc2lnbmF0dXJl",
    "atlassian token": "ATATT3" + "e" * 110,
}


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_known_token_formats_are_redacted(name):
    out = sync.redact_text(f"use {SECRETS[name]} here")
    assert SECRETS[name] not in out and sync.REDACTED in out and out.startswith("use ")


def test_secrets_in_context_are_redacted():
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----"
    cases = {
        key: [],
        "postgres://app:hunter2secret@db:5432/app": ["postgres://app:", "@db:5432/app"],
        "export DATABASE_PASSWORD=correcthorsebattery": ["export DATABASE_PASSWORD="],
        'config = {"apiKey": "k3y-v4lue-long"}': ['"apiKey": "'],
        "collab-invite:https://collab.example.com/abc#" + "s" * 43: ["collab-invite:https://collab.example.com/abc#"],
    }
    for text, kept in cases.items():
        out = sync.redact_text(text)
        assert sync.REDACTED in out, text
        assert all(k in out for k in kept), (text, out)
        assert not any(secret in out for secret in ("hunter2secret", "correcthorsebattery", "k3y-v4lue-long",
                                                    "b3BlbnNzaC1rZXktdjEAAAAA", "s" * 43)), out


def test_ordinary_text_is_kept():
    for text in ("the token expires after 30 days", 'password = ""', "commit 3f9a2c1d4e5b6a7c8d9e0f1a2b3c4d5e6f7a8b9c",
                 "TOKEN_SECONDS = 600", "see https://example.com/docs#secrets"):
        assert sync.redact_text(text) == text


# ---------- the collab command ----------


def test_options_and_invite_links():
    args = ["--port", "4001", "--host", "0.0.0.0"]
    assert launcher.option(args, "--port") == "4001" and args == ["--host", "0.0.0.0"]
    assert launcher.option(args, "--data") is None
    with pytest.raises(SystemExit):
        launcher.option(["--port"], "--port")
    assert launcher.invite_server("collab-invite:https://collab.example.com/abc123#secret") == "https://collab.example.com"


def test_project_query():
    assert launcher.project_query("pay") == "project = PAY"
    assert launcher.project_query("PAY, web") == "project in (PAY, WEB)"
    assert launcher.project_query("project = PAY AND labels = backend") == "project = PAY AND labels = backend"


def test_read_settings(tmp_path):
    f = tmp_path / "server.env"
    assert launcher.read_settings(f) == {}
    f.write_text("# saved by collab server\nA=1\nB=x=y\n\n")
    assert launcher.read_settings(f) == {"A": "1", "B": "x=y"}


class Gateway:
    """The gateway's local API as the commands call it."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, route, body=None, timeout=60):
        self.calls.append((method, route, body))
        if route == "/local/team":
            return {"id": "t1", "name": "Payments", "keyVersion": 1, "members": [
                {"id": "acc-ana", "name": "Ana", "email": "ana@example.com", "admin": True, "devices": []},
                {"id": "acc-ben", "name": "Ben", "email": "Ben@Example.com", "admin": False, "devices": []}],
                "untrusted": [], "invites": []}
        if route == "/local/remove":
            return {"removed": ["d2"], "keyVersion": 2}
        return {}


@pytest.fixture
def gateway(monkeypatch):
    g = Gateway()
    monkeypatch.setattr(launcher, "call", g)
    return g


def test_team_commands_call_the_gateway(gateway, monkeypatch, capsys):
    launcher.command(["admin", "ben@example.com"])
    launcher.command(["admin", "ben@example.com", "--remove"])
    launcher.command(["remove", "ben@example.com"])
    launcher.command(["remove", "--device", "d9"])
    sent = [(r, b) for _m, r, b in gateway.calls if r != "/local/team"]
    assert sent == [("/local/admins", {"user": "acc-ben", "admin": True}),
                    ("/local/admins", {"user": "acc-ben", "admin": False}),
                    ("/local/remove", {"user": "acc-ben"}), ("/local/remove", {"device": "d9"})]
    with pytest.raises(SystemExit, match="not a member"):
        launcher.command(["admin", "cleo@example.com"])
    launcher.command(["team", "show"])
    assert "Ana <ana@example.com>  admin" in capsys.readouterr().out


def test_leaving_and_deleting_need_a_typed_yes_in_a_terminal(gateway, monkeypatch):
    monkeypatch.setattr(launcher, "interactive", lambda: False)
    for args in (["leave"], ["team", "delete"], ["account", "delete"]):
        with pytest.raises(SystemExit, match="in a terminal"):
            launcher.command(args)
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    answers = iter(["no", "yes", "yes", "yes"])
    monkeypatch.setattr("builtins.input", lambda _label: next(answers))
    launcher.command(["leave"])  # answered no: nothing happens
    launcher.command(["leave"])
    launcher.command(["team", "delete"])
    launcher.command(["account", "delete"])
    sent = [(r, b) for _m, r, b in gateway.calls if r != "/local/team"]
    assert sent == [("/local/leave", {"team": "t1"}), ("/local/team/delete", {"team": "t1"}),
                    ("/local/account/delete", None)]


def test_unknown_commands_show_the_usage():
    with pytest.raises(SystemExit) as stopped:
        launcher.command(["team", "rename"])
    assert "collab account delete" in str(stopped.value)


def test_server_command_creates_the_key_once(tmp_path, monkeypatch):
    from collab.server import config

    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "server.env")
    monkeypatch.setattr(config, "DEFAULT_KEY_FILE", tmp_path / "server.key")
    for name in ("COLLAB_SERVER_KEY", "COLLAB_SERVER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLLAB_ATLASSIAN_CLIENT_ID", "id")
    monkeypatch.setenv("COLLAB_ATLASSIAN_CLIENT_SECRET", "secret")
    started = []
    monkeypatch.setattr("collab.server.main", started.append)
    launcher.server_command(["server", "--port", "4001"])
    key = (tmp_path / "server.key").read_text()
    launcher.server_command(["server"])
    assert started == [["--port", "4001"], []] and (tmp_path / "server.key").read_text() == key

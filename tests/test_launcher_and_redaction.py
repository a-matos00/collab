import os
import subprocess

import pytest
import sync

from collab import launcher


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    opened = []
    monkeypatch.setattr(launcher, "open_task_page", opened.append)
    return opened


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
    launcher.command(["leave"])
    launcher.command(["leave"])
    launcher.command(["team", "delete"])
    launcher.command(["account", "delete"])
    sent = [(r, b) for _m, r, b in gateway.calls if r != "/local/team"]
    assert sent == [("/local/leave", {"team": "t1"}), ("/local/team/delete", {"team": "t1"}),
                    ("/local/account/delete", None)]


def test_lite_tasks_are_created_from_the_terminal(monkeypatch, capsys):
    import local
    calls = []

    def fake_call(method, route, body=None, timeout=60):
        calls.append((route, body))
        if route == "/api/tasks":
            return {"id": "t9", "name": body["name"]}
        return {"link": "https://collab.example.com/abcdefghijkmnpqr"} if route == "/local/invites" else {}

    monkeypatch.setattr(launcher, "call", fake_call)
    monkeypatch.setattr(local, "lite", lambda: True)
    launcher.command(["task", "new", "Refund", "flow"])
    assert calls == [("/api/tasks", {"name": "Refund flow"}), ("/local/invites", {"task": "t9", "for": ""})]
    out = capsys.readouterr().out
    assert "Created task Refund flow" in out and "https://collab.example.com/abcdefghijkmnpqr" in out
    with pytest.raises(SystemExit, match="task new NAME"):
        launcher.command(["task"])
    monkeypatch.setattr(local, "lite", lambda: False)
    with pytest.raises(SystemExit, match="Jira"):
        launcher.command(["task", "new", "x"])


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
    monkeypatch.setenv("COLLAB_PUBLIC_URL", "https://collab.example.com")
    started = []
    monkeypatch.setattr("collab.server.main", started.append)
    launcher.server_command(["server", "--port", "4001"])
    key = (tmp_path / "server.key").read_text()
    launcher.server_command(["server"])
    assert started == [["--port", "4001"], []] and (tmp_path / "server.key").read_text() == key


def test_server_first_start_asks_for_the_address_and_credentials(tmp_path, monkeypatch):
    from collab.server import config

    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "server.env")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "DEFAULT_KEY_FILE", tmp_path / "server.key")
    for name in ("COLLAB_SERVER_KEY", "COLLAB_SERVER_KEY_FILE", "COLLAB_PUBLIC_URL", "COLLAB_ATLASSIAN_CLIENT_ID",
                 "COLLAB_ATLASSIAN_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["http://collab.example.com", "https://collab.example.com/", "the-id", "the-secret"])
    monkeypatch.setattr(launcher, "ask", lambda prompt, default=None, required=True, secret=False: next(answers))
    monkeypatch.setattr("collab.server.main", lambda args: None)
    launcher.server_command(["server"])
    assert launcher.read_settings(tmp_path / "server.env") == {
        "COLLAB_PUBLIC_URL": "https://collab.example.com", "COLLAB_ATLASSIAN_CLIENT_ID": "the-id",
        "COLLAB_ATLASSIAN_CLIENT_SECRET": "the-secret"}
    assert oct((tmp_path / "server.env").stat().st_mode & 0o777) == "0o600"


def test_lite_server_first_start_asks_only_for_the_address(tmp_path, monkeypatch):
    from collab.server import config

    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "server.env")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "DEFAULT_KEY_FILE", tmp_path / "server.key")
    for name in ("COLLAB_SERVER_KEY", "COLLAB_SERVER_KEY_FILE", "COLLAB_PUBLIC_URL", "COLLAB_ATLASSIAN_CLIENT_ID",
                 "COLLAB_ATLASSIAN_CLIENT_SECRET", "COLLAB_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(launcher, "lan_address", lambda: "192.168.1.20")
    asked = []
    monkeypatch.setattr(launcher, "ask", lambda prompt, default=None, required=True, secret=False:
                        asked.append(default) or default)
    started = []
    monkeypatch.setattr("collab.server.main", started.append)
    launcher.server_command(["server", "--lite", "--host", "0.0.0.0"])
    assert asked == ["https://192.168.1.20:4000"] and started == [["--host", "0.0.0.0"]]
    assert launcher.read_settings(tmp_path / "server.env") == {
        "COLLAB_MODE": "lite", "COLLAB_PUBLIC_URL": "https://192.168.1.20:4000"}

    monkeypatch.delenv("COLLAB_MODE")
    monkeypatch.delenv("COLLAB_PUBLIC_URL")
    launcher.server_command(["server"])
    assert started[-1] == [] and len(asked) == 1
    (tmp_path / "server.env").write_text("COLLAB_PUBLIC_URL=https://collab.example.com\n")
    monkeypatch.delenv("COLLAB_MODE")
    monkeypatch.delenv("COLLAB_PUBLIC_URL")
    with pytest.raises(SystemExit, match="full mode"):
        launcher.server_command(["server", "--lite"])

    (tmp_path / "server.env").write_text("COLLAB_MODE=lite\nCOLLAB_PUBLIC_URL=http://192.168.1.20:4000\n")
    monkeypatch.delenv("COLLAB_MODE", raising=False)
    monkeypatch.delenv("COLLAB_PUBLIC_URL", raising=False)
    launcher.server_command(["server"])
    assert launcher.read_settings(tmp_path / "server.env")["COLLAB_PUBLIC_URL"] == "https://192.168.1.20:4000"
    assert len(asked) == 1


def test_invite_links_carry_the_server_certificate_pin():
    link = "collab-invite:https://192.168.1.20:4000/abc123?pin=" + "p" * 43 + "#" + "s" * 43
    assert launcher.invite_server(link) == "https://192.168.1.20:4000?pin=" + "p" * 43
    out = sync.redact_text(link)
    assert "s" * 43 not in out and sync.REDACTED in out and out.startswith(link.split("#")[0] + "#")


def test_collab_lite_keeps_its_own_server_settings_and_laptop_profile(tmp_path, monkeypatch):
    from collab.server import config

    monkeypatch.setattr(launcher, "lite_only", False)
    for name in ("SETTINGS_FILE", "CONFIG_DIR", "DEFAULT_KEY_FILE"):
        monkeypatch.setattr(config, name, getattr(config, name))
    monkeypatch.setattr(config, "LITE_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "LITE_DATA_DIR", tmp_path / "data")
    for name in ("COLLAB_SERVER_KEY", "COLLAB_SERVER_KEY_FILE", "COLLAB_PUBLIC_URL", "COLLAB_MODE",
                 "COLLAB_DATABASE_URL", "COLLAB_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(launcher, "lan_address", lambda: "192.168.1.20")
    monkeypatch.setattr(launcher, "ask", lambda prompt, default=None, required=True, secret=False: default)
    started = []
    monkeypatch.setattr("collab.server.main", started.append)
    monkeypatch.setattr("sys.argv", ["collab-lite", "server", "--host", "0.0.0.0"])
    launcher.main_lite()
    assert started == [["--host", "0.0.0.0", "--database", f"sqlite+aiosqlite:///{tmp_path / 'data' / 'collab.db'}"]]
    assert launcher.read_settings(tmp_path / "config" / "server.env") == {
        "COLLAB_MODE": "lite", "COLLAB_PUBLIC_URL": "https://192.168.1.20:4000"}
    assert (tmp_path / "config" / "server.key").exists()

    commands = []
    monkeypatch.setattr(launcher, "command", commands.append)
    monkeypatch.setattr("sys.argv", ["collab-lite", "status"])
    launcher.main_lite()
    assert commands == [["status"]] and os.environ["COLLAB_PROFILE"] == "lite"


def test_lite_server_installs_as_a_service_that_restarts(tmp_path, monkeypatch, capsys):
    import subprocess

    from collab import service as services
    from collab.server import config, tls

    monkeypatch.setattr(launcher, "lite_only", False)
    for name in ("SETTINGS_FILE", "CONFIG_DIR", "DEFAULT_KEY_FILE"):
        monkeypatch.setattr(config, name, getattr(config, name))
    monkeypatch.setattr(config, "LITE_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "LITE_DATA_DIR", tmp_path / "data")
    for name in ("COLLAB_SERVER_KEY", "COLLAB_SERVER_KEY_FILE", "COLLAB_PUBLIC_URL", "COLLAB_MODE",
                 "COLLAB_DATABASE_URL", "COLLAB_TLS_CERT", "COLLAB_TLS_KEY", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(launcher, "ask", lambda prompt, default=None, required=True, secret=False:
                        "https://collab.example.com:4000")
    monkeypatch.setattr("collab.server.main", lambda args: pytest.fail("install must not run the server itself"))
    commands, live = [], []
    monkeypatch.setattr(services, "run", lambda *c, check=True: commands.append(c) or
                        subprocess.CompletedProcess(c, 0, "no\n" if "show-user" in c else "", ""))
    monkeypatch.setattr(services, "healthy", lambda host, port, https, wait=20: live.append((host, port, https, wait))
                        or wait != 0)
    tool = tmp_path / "bin" / "collab-lite"
    tool.parent.mkdir()
    tool.touch()
    monkeypatch.setattr("sys.argv", [str(tool), "server", "install"])
    launcher.main_lite()

    unit = (tmp_path / "home" / ".config" / "systemd" / "user" / "collab-lite-server.service").read_text()
    assert f"ExecStart={tool} server --database " in unit
    assert "--host 0.0.0.0" in unit and "Restart=always" in unit and "WantedBy=default.target" in unit
    assert ("systemctl", "--user", "enable", "collab-lite-server") in commands
    assert ("systemctl", "--user", "restart", "collab-lite-server") in commands
    assert any(c[:2] == ("loginctl", "enable-linger") for c in commands)
    assert live == [("127.0.0.1", 4000, True, 0), ("127.0.0.1", 4000, True, 20)]
    pin = tls.fingerprint((tmp_path / "config" / "tls-cert.pem").read_text())
    assert f"https://collab.example.com:4000?pin={pin}" in capsys.readouterr().out

    commands.clear()
    monkeypatch.setattr("sys.argv", [str(tool), "server", "status"])
    launcher.main_lite()
    assert commands == [("systemctl", "--user", "is-active", "--quiet", "collab-lite-server")]
    assert f"?pin={pin}" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", [str(tool), "server", "uninstall"])
    launcher.main_lite()
    assert not (tmp_path / "home" / ".config" / "systemd" / "user" / "collab-lite-server.service").exists()
    assert (tmp_path / "config" / "server.key").exists() and (tmp_path / "config" / "tls-cert.pem").exists()
    monkeypatch.setattr("sys.argv", [str(tool), "server", "status"])
    with pytest.raises(SystemExit, match="not installed as a service"):
        launcher.main_lite()


def test_joining_with_a_link_sets_up_a_laptop_without_collab(monkeypatch):
    import local

    link = "https://collab.example.com/k7qx2m" + "pa9wz3hfn4"
    assert launcher.invite_server(link) == "https://collab.example.com"
    monkeypatch.setattr(local, "server_url", lambda: None)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    prepared, linked, started = [], [], []
    monkeypatch.setattr(launcher, "prepare", prepared.append)
    monkeypatch.setattr(launcher, "command", lambda args: pytest.fail("join on a new laptop sets it up first"))
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(launcher, "is_project", lambda folder: True)
    monkeypatch.setattr(launcher, "choose_folder_task", linked.append)
    monkeypatch.setattr(launcher, "started_task", None)
    monkeypatch.setattr(launcher.os, "execvp", lambda name, argv: started.append(argv))
    # the one-line install runs `collab-lite LINK`; `collab-lite join LINK` does the same
    for argv in (["collab-lite", link], ["collab-lite", "join", link]):
        monkeypatch.setattr("sys.argv", argv)
        launcher.main_lite()
    assert prepared == [link, link] and len(linked) == 2 and started == [["claude"], ["claude"]]


def test_a_gateway_that_stops_at_once_says_why(tmp_path, monkeypatch):
    import subprocess
    import time

    import local
    monkeypatch.setattr(local, "LOG_FILE", tmp_path / "gateway.log")
    monkeypatch.setattr(local, "base_url", lambda: None)
    monkeypatch.setattr(local, "server_url", lambda: "http://192.168.1.20:4000")
    monkeypatch.setattr(local, "private_dir", lambda: None)
    monkeypatch.setattr(local, "local_token", lambda: "t")
    (tmp_path / "gateway.log").write_text("collab gateway: an older run\n")
    message = "collab gateway: the server address must be https (http only for localhost)"
    real_popen = subprocess.Popen
    monkeypatch.setattr(local.subprocess, "Popen", lambda *a, stdout, **k: real_popen(["echo", message], stdout=stdout))
    started = time.monotonic()
    with pytest.raises(local.GatewayError, match=r"stopped: the server address must be https"):
        local.ensure()
    assert time.monotonic() - started < 5


class LiteGateway:
    """What the launcher asks the gateway in lite mode, with two tasks and no folder linked yet."""

    def __init__(self):
        self.calls, self.folders = [], {}

    def __call__(self, method, route, body=None, timeout=60):
        self.calls.append((method, route, body))
        if route == "/local/status":
            return {"signedIn": True, "user": {"id": "u1", "name": "Ana"}}
        if route == "/api/state":
            return {"tasks": [{"id": "t1", "name": "Refund flow", "members": ["u1"]},
                              {"id": "t2", "name": "Invoices", "members": ["u1"]}]}
        if route.startswith("/local/folder?"):
            return {"known": False, "task": None}
        if route == "/local/folder":
            self.folders[body["path"]] = body["task"]
            return {"saved": True}
        if route == "/api/tasks":
            return {"id": "t3", "name": body["name"]}
        if route == "/local/invites":
            return {"link": "https://collab.example.com/abcdefghijkmnpqr"}
        return {}


@pytest.mark.parametrize("answer, task", [("2", "t2"), ("p", None), ("Payouts v2", "t3")])
def test_a_new_project_folder_is_asked_once_for_its_task(answer, task, monkeypatch, tmp_path, capsys):
    gateway = LiteGateway()
    monkeypatch.setattr(launcher, "call", gateway)
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    monkeypatch.setattr(launcher, "started_task", None)
    for name in ("created", "joined", "pending_invite"):
        monkeypatch.setattr(launcher, name, None)
    monkeypatch.setattr(launcher, "open_task_page", lambda task: False)
    monkeypatch.setattr("builtins.input", lambda _label: answer)
    launcher.choose_folder_task(tmp_path)
    assert gateway.folders == {str(tmp_path): task} and launcher.started_task == task
    # the invite link comes at the end, just before Claude starts, so it is not lost among the questions
    assert "abcdefghijkmnpqr" not in capsys.readouterr().out
    launcher.welcome()
    out = capsys.readouterr().out
    if task == "t3":
        assert "You're in. Payouts v2 is live." in out and "https://collab.example.com/abcdefghijkmnpqr" in out
    else:
        assert out == ""  # an existing task linked, or a private folder: nothing more to say


def test_a_folder_linked_before_is_not_asked_again(monkeypatch, tmp_path):
    gateway = LiteGateway()
    monkeypatch.setattr(launcher, "call", lambda m, r, b=None, timeout=60: (
        {"known": True, "task": "t1"} if r.startswith("/local/folder?") else gateway(m, r, b)))
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    monkeypatch.setattr(launcher, "started_task", None)
    monkeypatch.setattr("builtins.input", lambda _label: pytest.fail("asked again"))
    launcher.choose_folder_task(tmp_path)
    assert launcher.started_task is None


def test_the_server_address_alone_sets_up_a_laptop_and_starts_a_task(monkeypatch, tmp_path):
    import local
    gateway = LiteGateway()
    gateway_state = gateway.__call__
    monkeypatch.setattr(launcher, "call", lambda m, r, b=None, timeout=60: (
        {"tasks": []} if r == "/api/state" else gateway_state(m, r, b)))
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    monkeypatch.setattr(launcher, "started_task", None)
    monkeypatch.setattr(launcher, "plugin_installed", lambda: False)
    monkeypatch.setattr(local, "server_url", lambda: None)
    monkeypatch.setattr(local, "lite", lambda: True)
    servers = []
    monkeypatch.setattr(launcher, "setup", lambda args, sign_in=True: servers.append(args))
    monkeypatch.setattr("builtins.input", lambda _label: "Refund flow")
    launcher.prepare("https://collab.example.com")
    assert servers == [["--server", "https://collab.example.com"]]
    assert ("POST", "/api/tasks", {"name": "Refund flow"}) in gateway.calls and launcher.started_task == "t3"


def test_plain_claude_uses_the_lite_setup(tmp_path, monkeypatch):
    import local
    monkeypatch.setattr(local, "STATE_ROOT", tmp_path)
    assert local.default_profile() == "default"
    (tmp_path / "lite").mkdir()
    (tmp_path / "lite" / "config.json").write_text("{}")
    assert local.default_profile() == "lite"


def test_refresh_plugin_updates_an_old_plugin_once(monkeypatch):
    calls, stopped = [], []

    def fake_claude(*args, **kwargs):
        calls.append(args)
        out = f"Collab (collab) {version[0]}\n" if args[:2] == ("plugin", "details") else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    import local
    version = ["0.0.1"]
    monkeypatch.setattr(launcher, "claude", fake_claude)
    monkeypatch.setattr(local, "stop", lambda: stopped.append(1))
    launcher.plugin_stamp().unlink(missing_ok=True)
    launcher.refresh_plugin()
    assert ("plugin", "update", launcher.PLUGIN) in [c[:3] for c in calls] and stopped == [1]
    # once Claude Code has this version, later starts do not ask Claude Code again (a second each time)
    calls.clear()
    version[0] = launcher.plugin_version()
    launcher.refresh_plugin()
    assert launcher.plugin_installed() and calls == [] and stopped == [1]
    # a laptop updated before the stamp existed is asked once
    launcher.plugin_stamp().unlink()
    launcher.refresh_plugin()
    launcher.refresh_plugin()
    assert calls == [("plugin", "details", launcher.PLUGIN)] and stopped == [1]


def test_claude_code_downloads_while_collab_asks_its_questions(monkeypatch, tmp_path):
    """The one-line install hands its Claude Code download to collab, which waits for it only before the plugin."""
    calls = []
    monkeypatch.setattr(launcher, "claude", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(launcher, "claude_version", lambda: launcher.MIN_CLAUDE)
    monkeypatch.setattr(launcher.shutil, "which", lambda name: f"/bin/{name}")
    log = tmp_path / "claude.log"
    log.write_text("Downloading…\nInstalled\n")
    download = subprocess.Popen(["sh", "-c", "exit 0"])
    monkeypatch.setenv("COLLAB_CLAUDE_INSTALL", f"{download.pid} {log}")
    monkeypatch.setattr(launcher, "installing_claude", launcher.claude_download())
    assert "COLLAB_CLAUDE_INSTALL" not in os.environ and not launcher.plugin_installed() and calls == []
    assert launcher.prepare_claude() == "Claude Code installed" and not log.exists()
    # just installed: the marketplace is added and the plugin installed, nothing more
    assert [c[:2] for c in calls] == [("plugin", "marketplace"), ("plugin", "install")]

    log.write_text("line\n" * 20 + "curl: (6) Could not resolve host\n")
    failed = subprocess.Popen(["sh", "-c", "exit 1"])
    monkeypatch.setattr(launcher, "installing_claude", (failed.pid, log))
    with pytest.raises(SystemExit) as e:
        launcher.prepare_claude()
    assert "could not install Claude Code" in str(e.value) and "Could not resolve host" in str(e.value)


def test_a_git_name_is_used_without_asking(monkeypatch, capsys):
    import local
    sent = []

    def gateway(method, route, body=None, timeout=60):
        sent.append((route, body))
        if route == "/local/status":
            return {"signedIn": False}
        return {"user": {"id": "u1", "name": body["name"]}}

    monkeypatch.setattr(launcher, "call", gateway)
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(launcher, "interactive", lambda: False)  # no terminal needed: there is nothing to ask
    monkeypatch.setattr(launcher, "git_name", lambda: "Ana Matos")
    monkeypatch.setattr("builtins.input", lambda _label: pytest.fail("asked for a name git already has"))
    launcher.login()
    assert sent[-1] == ("/local/register", {"name": "Ana Matos"}) and "You are Ana Matos" in capsys.readouterr().out
    monkeypatch.setattr(launcher, "git_name", lambda: None)
    with pytest.raises(SystemExit, match="in a terminal"):
        launcher.login()
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    monkeypatch.setattr(launcher, "account_name", lambda: "am")
    monkeypatch.setattr("builtins.input", lambda _label: "")  # Enter takes the suggestion
    launcher.login()
    assert sent[-1] == ("/local/register", {"name": "am"})


def test_an_invite_for_a_server_with_its_own_certificate_is_one_line_to_paste(tmp_path, monkeypatch):
    import local
    from collab import https
    from collab.server import tls

    cert, _key, _made = tls.ensure_certificate(tmp_path, "192.168.1.20")
    monkeypatch.setattr(local, "CERT_FILE", cert)
    link = "collab-invite:https://192.168.1.20:4000/abc123?pin=" + "p" * 43 + "#" + "s" * 43
    spki = https.spki_pin(cert.read_text())
    assert launcher.invite_text(link) == (f"curl -fsSLk --pinnedpubkey sha256//{spki} "
                                          f"https://192.168.1.20:4000/install.sh | sh -s -- '{link}'")
    assert launcher.invite_text("https://collab.example.com/k7qx2mpa9wz3hfn4") == \
        "https://collab.example.com/k7qx2mpa9wz3hfn4"


def test_nothing_is_animated_or_copied_outside_a_terminal(capsys):
    with launcher.spinning("Working"):
        pass
    assert launcher.copy_to_clipboard("secret") is False and capsys.readouterr().out == ""
    job = launcher.Job(lambda: sys_exit("collab-lite: failed"))
    with pytest.raises(SystemExit, match="failed"):
        job.result()


def sys_exit(message):
    raise SystemExit(message)


def test_status_says_in_one_look_whether_everything_works(monkeypatch, capsys):
    import local
    monkeypatch.setattr(local, "server_url", lambda: "https://collab.example.com")
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(local, "alive", lambda base: True)
    monkeypatch.setattr(local, "ensure", lambda: "http://127.0.0.1:4100")
    state = {"/local/status": {"signedIn": True, "user": {"name": "Ana"}, "teams": [{"id": "t1", "name": "Refund flow"}]},
             "/local/folder": {"known": True, "task": "t1", "name": "Refund flow"}}
    monkeypatch.setattr(local, "call", lambda method, route, body=None, timeout=30: state[route.split("?")[0]])
    monkeypatch.setattr(launcher, "check_server", lambda: (True, "https://collab.example.com", ""))
    monkeypatch.setattr(launcher, "check_claude", lambda: (True, "2.1.90", ""))
    monkeypatch.setattr(launcher, "check_github", lambda: (None, "gh not installed", ""))
    launcher.show_status()
    out = capsys.readouterr().out
    assert "✓ Keychain" in out and "linked to Refund flow" in out and "Everything works." in out

    def stopped():
        raise local.GatewayError("collab gateway: no OS keychain is available")
    monkeypatch.setattr(local, "ensure", stopped)
    monkeypatch.setattr(launcher, "check_claude", lambda: (False, "2.0.1", "collab needs 2.1.80 or later: claude update"))
    with pytest.raises(SystemExit):
        launcher.show_status()
    out = capsys.readouterr().out
    assert "✗ Keychain" in out and "claude update" in out and "Not working: Gateway, Keychain, Claude Code." in out


def test_help_and_version_do_not_start_anything(monkeypatch, capsys):
    monkeypatch.setattr(launcher, "prepare", lambda given=None: pytest.fail("help must not set anything up"))
    for argv in (["collab-lite", "--help"], ["collab-lite", "--version"]):
        monkeypatch.setattr("sys.argv", argv)
        launcher.main_lite()
    out = capsys.readouterr().out
    assert "collab-lite invite" in out and "collab-lite status" in out and "(plugin " in out


def test_agents_may_not_make_collab_lite_invites():
    import json
    import sys as system

    from conftest import PLUGIN
    for command, refused in (("collab-lite invite", True), ("collab-lite task new X", True),
                             ("collab-lite status", False), ("collaborate invite", False)):
        r = subprocess.run([system.executable, str(PLUGIN / "guard.py")], capture_output=True, text=True,
                           check=True, input=json.dumps({"tool_input": {"command": command}}))
        assert ("deny" in r.stdout) == refused, command

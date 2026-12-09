"""The collab server as a background service of this user: it starts at boot and restarts after a crash. systemd on
Linux, launchd on macOS; no root needed."""
import getpass
import os
import plistlib
import shlex
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ACTIONS = ("install", "uninstall", "status", "logs")
# settings the server reads from the environment that name places, not secrets; the service gets them as they are now
PASSED_ENV = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "COLLAB_DATABASE_URL", "COLLAB_SERVER_KEY_FILE", "COLLAB_TLS_CERT",
              "COLLAB_TLS_KEY", "COLLAB_ACME_CA", "COLLAB_ACME_CA_ROOT", "COLLAB_HTTP_PORT", "COLLAB_HTTPS_PORT",
              "COLLAB_INSTALL_SOURCE", "COLLAB_MAX_TEAM_MEMBERS", "COLLAB_RETENTION_DAYS")
HEALTH_WAIT_SECONDS = 20


class Service:
    def __init__(self, name: str, cli: str):
        self.name, self.cli = name, cli
        if sys.platform.startswith("linux"):
            self.kind = "systemd"
            self.file = Path.home() / ".config" / "systemd" / "user" / f"{name}.service"
        elif sys.platform == "darwin":
            self.kind = "launchd"
            self.label = f"collab.{name}"
            self.file = Path.home() / "Library" / "LaunchAgents" / f"{self.label}.plist"
            self.log = Path.home() / "Library" / "Logs" / f"{name}.log"
            self.domain = f"gui/{os.getuid()}"
        else:
            sys.exit(f"{cli}: running the server as a service needs Linux (systemd) or macOS (launchd); start it with "
                     f"`{cli} server` instead")

    def installed(self) -> bool:
        return self.file.exists()

    def install(self, command: list[str], env: dict[str, str]) -> None:
        env = {k: os.environ[k] for k in PASSED_ENV if os.environ.get(k)} | env | {"PYTHONUNBUFFERED": "1"}
        self.file.parent.mkdir(parents=True, exist_ok=True)
        if self.kind == "systemd":
            escape = lambda text: text.replace("%", "%%")
            lines = ["[Unit]", f"Description={self.name} (started by {self.cli} server install)", "",
                     "[Service]", f"ExecStart={escape(shlex.join(command))}",
                     *(f"Environment={escape(shlex.quote(f'{k}={v}'))}" for k, v in env.items()),
                     "Restart=always", "RestartSec=5", "", "[Install]", "WantedBy=default.target", ""]
            self.file.write_text("\n".join(lines))
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "enable", self.name)
            run("systemctl", "--user", "restart", self.name)
        else:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_bytes(plistlib.dumps({
                "Label": self.label, "ProgramArguments": command, "EnvironmentVariables": env, "RunAtLoad": True,
                "KeepAlive": True, "StandardOutPath": str(self.log), "StandardErrorPath": str(self.log)}))
            run("launchctl", "bootout", f"{self.domain}/{self.label}", check=False)
            run("launchctl", "bootstrap", self.domain, str(self.file))

    def keep_running_after_logout(self) -> str | None:
        """systemd stops a user's services when they log out unless lingering is on. Returns a problem, or None."""
        if self.kind != "systemd":
            return "macOS runs it while you are logged in (after a restart: once you log in)"
        user = getpass.getuser()
        linger = run("loginctl", "show-user", user, "--property=Linger", "--value", check=False)
        if linger.stdout.strip() == "yes" or run("loginctl", "enable-linger", user, check=False).returncode == 0:
            return None
        return f"it stops when you log out and starts when you log in; to keep it running, ask an admin to run: " \
               f"sudo loginctl enable-linger {user}"

    def uninstall(self) -> None:
        if self.kind == "systemd":
            run("systemctl", "--user", "disable", "--now", self.name, check=False)
            self.file.unlink(missing_ok=True)
            run("systemctl", "--user", "daemon-reload")
        else:
            run("launchctl", "bootout", f"{self.domain}/{self.label}", check=False)
            self.file.unlink(missing_ok=True)

    def running(self) -> bool:
        if self.kind == "systemd":
            return run("systemctl", "--user", "is-active", "--quiet", self.name, check=False).returncode == 0
        listed = run("launchctl", "list", self.label, check=False)
        return listed.returncode == 0 and '"PID" =' in listed.stdout

    def logs(self) -> None:
        if self.kind == "systemd":
            os.execvp("journalctl", ["journalctl", "--user", "-u", self.name, "-n", "100", "-f"])
        os.execvp("tail", ["tail", "-n", "100", "-f", str(self.log)])


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, text=True, capture_output=True, check=False)
    if check and result.returncode:
        sys.exit(f"collab: `{shlex.join(command)}` failed:\n{(result.stderr or result.stdout).strip()}")
    return result


def reachable(url: str, wait: float = 120) -> bool:
    """Whether the server answers at its public address with a certificate this machine trusts."""
    deadline = time.monotonic() + wait
    while True:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)


def healthy(host: str, port: int, https: bool, wait: float = HEALTH_WAIT_SECONDS) -> bool:
    """Whether the server on this machine answers /health within `wait` seconds. Only this machine's own server is
    asked, so its certificate is not checked here."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    url = f"{'https' if https else 'http'}://{host}:{port}/health"
    deadline = time.monotonic() + wait
    while True:
        try:
            with urllib.request.urlopen(url, timeout=2, context=context if https else None) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)

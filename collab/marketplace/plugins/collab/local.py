"""Where this laptop's collab gateway runs and how the plugin, its hooks and collab reach it.

The gateway (gateway.py) is one process per laptop and profile. It holds the keys, signs in to the collab server,
encrypts and decrypts, and serves the UI on 127.0.0.1. Everything else talks to it with the local token, a random
secret in a file only this user can read.

Standard library only: the hooks run with the system python3.
Env: COLLAB_PROFILE (default "default") keeps a separate gateway, keys and sign-in, e.g. to try two developers on one
laptop.
"""

import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GATEWAY_PORT = 4100  # of the default profile; other profiles get a free port
GATEWAY_START_SECONDS = 60  # the first start installs the gateway's dependencies with uv
GATEWAY_POLL_SECONDS = 0.25
REQUEST_TIMEOUT_SECONDS = 30

PROFILE = os.environ.get("COLLAB_PROFILE") or "default"
if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", PROFILE):
    raise SystemExit("COLLAB_PROFILE may contain only letters, digits, - and _")
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "collab" / PROFILE
CONFIG_FILE = STATE / "config.json"  # {"server": url}, written by collab setup
GATEWAY_FILE = STATE / "gateway.json"  # {"port", "pid"} of the running gateway
TOKEN_FILE = STATE / "local-token"
LOG_FILE = STATE / "gateway.log"
PLUGIN_DIR = Path(__file__).parent


class GatewayError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def private_dir() -> None:
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def write_private(path: Path, text: str) -> None:
    """Write a file only this user can read, replacing it in one step."""
    private_dir()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(path)


def server_url() -> str | None:
    return read_json(CONFIG_FILE).get("server")


def secure_url(url: str) -> bool:
    """https, or http on this machine only: session tokens must never travel readable."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))


def set_server(url: str) -> None:
    if not secure_url(url):
        raise GatewayError(f"the collab server address must start with https:// (http only for this machine): {url}")
    write_private(CONFIG_FILE, json.dumps({**read_json(CONFIG_FILE), "server": url.rstrip("/")}))


def local_token() -> str:
    try:
        token = TOKEN_FILE.read_text().strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(32)
    write_private(TOKEN_FILE, token)
    return token


def base_url() -> str | None:
    port = read_json(GATEWAY_FILE).get("port")
    return f"http://127.0.0.1:{port}" if port else None


def _request(base: str, method: str, route: str, body=None, timeout: float = REQUEST_TIMEOUT_SECONDS) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + route, data=data, method=method, headers={
        "content-type": "application/json", "authorization": f"Bearer {local_token()}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail")
        except ValueError:
            detail = None
        raise GatewayError(detail if isinstance(detail, str) else f"HTTP {e.code}", e.code) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GatewayError(f"the collab gateway is not reachable: {e}") from e


def alive(base: str | None) -> bool:
    if not base:
        return False
    try:
        return _request(base, "GET", "/local/ping", timeout=2).get("ok") is True
    except GatewayError:
        return False


def ensure() -> str:
    """The running gateway's address; starts it when it is not running."""
    base = base_url()
    if alive(base):
        return base
    if not server_url():
        raise GatewayError("collab is not set up; run collab setup")
    private_dir()
    local_token()
    with LOG_FILE.open("a") as log:
        subprocess.Popen(["uv", "run", "--quiet", "--script", str(PLUGIN_DIR / "gateway.py")],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                         env={**os.environ, "COLLAB_PROFILE": PROFILE})
    deadline = time.monotonic() + GATEWAY_START_SECONDS
    while time.monotonic() < deadline:
        base = base_url()
        if alive(base):
            return base
        time.sleep(GATEWAY_POLL_SECONDS)
    raise GatewayError(f"the collab gateway did not start; see {LOG_FILE}")


def call(method: str, route: str, body=None, timeout: float | None = REQUEST_TIMEOUT_SECONDS) -> dict:
    """A request to the gateway (started when needed). Raises GatewayError with the gateway's message."""
    return _request(ensure(), method, route, body, timeout)


def call_bytes(method: str, route: str, data: bytes | None = None,
               timeout: float | None = REQUEST_TIMEOUT_SECONDS) -> tuple[bytes, str]:
    """A request to the gateway with a raw body (a file), returning the raw response and its content type."""
    req = urllib.request.Request(ensure() + route, data=data, method=method, headers={
        "content-type": "application/octet-stream", "authorization": f"Bearer {local_token()}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(), r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail")
        except ValueError:
            detail = None
        raise GatewayError(detail if isinstance(detail, str) else f"HTTP {e.code}", e.code) from e
    except (urllib.error.URLError, OSError) as e:
        raise GatewayError(f"the collab gateway is not reachable: {e}") from e

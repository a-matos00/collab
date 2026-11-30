"""Server configuration: constants, the mode, the Atlassian OAuth app and server key from the environment, paths."""

import base64
import ipaddress
import os
import re
import urllib.parse
from pathlib import Path

import nacl.secret

DEFAULT_PORT = 4000
# where the default SQLite database is kept
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "collab"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "collab"
DEFAULT_KEY_FILE = CONFIG_DIR / "server.key"  # the server key's default place; `collab server` creates it on first start
# `collab-lite server` keeps its settings, key and database apart, so a full and a lite server can run on one machine
LITE_DATA_DIR = DATA_DIR.with_name("collab-lite")
LITE_CONFIG_DIR = CONFIG_DIR.with_name("collab-lite")
SETTINGS_FILE = CONFIG_DIR / "server.env"  # the Atlassian app's id and secret, saved by `collab server` on first start

SESSION_TOKEN_SECONDS = 30 * 24 * 3600  # a session token expires after 30 days without use
LOGIN_SECONDS = 10 * 60  # a browser sign-in must be finished within 10 minutes
INVITE_SECONDS = 24 * 3600
GATEWAY_PORT = 4100  # each developer's local collab UI; task links in Jira tickets open it
ATLASSIAN_SCOPES = "read:me"  # the profile, once at sign-in: the server keeps no access to Atlassian
RATE_LIMIT = 20  # sign-in, invite and join requests allowed per IP address or account ...
RATE_WINDOW_SECONDS = 60  # ... per minute
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+")


MODES = ("full", "lite")  # full: Atlassian sign-in, tasks from Jira; lite: no Atlassian or Jira, tasks made in the UI


class Config:
    """From the environment, read by main(): the mode, the Atlassian OAuth app (sign-in only reads the profile; no
    Atlassian grant is kept) and the server key, which keys the hashes of members' emails that invites are matched by.

    Lite mode: no Atlassian sign-in and no Jira. A laptop registers its device keys and gets an account; each task is
    created in the UI as its own encrypted space (a team with one task), and people join a task only with its invite
    link."""
    lite = False
    client_id = ""
    client_secret = ""
    public_url = f"http://localhost:{DEFAULT_PORT}"
    auth_url = "https://auth.atlassian.com"
    api_url = "https://api.atlassian.com"
    server_key = b""


CONFIG = Config()


def private_host(host: str | None) -> bool:
    """This machine, an address of a private network (e.g. 192.168.1.20, 10.0.0.5), or a .local name of the network."""
    if not host:
        return False
    if host in LOCAL_HOSTS or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def secure_url(url: str) -> bool:
    """https, or http on this machine or a private network (an office LAN). Elsewhere tokens and Atlassian codes must
    never travel readable."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and private_host(parts.hostname))


def write_server_key(path: Path | None = None) -> Path:
    """Create the server key: 32 random bytes, base64, in a file only this user can read. Never overwrites one:
    replacing the key makes the stored email hashes useless (open invites stop working; members sign in again)."""
    path = (path or DEFAULT_KEY_FILE).expanduser()
    if path.exists():
        raise SystemExit(f"collab: a server key already exists at {path}; it is kept")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(base64.b64encode(os.urandom(nacl.secret.SecretBox.KEY_SIZE)).decode() + "\n")
    return path


def configure(env, port: int = DEFAULT_PORT, data_dir: Path | None = None) -> None:
    """Read the configuration: COLLAB_ATLASSIAN_CLIENT_ID and COLLAB_ATLASSIAN_CLIENT_SECRET (the Atlassian OAuth 2.0
    app, with callback <COLLAB_PUBLIC_URL>/auth/callback), the server key (keys the email hashes) from
    COLLAB_SERVER_KEY_FILE, else COLLAB_SERVER_KEY, else DEFAULT_KEY_FILE (made by `collab server`; a secrets
    manager may mount it elsewhere, never beside the data), and COLLAB_PUBLIC_URL (this server's address as browsers
    reach it; https unless on this machine or a private network). COLLAB_MODE: full (default) or lite, which needs no
    Atlassian app."""
    mode = env.get("COLLAB_MODE") or "full"
    if mode not in MODES:
        raise SystemExit(f"collab server: COLLAB_MODE must be one of {', '.join(MODES)}")
    lite = mode == "lite"
    missing = [k for k in ("COLLAB_ATLASSIAN_CLIENT_ID", "COLLAB_ATLASSIAN_CLIENT_SECRET") if not env.get(k)]
    if missing and not lite:
        raise SystemExit(f"collab server: set {', '.join(missing)} (see README.md)")
    if env.get("COLLAB_SERVER_KEY") and not env.get("COLLAB_SERVER_KEY_FILE"):
        encoded = env["COLLAB_SERVER_KEY"]
    else:
        key_file = Path(env.get("COLLAB_SERVER_KEY_FILE") or DEFAULT_KEY_FILE).expanduser().resolve()
        if data_dir and key_file.is_relative_to(data_dir.resolve()):
            raise SystemExit("collab server: keep the server key file outside the data directory")
        if not key_file.exists():
            raise SystemExit(f"collab server: no server key at {key_file}")
        try:
            encoded = key_file.read_text().strip()
        except OSError as e:
            raise SystemExit(f"collab server: cannot read the server key file: {e}")
    try:
        key = base64.b64decode(encoded, validate=True)
    except ValueError:
        key = b""
    if len(key) != nacl.secret.SecretBox.KEY_SIZE:
        raise SystemExit("collab server: the server key must be 32 bytes in base64")
    CONFIG.lite = lite
    CONFIG.client_id, CONFIG.client_secret, CONFIG.server_key = (
        env.get("COLLAB_ATLASSIAN_CLIENT_ID", ""), env.get("COLLAB_ATLASSIAN_CLIENT_SECRET", ""), key)
    CONFIG.public_url = (env.get("COLLAB_PUBLIC_URL") or f"http://localhost:{port}").rstrip("/")
    if not secure_url(CONFIG.public_url):
        raise SystemExit("collab server: COLLAB_PUBLIC_URL must be https (http only on this machine or a private "
                         "network)")
    CONFIG.auth_url = (env.get("COLLAB_ATLASSIAN_AUTH_URL") or CONFIG.auth_url).rstrip("/")
    CONFIG.api_url = (env.get("COLLAB_ATLASSIAN_API_URL") or CONFIG.api_url).rstrip("/")


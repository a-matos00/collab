import base64
import os
import re
import urllib.parse
from pathlib import Path

import nacl.secret

DEFAULT_PORT = 4000
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "collab"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "collab"
DEFAULT_KEY_FILE = CONFIG_DIR / "server.key"
LITE_DATA_DIR = DATA_DIR.with_name("collab-lite")
LITE_CONFIG_DIR = CONFIG_DIR.with_name("collab-lite")
SETTINGS_FILE = CONFIG_DIR / "server.env"

SESSION_TOKEN_SECONDS = 30 * 24 * 3600
TOKEN_REFRESH_SECONDS = 3600
LOGIN_SECONDS = 10 * 60
INVITE_SECONDS = 24 * 3600
GATEWAY_PORT = 4100
ATLASSIAN_SCOPES = "read:me"
RATE_LIMIT = 20
RATE_WINDOW_SECONDS = 60
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+")


MODES = ("full", "lite")
# short invite links: 6 characters of invite id, then 10 of secret; no 0, 1, l, o to misread
INVITE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
INSTALL_SOURCE = "git+https://github.com/a-matos00/collab"


class Config:
    lite = False
    install_source = INSTALL_SOURCE
    client_id = ""
    client_secret = ""
    public_url = f"http://localhost:{DEFAULT_PORT}"
    auth_url = "https://auth.atlassian.com"
    api_url = "https://api.atlassian.com"
    server_key = b""
    # a lite server with its own certificate: the pin laptops check (invite links, the address) and the one curl
    # checks in the install line; empty with a certificate authority's certificate
    pin = ""
    spki_pin = ""
    # a shared try-it-out server: people per team, and days a team may go unused before it is deleted (0: no limit)
    max_team_members = 0
    retention_days = 0


CONFIG = Config()


def secure_url(url: str) -> bool:
    """https, or http only on this machine."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)


def write_server_key(path: Path | None = None) -> Path:
    path = (path or DEFAULT_KEY_FILE).expanduser()
    if path.exists():
        raise SystemExit(f"collab: a server key already exists at {path}; it is kept")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(base64.b64encode(os.urandom(nacl.secret.SecretBox.KEY_SIZE)).decode() + "\n")
    return path


def configure(env, port: int = DEFAULT_PORT, data_dir: Path | None = None) -> None:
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
        raise SystemExit("collab server: COLLAB_PUBLIC_URL must be https (http only on this machine)")
    CONFIG.install_source = env.get("COLLAB_INSTALL_SOURCE") or INSTALL_SOURCE
    for name, attr in (("COLLAB_MAX_TEAM_MEMBERS", "max_team_members"), ("COLLAB_RETENTION_DAYS", "retention_days")):
        try:
            value = int(env.get(name) or 0)
        except ValueError:
            value = -1
        if value < 0:
            raise SystemExit(f"collab server: {name} must be a whole number of 0 or more (0: no limit)")
        setattr(CONFIG, attr, value)
    CONFIG.auth_url = (env.get("COLLAB_ATLASSIAN_AUTH_URL") or CONFIG.auth_url).rstrip("/")
    CONFIG.api_url = (env.get("COLLAB_ATLASSIAN_API_URL") or CONFIG.api_url).rstrip("/")

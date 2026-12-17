import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GATEWAY_PORT = 4100
# the first start also has uv fetch the gateway's packages
GATEWAY_START_SECONDS = 120
GATEWAY_STOP_SECONDS = 60
GATEWAY_POLL_SECONDS = 0.05
REQUEST_TIMEOUT_SECONDS = 30

STATE_ROOT = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "collab"


def default_profile() -> str:
    """Without COLLAB_PROFILE (a plain `claude`, whose hooks and tools run collab too): the lite setup when this laptop
    has one, so collab works in plain Claude Code sessions as well."""
    return "lite" if (STATE_ROOT / "lite" / "config.json").exists() else "default"


PROFILE = os.environ.get("COLLAB_PROFILE") or default_profile()
if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", PROFILE):
    raise SystemExit("COLLAB_PROFILE may contain only letters, digits, - and _")
CLI = {"default": "collab", "lite": "collab-lite"}.get(PROFILE, f"collab --profile {PROFILE}")
STATE = STATE_ROOT / PROFILE
CONFIG_FILE = STATE / "config.json"
GATEWAY_FILE = STATE / "gateway.json"
LOCK_FILE = STATE / "gateway.lock"  # held by the running gateway, as gateway.py takes it
TOKEN_FILE = STATE / "local-token"
LOG_FILE = STATE / "gateway.log"
# links this device created, so they can be copied again until used; only readable by this user
INVITE_LINKS_FILE = STATE / "invite-links.json"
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
    private_dir()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(path)


def server_url() -> str | None:
    return read_json(CONFIG_FILE).get("server")


def mode() -> str:
    return read_json(CONFIG_FILE).get("mode") or "full"


def lite() -> bool:
    return mode() == "lite"


def folder_key(path: str | Path) -> str:
    """The folder a task is remembered for: the git repository's top folder, else the folder itself."""
    path = Path(path).expanduser()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL)
        if top.returncode == 0 and top.stdout.strip():
            return str(Path(top.stdout.strip()).resolve())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return str(path.resolve())


LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
INVITE_PREFIX = "collab-invite:"
INVITE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # as the server's config.INVITE_ALPHABET
SHORT_INVITE = re.compile(rf"(https?://[^/?#\s]+)/([{INVITE_ALPHABET}]{{6}})([{INVITE_ALPHABET}]{{10}})/?")


def short_invite(link: str) -> tuple[str, str, str] | None:
    """A short invite link, https://SERVER/CODE: the server, the invite id and its secret."""
    m = SHORT_INVITE.fullmatch(link.strip())
    return (m[1], m[2], m[3]) if m else None


def is_invite(text: str) -> bool:
    return text.strip().startswith(INVITE_PREFIX) or short_invite(text) is not None
CERT_FILE = STATE / "server-cert.pem"
PIN_HELP = "use an invite link, or the server's address with ?pin= as the server prints it at start"


def secure_url(url: str) -> bool:
    """https, or http only on this machine."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)


def split_pin(url: str) -> tuple[str, str | None]:
    """A server address and the pin of its certificate, from `https://host:port?pin=PIN`."""
    base, _, query = url.partition("?")
    pin = urllib.parse.parse_qs(query).get("pin", [None])[0]
    return base.rstrip("/"), pin


def server_pin() -> str | None:
    return read_json(CONFIG_FILE).get("pin")


def server_address() -> str | None:
    """The server address as setup takes it, with the certificate's pin when it has one."""
    server, pin = server_url(), server_pin()
    return f"{server}?pin={pin}" if server and pin else server


def fingerprint(pem: str) -> str:
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def pinned_certificate(url: str, pin: str) -> str:
    """The server's certificate, checked against the pin from the invite link or address."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise GatewayError(f"a pinned server address must start with https://: {url}")
    try:
        pem = ssl.get_server_certificate((parts.hostname, parts.port or 443), timeout=REQUEST_TIMEOUT_SECONDS)
    except (OSError, ValueError) as e:
        raise GatewayError(f"the collab server at {url} is not reachable: {e}") from e
    if not hmac.compare_digest(fingerprint(pem), pin):
        raise GatewayError(f"the collab server at {url} does not have the certificate the link names; something "
                           "between you and it may be listening in. Ask for a new invite link.")
    return pem


def context_for(cert: str | None) -> ssl.SSLContext | None:
    """Trusts only the pinned certificate; the address may change on a network, the certificate may not."""
    if not cert:
        return None
    context = ssl.create_default_context(cadata=cert)
    context.check_hostname = False
    return context


def ssl_context() -> ssl.SSLContext | None:
    if not server_pin():
        return None
    try:
        return context_for(CERT_FILE.read_text())
    except FileNotFoundError:
        raise GatewayError(f"this laptop lost the collab server's certificate; run {CLI} setup again") from None


def server_mode(url: str, context: ssl.SSLContext | None = None) -> str:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/info", timeout=REQUEST_TIMEOUT_SECONDS,
                                    context=context) as r:
            found = json.loads(r.read() or b"{}").get("mode")
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            raise GatewayError(f"the collab server at {url} has a certificate this laptop cannot check; "
                               f"{PIN_HELP}") from e
        raise GatewayError(f"the collab server at {url} is not reachable: {e}") from e
    except (OSError, ValueError) as e:
        raise GatewayError(f"the collab server at {url} is not reachable: {e}") from e
    if found not in ("full", "lite"):
        raise GatewayError(f"{url} does not answer as a collab server")
    return found


def set_server(url: str, mode_: str = "full", pin: str | None = None, cert: str | None = None) -> None:
    if not secure_url(url):
        raise GatewayError(f"the collab server address must start with https:// (http only for localhost): {url}")
    if bool(pin) != bool(cert):
        raise GatewayError("a pinned server needs its certificate")
    if cert:
        write_private(CERT_FILE, cert)
    else:
        CERT_FILE.unlink(missing_ok=True)
    config = {k: v for k, v in read_json(CONFIG_FILE).items() if k != "pin"}
    write_private(CONFIG_FILE, json.dumps({**config, "server": url.rstrip("/"), "mode": mode_,
                                           **({"pin": pin} if pin else {})}))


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


def stop() -> None:
    pid = read_json(GATEWAY_FILE).get("pid")
    if not isinstance(pid, int) or pid <= 0 or not alive(base_url()):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + GATEWAY_STOP_SECONDS
    while alive(base_url()) and time.monotonic() < deadline:
        time.sleep(GATEWAY_POLL_SECONDS)
    if alive(base_url()):
        raise GatewayError(f"the running collab gateway (process {pid}) did not stop")


starting = threading.Lock()  # one start at a time in this process: the launcher starts it early, beside its questions


def ensure() -> str:
    base = base_url()
    if alive(base):
        return base
    with starting:
        return start()


def start() -> str:
    base = base_url()
    if alive(base):
        return base
    if not server_url():
        raise GatewayError(f"collab is not set up; run {CLI} setup")
    private_dir()
    local_token()
    with LOG_FILE.open("a") as log:
        begin = log.tell()
        proc = subprocess.Popen(["uv", "run", "--quiet", "--script", str(PLUGIN_DIR / "gateway.py")],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                                env={**os.environ, "COLLAB_PROFILE": PROFILE})
    deadline = time.monotonic() + GATEWAY_START_SECONDS
    while time.monotonic() < deadline:
        base = base_url()
        if alive(base):
            return base
        if proc.poll() is not None and not gateway_starting():
            # it stopped, and no other gateway is starting in its place: say why at once instead of waiting
            raise GatewayError(f"the collab gateway stopped: {last_log_line(begin)}")
        time.sleep(GATEWAY_POLL_SECONDS)
    raise GatewayError(f"the collab gateway did not start; see {LOG_FILE}")


def gateway_starting() -> bool:
    """Whether a gateway holds this profile's lock: one started at the same time by another process (a Claude Code
    hook), whose start the one that just stopped gave way to."""
    import fcntl
    try:
        with LOCK_FILE.open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def last_log_line(start: int) -> str:
    """The gateway's last message in its log since `start`, without its "collab gateway: " prefix."""
    try:
        with LOG_FILE.open("rb") as f:
            f.seek(start)
            lines = [ln.strip() for ln in f.read().decode(errors="replace").splitlines() if ln.strip()]
    except OSError:
        lines = []
    if not lines:
        return f"no message; see {LOG_FILE}"
    return lines[-1].removeprefix("collab gateway: ")


def call(method: str, route: str, body=None, timeout: float | None = REQUEST_TIMEOUT_SECONDS) -> dict:
    return _request(ensure(), method, route, body, timeout)


def call_bytes(method: str, route: str, data: bytes | None = None,
               timeout: float | None = REQUEST_TIMEOUT_SECONDS) -> tuple[bytes, str]:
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

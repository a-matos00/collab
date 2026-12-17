"""A browser-trusted certificate for the collab server, with nothing to set up: Caddy (downloaded once, checked
against the hashes below) answers on ports 443 and 80, gets a Let's Encrypt certificate for the server's address
(a domain, or a bare public IP address: Let's Encrypt gives those 6-day certificates, which Caddy renews by itself)
and passes requests to the collab server on 127.0.0.1. Short invite links need such a certificate."""
import atexit
import base64
import hashlib
import io
import ipaddress
import os
import platform
import subprocess
import sys
import tarfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path

CADDY_VERSION = "2.11.9"
CADDY_SHA512 = {
    "linux_amd64": "0e85544340290a16ce4bfb76fe7d65e9de1bf3a6e67f5ccfff30b30d27ea4c73"
                   "e078077b7bf3e58ae60b6b12e44327705287059c775bca5782e8ee85ea7edd75",
    "linux_arm64": "9e5e76d7888542924de2c25353ae87c5f77e2a22c5b1198633cae13688922282"
                   "e05383d142599205c88d8d80eee5e967d291214d7abce4835329a191b20dd6e0",
    "mac_amd64": "c36155058098d916a2f3049be3ade6ccb0a1cb0cf3cb50ee8806ea67d5249e56"
                 "7cf053024a5a4d2d50df5ec338c84c52aae1dfb147dfc62cabe1574a36d39282",
    "mac_arm64": "166a8fdd183dc597ebe3a12d71e2e8eb313ab673ae8d3e286cb92bb0078d0423"
                 "3c23347543f7d7e8285b44136416e6718b0d106afe973de8ede4d81b6809c6bb",
}
CADDY_URL = "https://github.com/caddyserver/caddy/releases/download/v{v}/caddy_{v}_{target}.tar.gz"
# where this server's public IPv4 address is looked up: Cloudflare's trace page answers with "ip=..."
PUBLIC_IP_URL = "https://1.1.1.1/cdn-cgi/trace"
# set when the server shuts down on purpose: Caddy stopping then is expected, not a crash
stopping = threading.Event()
# how long Caddy's exit waits for the server's own shutdown to show up before it counts as a crash (a service stop
# signals both at once)
STOP_GRACE_SECONDS = 2


def target() -> str:
    system = {"linux": "linux", "darwin": "mac"}.get(sys.platform)
    machine = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not system or not machine:
        sys.exit(f"collab server: no automatic certificate on {sys.platform} {platform.machine()}; set COLLAB_TLS_CERT "
                 "and COLLAB_TLS_KEY to a certificate of your own")
    return f"{system}_{machine}"


def caddy(data_dir: Path, quiet: bool = False) -> Path:
    """Caddy's binary in the server's data directory, downloaded and checked on first use."""
    path = data_dir / f"caddy-{CADDY_VERSION}"
    if path.exists():
        return path
    t = target()
    if not quiet:
        print(f"Downloading Caddy {CADDY_VERSION} (gets and renews the server's certificate)…", flush=True)
    with urllib.request.urlopen(CADDY_URL.format(v=CADDY_VERSION, target=t), timeout=120) as r:
        archive = r.read()
    if hashlib.sha512(archive).hexdigest() != CADDY_SHA512[t]:
        sys.exit("collab server: the downloaded Caddy does not match its known checksum; not using it")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        binary = tar.extractfile("caddy").read()
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(binary)
    tmp.chmod(0o755)
    tmp.replace(path)
    return path


def spki_pin(pem: str) -> str:
    """A certificate as curl pins it (--pinnedpubkey sha256//…): SHA-256 of its public key, in base64. The install
    line of a server with its own certificate checks it, so it needs no certificate authority."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    key = x509.load_pem_x509_certificate(pem.encode()).public_key()
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


def public_ip() -> str | None:
    try:
        with urllib.request.urlopen(PUBLIC_IP_URL, timeout=10) as r:
            fields = dict(line.split("=", 1) for line in r.read().decode().splitlines() if "=" in line)
        return str(ipaddress.ip_address(fields["ip"]))
    except (OSError, KeyError, ValueError):
        return None


def wanted(url: str, env=os.environ) -> bool:
    """Whether an address gets a Let's Encrypt certificate: https on the standard port, at a domain or a public IP
    address. Others (this machine, a private network) get the server's own certificate and pinned links."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.port not in (None, int(env.get("COLLAB_HTTPS_PORT") or 443)):
        return False
    if not parts.hostname:
        return False
    if env.get("COLLAB_ACME_CA"):  # a test ACME server: any address
        return True
    try:
        return ipaddress.ip_address(parts.hostname).is_global
    except ValueError:
        return "." in parts.hostname and not parts.hostname.endswith(".local")


def caddyfile(url: str, upstream_port: int, storage: Path, env=os.environ) -> str:
    """COLLAB_ACME_CA and COLLAB_ACME_CA_ROOT point Caddy at another ACME server (tests use Let's Encrypt's Pebble);
    COLLAB_HTTP_PORT and COLLAB_HTTPS_PORT move it off ports 80 and 443 (tests only: Let's Encrypt checks those)."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    site = f"[{host}]" if ":" in host else host
    issuer = f"issuer acme {env['COLLAB_ACME_CA']}" if env.get("COLLAB_ACME_CA") else "issuer acme"
    root = f"\n\t\t\ttrusted_roots {env['COLLAB_ACME_CA_ROOT']}" if env.get("COLLAB_ACME_CA_ROOT") else ""
    # IP addresses get only short-lived certificates from Let's Encrypt; domains get the usual ones
    profile = "\n\t\t\tprofile shortlived" if _is_ip(host) else ""
    https_port = int(env.get("COLLAB_HTTPS_PORT") or 443)
    return f"""{{
\tadmin off
\tstorage file_system {storage}
\thttp_port {int(env.get("COLLAB_HTTP_PORT") or 80)}
\thttps_port {https_port}
}}

{site}:{https_port} {{
\ttls {{
\t\t{issuer} {{{profile}{root}
\t\t}}
\t}}
\treverse_proxy 127.0.0.1:{upstream_port}
}}
"""


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def start(url: str, upstream_port: int, data_dir: Path) -> subprocess.Popen:
    """Run Caddy beside the server. If it stops, the whole process stops, so the service restarts both."""
    binary = caddy(data_dir)
    config = data_dir / "Caddyfile"
    config.write_text(caddyfile(url, upstream_port, data_dir / "caddy"))
    # its own session: Ctrl+C in the terminal reaches the server only, which then stops Caddy itself (below)
    proc = subprocess.Popen([str(binary), "run", "--adapter", "caddyfile", "--config", str(config)],
                            env={**os.environ, "HOME": str(data_dir), "XDG_DATA_HOME": str(data_dir / "caddy"),
                                 "XDG_CONFIG_HOME": str(data_dir / "caddy")}, start_new_session=True)

    def watch() -> None:
        code = proc.wait()
        if stopping.wait(STOP_GRACE_SECONDS):
            return
        print(f"collab server: Caddy stopped (exit code {code}); stopping the server so it restarts with it",
              file=sys.stderr, flush=True)
        os._exit(1)

    def stop() -> None:
        stopping.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()

    threading.Thread(target=watch, daemon=True).start()
    atexit.register(stop)
    return proc


def allow_low_ports(binary: Path) -> str | None:
    """Linux keeps ports below 1024 for root: give Caddy's binary the right to them (sudo asks for the password once).
    Returns a problem, or None."""
    if not sys.platform.startswith("linux"):
        return None  # macOS lets everyone use ports 80 and 443
    if "cap_net_bind_service" in subprocess.run(["getcap", str(binary)], capture_output=True, text=True,
                                                 check=False).stdout:
        return None
    print("Caddy needs ports 80 and 443; allowing it once (sudo may ask for your password):", flush=True)
    r = subprocess.run(["sudo", "setcap", "cap_net_bind_service=+ep", str(binary)], check=False)
    return None if r.returncode == 0 else f"run: sudo setcap cap_net_bind_service=+ep {binary}"

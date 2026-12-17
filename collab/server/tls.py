"""The server's own TLS certificate: made once, then pinned by laptops through invite links and the address."""
import base64
import datetime
import hashlib
import ipaddress
import os
import ssl
from pathlib import Path

CERT_DAYS = 3650


def fingerprint(pem: str) -> str:
    """The pin laptops check: SHA-256 of the certificate, base64url without padding."""
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def spki_pin(pem: str) -> str:
    """The same certificate as curl pins it (--pinnedpubkey sha256//…): SHA-256 of its public key, in base64. The
    install line of a server with its own certificate checks it, so it needs no certificate authority."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    key = x509.load_pem_x509_certificate(pem.encode()).public_key()
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    tmp.replace(path)


def make_certificate(cert_file: Path, key_file: Path, host: str | None) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    names: list[x509.GeneralName] = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    if host and host != "localhost":
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host or "collab")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=CERT_DAYS))
            .add_extension(x509.SubjectAlternativeName(names), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_private(key_file, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    _write_private(cert_file, cert.public_bytes(serialization.Encoding.PEM))


def ensure_certificate(config_dir: Path, host: str | None) -> tuple[Path, Path, bool]:
    """The certificate and key in the server's config directory; made on the first start. Returns them and
    whether they were just made."""
    cert_file, key_file = config_dir / "tls-cert.pem", config_dir / "tls-key.pem"
    if cert_file.exists() and key_file.exists():
        return cert_file, key_file, False
    make_certificate(cert_file, key_file, host)
    return cert_file, key_file, True

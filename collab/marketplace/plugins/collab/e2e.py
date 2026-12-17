import base64
import hmac
import json
import secrets
import struct

import keyring
import keyring.errors
import nacl.encoding
import nacl.hash
import nacl.public
import nacl.pwhash
import nacl.secret
import nacl.signing
import nacl.utils
from nacl.exceptions import BadSignatureError, CryptoError

KEY_BYTES = nacl.secret.Aead.KEY_SIZE
INVITE_SECRET_BYTES = 32
VALUE_PREFIX = "e1."

OS_KEYCHAINS = ("keyring.backends.SecretService", "keyring.backends.libsecret", "keyring.backends.kwallet",
                "keyring.backends.macOS", "keyring.backends.Windows")


class DecryptError(Exception):
    pass


class KeychainUnavailable(Exception):
    pass


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64d(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as e:
        raise DecryptError("invalid base64") from e


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def new_key() -> bytes:
    return nacl.utils.random(KEY_BYTES)


def new_id() -> str:
    return secrets.token_hex(8)


def encrypt(keys: dict[int, bytes], version: int, plaintext: bytes, aad: str) -> str:
    box = nacl.secret.Aead(keys[version])
    return VALUE_PREFIX + b64e(struct.pack(">I", version) + bytes(box.encrypt(plaintext, aad.encode())))


def decrypt(keys: dict[int, bytes], value, aad: str) -> bytes:
    if not isinstance(value, str) or not value.startswith(VALUE_PREFIX):
        raise DecryptError("value is not encrypted")
    raw = b64d(value[len(VALUE_PREFIX):])
    if len(raw) < 4:
        raise DecryptError("value is too short")
    version = struct.unpack(">I", raw[:4])[0]
    key = keys.get(version)
    if key is None:
        raise DecryptError(f"no team key version {version} on this device")
    try:
        return nacl.secret.Aead(key).decrypt(raw[4:], aad.encode())
    except CryptoError as e:
        raise DecryptError("value was tampered with or belongs elsewhere") from e


def encrypt_text(keys, version, text: str, aad: str) -> str:
    return encrypt(keys, version, text.encode(), aad)


def decrypt_text(keys, value, aad: str) -> str:
    return decrypt(keys, value, aad).decode()


def encrypt_json(keys, version, obj, aad: str) -> str:
    return encrypt(keys, version, canonical(obj), aad)


def decrypt_json(keys, value, aad: str):
    return json.loads(decrypt(keys, value, aad))


class Device:
    def __init__(self, id: str, enc: nacl.public.PrivateKey, sign: nacl.signing.SigningKey):
        self.id, self.enc, self.sign_key = id, enc, sign

    @classmethod
    def new(cls) -> "Device":
        return cls("", nacl.public.PrivateKey.generate(), nacl.signing.SigningKey.generate())

    @classmethod
    def from_json(cls, d: dict) -> "Device":
        return cls(d.get("id", ""), nacl.public.PrivateKey(b64d(d["enc"])), nacl.signing.SigningKey(b64d(d["sign"])))

    def to_json(self) -> dict:
        return {"id": self.id, "enc": b64e(bytes(self.enc)), "sign": b64e(bytes(self.sign_key))}

    @property
    def enc_pk(self) -> str:
        return b64e(bytes(self.enc.public_key))

    @property
    def sign_pk(self) -> str:
        return b64e(bytes(self.sign_key.verify_key))

    def sign(self, kind: str, payload: dict) -> str:
        return b64e(self.sign_key.sign(canonical({"kind": kind, **payload})).signature)

    def unseal(self, sealed: str) -> bytes:
        try:
            return nacl.public.SealedBox(self.enc).decrypt(b64d(sealed))
        except CryptoError as e:
            raise DecryptError("sealed data is not for this device or was tampered with") from e


def verify(sign_pk: str, kind: str, payload: dict, signature: str) -> bool:
    try:
        nacl.signing.VerifyKey(b64d(sign_pk)).verify(canonical({"kind": kind, **payload}), b64d(signature))
        return True
    except (BadSignatureError, DecryptError, ValueError, TypeError):
        return False


def seal(enc_pk: str, data: bytes) -> str:
    return b64e(nacl.public.SealedBox(nacl.public.PublicKey(b64d(enc_pk))).encrypt(data))


def fingerprint(enc_pk: str, sign_pk: str) -> str:
    digest = nacl.hash.blake2b(b64d(enc_pk) + b64d(sign_pk), digest_size=8, encoder=nacl.encoding.HexEncoder).decode()
    return " ".join(digest[i:i + 4] for i in range(0, 16, 4))


def stamp_payload(team: str, user: str, device: str, enc_pk: str, sign_pk: str, version: int) -> dict:
    return {"team": team, "user": user, "device": device, "encPk": enc_pk, "signPk": sign_pk, "version": version}


def stamp(team_key: bytes, payload: dict) -> str:
    return b64e(nacl.hash.blake2b(canonical({"kind": "device", **payload}), key=team_key, person=b"collab-stamp",
                                  digest_size=32, encoder=nacl.encoding.RawEncoder))


def keyed_id(team_key: bytes, value: str) -> str:
    return nacl.hash.blake2b(value.encode(), key=team_key, person=b"collab-id", digest_size=8,
                             encoder=nacl.encoding.HexEncoder).decode()


def check_stamp(team_key: bytes, payload: dict, value: str) -> bool:
    return hmac.compare_digest(stamp(team_key, payload), value or "")


def lock(secret: bytes, payload: dict) -> str:
    return b64e(nacl.secret.SecretBox(secret).encrypt(canonical(payload)))


def short_invite_key(iid: str, secret: str) -> bytes:
    """The key that locks an invite of a short link, from its 10-character secret (50 bits). Argon2id makes each
    guess cost memory and time, so the server, which keeps the locked invite, cannot try them all."""
    salt = nacl.hash.blake2b(f"collab-invite|{iid}".encode(), digest_size=nacl.pwhash.argon2id.SALTBYTES,
                             encoder=nacl.encoding.RawEncoder)
    return nacl.pwhash.argon2id.kdf(KEY_BYTES, secret.encode(), salt, opslimit=nacl.pwhash.argon2id.OPSLIMIT_MODERATE,
                                    memlimit=nacl.pwhash.argon2id.MEMLIMIT_INTERACTIVE)


def unlock(secret: bytes, locked: str) -> dict:
    try:
        return json.loads(nacl.secret.SecretBox(secret).decrypt(b64d(locked)))
    except CryptoError as e:
        raise DecryptError("the invite link is wrong or the invite was tampered with") from e


def history_aad(team: str, version: int) -> str:
    return f"{team}|key|{version}"


def require_os_keychain() -> None:
    backend = keyring.get_keyring()
    candidates = getattr(backend, "backends", None) or [backend]
    if not any(type(b).__module__.startswith(OS_KEYCHAINS) for b in candidates):
        raise KeychainUnavailable(
            f"no OS keychain is available (keyring backend: {type(backend).__module__}.{type(backend).__name__}). "
            "collab keeps its keys only in the OS keychain: on Linux install and unlock a Secret Service provider "
            "(GNOME Keyring or KWallet).")


# a keychain that was locked, or whose D-Bus session went away, after the gateway started: keyring raises its own
# errors, and its backends their transport's (jeepney: FileNotFoundError, ConnectionError, ...)
UNREACHABLE = (keyring.errors.KeyringError, OSError, EOFError)


class Keychain:
    def __init__(self, service: str):
        self.service = service

    def get(self, name: str):
        try:
            value = keyring.get_password(self.service, name)
        except UNREACHABLE as e:
            raise KeychainUnavailable(f"the OS keychain cannot be read: {e}") from e
        return json.loads(value) if value else None

    def set(self, name: str, value) -> None:
        try:
            keyring.set_password(self.service, name, json.dumps(value))
        except UNREACHABLE as e:
            raise KeychainUnavailable(f"the OS keychain cannot be written: {e}") from e

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(self.service, name)
        except keyring.errors.PasswordDeleteError:
            pass
        except UNREACHABLE as e:
            raise KeychainUnavailable(f"the OS keychain cannot be written: {e}") from e

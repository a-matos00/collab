import base64
import hashlib
import hmac
import uuid

from fastapi import HTTPException

from .config import CONFIG, ID


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def check_id(value: str, what: str) -> str:
    if not ID.fullmatch(value or ""):
        raise HTTPException(400, f"invalid {what}")
    return value


def b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def email_hash(email: str) -> str:
    return hmac.new(CONFIG.server_key, email.strip().lower().encode(), hashlib.sha256).hexdigest()

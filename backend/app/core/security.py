import base64
import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.settings import get_settings

_ph = PasswordHasher()


# ---- opaque tokens (device tokens, enrollment tokens) -----------------------
def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def constant_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# ---- passwords ---------------------------------------------------------------
def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:  # noqa: BLE001
        return False


# ---- JWT ---------------------------------------------------------------------
def create_jwt(claims: dict[str, Any], minutes: int | None = None, secret: str | None = None) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {**claims, "iat": now, "exp": now + timedelta(minutes=minutes or s.jwt_expire_minutes)}
    return jwt.encode(payload, secret or s.jwt_secret, algorithm="HS256")


def decode_jwt(token: str, secret: str | None = None) -> dict[str, Any]:
    return jwt.decode(token, secret or get_settings().jwt_secret, algorithms=["HS256"])


# ---- signed URLs (for <img src=...> in the dashboard) --------------------------
def sign_path(path: str, expires_in: int | None = None) -> str:
    s = get_settings()
    exp = int(time.time()) + (expires_in or s.signed_url_seconds)
    sig = hmac.new(s.jwt_secret.encode(), f"{path}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{path}?exp={exp}&sig={sig}"


def verify_signed(path: str, exp: int, sig: str) -> bool:
    if exp < int(time.time()):
        return False
    expected = hmac.new(get_settings().jwt_secret.encode(), f"{path}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig)


# ---- file encryption (screenshots) -----------------------------------------
def _key() -> bytes:
    key = base64.b64decode(get_settings().screenshot_key)
    if len(key) != 32:
        raise RuntimeError("SCREENSHOT_KEY must be base64 of exactly 32 bytes")
    return key


def encrypt_bytes(data: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_key()).encrypt(nonce, data, None)


def decrypt_bytes(blob: bytes) -> bytes:
    return AESGCM(_key()).decrypt(blob[:12], blob[12:], None)

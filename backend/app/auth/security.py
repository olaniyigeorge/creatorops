import base64
import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken
import jwt

from app.core.config import settings

_ALG = "HS256"


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest())
    return Fernet(key)


def encrypt_secret(data: dict[str, Any]) -> str:
    """Encrypt a small JSON-serialisable dict (e.g. OAuth tokens) at rest."""
    raw = json.dumps(data, separators=(",", ":")).encode()
    return _fernet().encrypt(raw).decode()


def decrypt_secret(token: str) -> dict[str, Any]:
    """Decrypt a secret previously produced by `encrypt_secret`."""
    try:
        raw = _fernet().decrypt(token.encode())
    except InvalidToken as exc:
        raise ValueError("Stored OAuth token could not be decrypted") from exc
    return json.loads(raw.decode())


def create_session_token(user_id: uuid.UUID) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user_id),
            "iat": now,
            "exp": now + timedelta(hours=settings.SESSION_TTL_HOURS),
        },
        settings.SECRET_KEY,
        algorithm=_ALG,
    )


def decode_session_token(token: str) -> Optional[uuid.UUID]:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[_ALG])
        return uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def new_invitation_token() -> tuple[str, str]:
    """Returns (token to send, sha256 hash to store). The raw token is never persisted."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()

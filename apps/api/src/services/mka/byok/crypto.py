"""MKA fork: Fernet encryption of users' AI keys (``MKA_AI_KEY_ENCRYPTION_KEY``, one per environment)."""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

ENV = "MKA_AI_KEY_ENCRYPTION_KEY"


class KeyCryptoError(Exception):
    """Encryption is not configured, or a stored value can't be decrypted. The message never holds key material."""


def _fernet() -> Fernet:
    raw = os.environ.get(ENV, "").strip()
    if not raw:
        raise KeyCryptoError(f"{ENV} is not set")
    try:
        return Fernet(raw.encode())
    except (ValueError, TypeError):
        raise KeyCryptoError(f"{ENV} is not a valid Fernet key") from None


def is_configured() -> bool:
    try:
        _fernet()
    except KeyCryptoError:
        return False
    return True


def encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt(ciphertext: str) -> str:
    fernet = _fernet()
    try:
        return fernet.decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ValueError, UnicodeError):
        raise KeyCryptoError("stored AI key could not be decrypted") from None

"""Lock a small secret (such as a calendar connection token) before it is saved.

The key is made from Orbitly's own secret (ORBITLY_SECRET or backend/.orbitly_secret), so a copy of
the database file alone is useless: without that secret the saved text cannot be read.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken


def _box(secret: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(("orbitly-secretbox:" + secret).encode()).digest())
    return Fernet(key)


def lock(secret: str, text: str) -> str:
    return _box(secret).encrypt(text.encode()).decode()


def unlock(secret: str, locked: str) -> Optional[str]:
    """The original text, or None if it was changed or the secret is different."""
    try:
        return _box(secret).decrypt(locked.encode()).decode()
    except (InvalidToken, ValueError):
        return None

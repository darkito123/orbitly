"""Who is asking: settings, the signed session cookie, and the sign-in state cookie.

The session cookie holds only our own user number, signed with a secret so it
cannot be forged or changed. It cannot be read by page scripts (HttpOnly), is
only sent over https once hosted (Secure) and is not sent on cross-site posts
(SameSite=Lax).
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from itsdangerous import BadSignature, URLSafeTimedSerializer

SESSION_COOKIE = "orbitly_session"
OAUTH_COOKIE = "orbitly_oauth"
SESSION_DAYS = 30
OAUTH_MINUTES = 10

PROVIDER_NAMES = {"google": "Google", "microsoft": "Microsoft"}


@dataclass
class Settings:
    base_url: str
    secret: str
    dev_login: bool
    allow_signups: bool
    owner_user: Optional[int] = None  # who may open the support inbox; None = the first account
    keys: dict = field(default_factory=dict)  # provider -> (client_id, client_secret)
    demo: bool = False  # demo mode: invented data only, no real sign-in, no Outlook, no support inbox

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def host(self) -> str:
        return urlparse(self.base_url).hostname or ""

    def configured(self) -> list:
        return [p for p in PROVIDER_NAMES if p in self.keys]


def _secret() -> str:
    given = os.environ.get("ORBITLY_SECRET", "").strip()
    if given:
        return given
    path = Path(os.environ.get("ORBITLY_SECRET_FILE", ".orbitly_secret"))
    try:
        return path.read_text().strip()
    except OSError:
        pass
    made = secrets.token_urlsafe(48)
    path.write_text(made)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return made


def settings() -> Settings:
    owner = os.environ.get("ORBITLY_OWNER_USER", "").strip()
    keys = {}
    for provider in PROVIDER_NAMES:
        client_id = os.environ.get(f"{provider.upper()}_CLIENT_ID", "").strip()
        client_secret = os.environ.get(f"{provider.upper()}_CLIENT_SECRET", "").strip()
        if client_id and client_secret:
            keys[provider] = (client_id, client_secret)
    demo = os.environ.get("ORBITLY_DEMO") == "1"
    if demo:
        keys = {}  # a demo never offers a real sign-in or an Outlook connection, even if keys are set
    return Settings(
        base_url=os.environ.get("ORBITLY_BASE_URL", "http://localhost:8000").rstrip("/"),
        secret=_secret() + ("-demo" if demo else ""),  # a demo cookie must never open the real app (same host, other port)
        dev_login=os.environ.get("ORBITLY_DEV_LOGIN") == "1" and not demo,
        allow_signups=os.environ.get("ORBITLY_ALLOW_SIGNUPS") == "1",
        owner_user=int(owner) if owner.isdigit() and not demo else None,
        keys=keys,
        demo=demo,
    )


def dev_login_allowed(cfg: Settings) -> bool:
    """The test login only works when switched on AND the app is served from this computer."""
    return cfg.dev_login and cfg.host in ("localhost", "127.0.0.1")


def _serializer(cfg: Settings, salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(cfg.secret, salt=salt)


def make_session(cfg: Settings, user_id: int) -> str:
    return _serializer(cfg, "orbitly-session").dumps({"u": user_id})


def read_session(cfg: Settings, cookie: Optional[str]) -> Optional[int]:
    if not cookie:
        return None
    try:
        data = _serializer(cfg, "orbitly-session").loads(cookie, max_age=SESSION_DAYS * 86400)
    except BadSignature:  # also covers an expired cookie
        return None
    user = data.get("u") if isinstance(data, dict) else None
    return user if isinstance(user, int) and not isinstance(user, bool) else None


def make_oauth_state(cfg: Settings, payload: dict) -> str:
    return _serializer(cfg, "orbitly-oauth").dumps(payload)


def read_oauth_state(cfg: Settings, cookie: Optional[str]) -> Optional[dict]:
    if not cookie:
        return None
    try:
        data = _serializer(cfg, "orbitly-oauth").loads(cookie, max_age=OAUTH_MINUTES * 60)
    except BadSignature:
        return None
    return data if isinstance(data, dict) else None

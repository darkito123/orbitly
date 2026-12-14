"""Sign in with Google or Microsoft (OpenID Connect, authorization code flow with PKCE).

What happens, in order:
1. /auth/<provider>/login sends the browser to the provider with a random
   `state` (so only our own login attempt is accepted), a `nonce` (so an old
   token cannot be replayed) and a PKCE challenge (so a stolen code is useless).
2. The provider sends the browser back to /auth/<provider>/callback with a code.
3. We swap the code for an ID token at the provider, check the token's
   signature against the provider's public keys, and read one thing from it:
   `sub`, the stable id of that account at that provider.

We ask for "openid" and, for Google, "profile". The profile permission adds the
display name and the photo address to the token. We never ask for the email.

Everything that talks to the internet goes through the small `Http` object, so
the tests can replace it with a fake provider.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

import jwt

DISCOVERY = {
    "google": "https://accounts.google.com/.well-known/openid-configuration",
    "microsoft": "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration",
}
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
LEEWAY_SECONDS = 60


class SignInError(Exception):
    """A sign-in failed. `code` goes into the address (/?signin_error=code), `message` is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Http:
    """The real internet. Tests use a fake with the same two methods."""

    def get_json(self, url: str, headers: Optional[dict] = None) -> dict:
        return self._open(urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})}))

    def post_form(self, url: str, data: dict) -> dict:
        body = urllib.parse.urlencode(data).encode()
        request = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        return self._open(request)

    @staticmethod
    def _open(request: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            if error.code == 429 or error.code >= 500:  # busy or down on their side: worth trying again later
                raise SignInError("provider_unreachable", "Could not reach the sign-in service. Try again.") from error
            _log_refusal(error)
            raise SignInError("provider_refused", "The sign-in service refused the request. Try again.") from error
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            raise SignInError("provider_unreachable", "Could not reach the sign-in service. Try again.") from error


def _log_refusal(error) -> None:
    """Print why the provider said no (its error code and first line only, never anything we sent)."""
    try:
        body = json.loads(error.read().decode())
        text = f"{body.get('error', '?')}: {str(body.get('error_description', ''))[:160].splitlines()[0]}"
    except Exception:
        text = "no details"
    print(f"[orbitly] sign-in service refused ({error.code}): {text}", flush=True)


_discovery_cache: dict = {}


def discovery(provider: str, http) -> dict:
    cached = _discovery_cache.get(provider)
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    doc = http.get_json(DISCOVERY[provider])
    for needed in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(doc.get(needed), str) or not doc[needed].startswith("https://"):
            raise SignInError("provider_unreachable", "The sign-in service gave an unexpected answer.")
    _discovery_cache[provider] = (time.time(), doc)
    return doc


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def start(provider: str, client_id: str, redirect_uri: str, http, scope: str = "openid", prompt: str = "") -> tuple:
    """Return (address to send the browser to, what to remember until it comes back)."""
    doc = discovery(provider, http)
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    query = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    if prompt:  # e.g. "select_account": always show the account picker instead of reusing the signed-in one
        query += "&" + urllib.parse.urlencode({"prompt": prompt})
    base = doc["authorization_endpoint"]
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}{query}", {"p": provider, "s": state, "n": nonce, "v": verifier}


def _find_key(jwks_uri: str, kid: str, http):
    """The provider's public key with this id. The list is fetched fresh each time, so a new key id just works."""
    for jwk in http.get_json(jwks_uri).get("keys", []):
        if jwk.get("kid") == kid and jwk.get("kty") == "RSA":
            return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
    raise SignInError("bad_token", "The sign-in could not be verified.")


def _clean_profile(claims: dict) -> dict:
    """The display name and photo address from a verified token, or nothing if they look wrong."""
    name, picture = claims.get("name"), claims.get("picture")
    clean = {}
    if isinstance(name, str) and name.strip():
        clean["name"] = " ".join(name.split())[:100]
    if isinstance(picture, str) and picture.startswith("https://") and len(picture) <= 500:
        clean["picture"] = picture
    return clean


def verify_id_token(provider: str, id_token: str, *, client_id: str, nonce: str, jwks_uri: str, http,
                    profile: Optional[dict] = None) -> str:
    """Check the token and return the account's stable id (`sub`).

    If a dict is passed as `profile`, it is filled with the name and photo address when the token has them."""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as error:
        raise SignInError("bad_token", "The sign-in could not be verified.") from error
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise SignInError("bad_token", "The sign-in could not be verified.")
    key = _find_key(jwks_uri, header["kid"], http)
    try:
        claims = jwt.decode(
            id_token, key=key, algorithms=["RS256"], audience=client_id, leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "aud", "iss", "sub"]},
        )
    except jwt.ExpiredSignatureError as error:
        raise SignInError("expired", "The sign-in took too long. Try again.") from error
    except jwt.PyJWTError as error:
        raise SignInError("bad_token", "The sign-in could not be verified.") from error

    issuer = claims["iss"]
    if provider == "google":
        valid_issuer = issuer in GOOGLE_ISSUERS
    else:  # the "common" Microsoft address signs tokens with the account's own tenant
        tenant = claims.get("tid")
        valid_issuer = isinstance(tenant, str) and issuer == f"https://login.microsoftonline.com/{tenant}/v2.0"
    if not valid_issuer:
        raise SignInError("bad_token", "The sign-in could not be verified.")

    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, nonce):
        raise SignInError("bad_token", "The sign-in could not be verified.")

    subject = claims["sub"]
    if not isinstance(subject, str) or not 0 < len(subject) <= 255:
        raise SignInError("bad_token", "The sign-in could not be verified.")
    if profile is not None:
        profile.update(_clean_profile(claims))
    return subject


def finish(provider: str, *, code: str, returned_state: str, remembered: Optional[dict],
           client_id: str, client_secret: str, redirect_uri: str, http, profile: Optional[dict] = None,
           tokens_out: Optional[dict] = None) -> str:
    """The browser is back. Return the account's stable id, or raise SignInError.

    Pass a dict as `profile` to also receive the name and photo address, and a dict as `tokens_out`
    to also receive the access and refresh tokens (used only to connect a calendar)."""
    if not remembered or remembered.get("p") != provider:
        raise SignInError("expired", "The sign-in took too long or was opened twice. Try again.")
    if not returned_state or not hmac.compare_digest(str(returned_state), str(remembered.get("s", ""))):
        raise SignInError("bad_state", "The sign-in could not be verified. Try again.")
    doc = discovery(provider, http)
    tokens = http.post_form(doc["token_endpoint"], {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
        "code_verifier": remembered["v"],
    })
    if tokens_out is not None and isinstance(tokens, dict):
        for name in ("access_token", "refresh_token"):
            if isinstance(tokens.get(name), str):
                tokens_out[name] = tokens[name]
    id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
    if not isinstance(id_token, str):
        raise SignInError("bad_token", "The sign-in could not be verified.")
    return verify_id_token(provider, id_token, client_id=client_id, nonce=remembered["n"],
                           jwks_uri=doc["jwks_uri"], http=http, profile=profile)

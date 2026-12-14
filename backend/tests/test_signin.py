"""Sign-in checks, using a fake Google/Microsoft: a real RSA key made here, and tokens signed with it."""

import json
import time
import urllib.parse
from datetime import date

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from orbitly import auth, db, oidc

CLIENT_ID = "client-123"
REDIRECT = "http://localhost:8000/auth/google/callback"


def make_key(kid):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update(kid=kid, use="sig", alg="RS256")
    return pem, jwk


KEY_PEM, KEY_JWK = make_key("k1")
OTHER_PEM, _ = make_key("k1")  # a different key that claims to be k1 (a forged token)


class FakeProvider:
    """Stands in for the internet: answers the discovery, key and token addresses."""

    def __init__(self, id_token=None):
        self.id_token = id_token
        self.posted = []

    def get_json(self, url):
        if "openid-configuration" in url:
            return {"authorization_endpoint": "https://fake.example/auth", "token_endpoint": "https://fake.example/token",
                    "jwks_uri": "https://fake.example/keys"}
        if url == "https://fake.example/keys":
            return {"keys": [KEY_JWK]}
        raise AssertionError(url)

    def post_form(self, url, data):
        self.posted.append((url, data))
        return {"id_token": self.id_token}


@pytest.fixture(autouse=True)
def fresh_discovery():
    oidc._discovery_cache.clear()


def token(provider="google", pem=KEY_PEM, kid="k1", **override):
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1234567890", "nonce": "N",
              "iat": now, "exp": now + 600}
    if provider == "microsoft":
        claims.update(iss="https://login.microsoftonline.com/TENANT/v2.0", tid="TENANT")
    claims.update(override)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": kid})


def verify(id_token, provider="google", nonce="N"):
    return oidc.verify_id_token(provider, id_token, client_id=CLIENT_ID, nonce=nonce,
                                jwks_uri="https://fake.example/keys", http=FakeProvider())


# --- the token ---------------------------------------------------------------


def test_a_good_google_token_gives_the_account_id():
    assert verify(token()) == "1234567890"


def test_google_also_signs_without_the_https_part():
    assert verify(token(iss="accounts.google.com")) == "1234567890"


def test_a_good_microsoft_token_gives_the_account_id():
    assert verify(token("microsoft"), "microsoft") == "1234567890"


@pytest.mark.parametrize("what, id_token", [
    ("wrong audience", lambda: token(aud="someone-else")),
    ("wrong issuer", lambda: token(iss="https://evil.example")),
    ("wrong nonce", lambda: token(nonce="other")),
    ("missing nonce", lambda: token(nonce=None)),
    ("forged signature", lambda: token(pem=OTHER_PEM)),
    ("unknown key id", lambda: token(kid="unknown")),
    ("no subject", lambda: token(sub=None)),
    ("empty subject", lambda: token(sub="")),
    ("not a token", lambda: "this.is.not-a-token"),
])
def test_bad_google_tokens_are_refused(what, id_token):
    with pytest.raises(oidc.SignInError) as error:
        verify(id_token())
    assert error.value.code == "bad_token", what


def test_an_expired_token_is_refused():
    now = int(time.time())
    with pytest.raises(oidc.SignInError) as error:
        verify(token(iat=now - 7200, exp=now - 3600))
    assert error.value.code == "expired"


def test_microsoft_issuer_must_match_the_tenant_in_the_token():
    with pytest.raises(oidc.SignInError):
        verify(token("microsoft", iss="https://login.microsoftonline.com/OTHER/v2.0"), "microsoft")
    with pytest.raises(oidc.SignInError):
        verify(token("microsoft", tid=None), "microsoft")


def test_a_token_signed_with_none_or_hs256_is_refused():
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "x", "nonce": "N", "iat": now, "exp": now + 60}
    forged = jwt.encode(claims, "secret-secret-secret-secret-secret-12", algorithm="HS256", headers={"kid": "k1"})
    with pytest.raises(oidc.SignInError):
        verify(forged)


# --- the whole round trip -----------------------------------------------------


def test_start_builds_a_safe_address_and_remembers_the_secrets():
    address, remembered = oidc.start("google", CLIENT_ID, REDIRECT, FakeProvider())
    query = urllib.parse.parse_qs(urllib.parse.urlparse(address).query)
    assert address.startswith("https://fake.example/auth?")
    assert query["scope"] == ["openid"] and query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"] and query["state"] == [remembered["s"]]
    assert query["nonce"] == [remembered["n"]] and query["redirect_uri"] == [REDIRECT]
    assert "email" not in query["scope"][0] and "profile" not in query["scope"][0]


def finish(provider_fake, remembered, state=None, **over):
    args = dict(code="the-code", returned_state=state if state is not None else (remembered or {}).get("s", ""), remembered=remembered,
                client_id=CLIENT_ID, client_secret="shh", redirect_uri=REDIRECT, http=provider_fake)
    args.update(over)
    return oidc.finish("google", **args)


def test_full_sign_in_round_trip():
    fake = FakeProvider()
    _, remembered = oidc.start("google", CLIENT_ID, REDIRECT, fake)
    fake.id_token = token(nonce=remembered["n"])
    assert finish(fake, remembered) == "1234567890"
    url, sent = fake.posted[0]
    assert url == "https://fake.example/token" and sent["code"] == "the-code" and sent["code_verifier"] == remembered["v"]


def test_a_wrong_state_is_refused_before_anything_is_sent():
    fake = FakeProvider()
    _, remembered = oidc.start("google", CLIENT_ID, REDIRECT, fake)
    with pytest.raises(oidc.SignInError) as error:
        finish(fake, remembered, state="attacker-state")
    assert error.value.code == "bad_state" and fake.posted == []


def test_no_remembered_state_or_other_provider_is_refused():
    fake = FakeProvider()
    with pytest.raises(oidc.SignInError) as error:
        finish(fake, None)
    assert error.value.code == "expired"
    _, remembered = oidc.start("microsoft", CLIENT_ID, REDIRECT, fake)
    with pytest.raises(oidc.SignInError):
        finish(fake, remembered)  # started with Microsoft, came back as Google


def test_no_token_in_the_answer_is_refused():
    fake = FakeProvider(id_token=None)
    _, remembered = oidc.start("google", CLIENT_ID, REDIRECT, fake)
    with pytest.raises(oidc.SignInError):
        finish(fake, remembered)


# --- the cookies ---------------------------------------------------------------


def cfg(**over):
    base = dict(base_url="http://localhost:8000", secret="s" * 40, dev_login=False, allow_signups=False)
    base.update(over)
    return auth.Settings(**base)


def test_session_cookie_round_trip_and_tampering():
    config = cfg()
    cookie = auth.make_session(config, 7)
    assert auth.read_session(config, cookie) == 7
    assert auth.read_session(config, cookie[:-2] + "xx") is None
    assert auth.read_session(cfg(secret="other" * 10), cookie) is None
    assert auth.read_session(config, None) is None and auth.read_session(config, "") is None


def test_session_cookie_expires(monkeypatch):
    config = cfg()
    cookie = auth.make_session(config, 7)
    monkeypatch.setattr(auth, "SESSION_DAYS", -1)
    assert auth.read_session(config, cookie) is None


def test_a_session_cookie_cannot_be_used_as_the_sign_in_state_cookie():
    config = cfg()
    assert auth.read_oauth_state(config, auth.make_session(config, 7)) is None
    assert auth.read_session(config, auth.make_oauth_state(config, {"u": 7})) is None


def test_secure_cookies_follow_the_configured_address():
    assert cfg().secure_cookies is False
    assert cfg(base_url="https://orbitly.example").secure_cookies is True


def test_test_login_needs_the_switch_and_a_local_address():
    assert auth.dev_login_allowed(cfg(dev_login=True)) is True
    assert auth.dev_login_allowed(cfg(dev_login=False)) is False
    assert auth.dev_login_allowed(cfg(dev_login=True, base_url="https://orbitly.example")) is False
    assert auth.dev_login_allowed(cfg(dev_login=True, base_url="http://192.168.1.20:8000")) is False


def test_secret_is_kept_in_a_file_and_reused(tmp_path, monkeypatch):
    monkeypatch.delenv("ORBITLY_SECRET", raising=False)
    monkeypatch.setenv("ORBITLY_SECRET_FILE", str(tmp_path / "secret"))
    first = auth.settings().secret
    assert len(first) > 40 and auth.settings().secret == first
    monkeypatch.setenv("ORBITLY_SECRET", "from-env")
    assert auth.settings().secret == "from-env"


def test_settings_only_list_providers_with_both_keys(monkeypatch):
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ORBITLY_SECRET", "x" * 40)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    assert auth.settings().configured() == []
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    assert auth.settings().configured() == ["google"]


# --- accounts and their data -----------------------------------------------------


def make_event(conn, user_id, title="Meeting"):
    from orbitly.config import DEFAULT_ROTATION
    from orbitly.events import event_from_payload

    event = event_from_payload({"kind": "life", "day": "2026-12-16", "title": title, "start": "13:00", "end": "17:00"}, DEFAULT_ROTATION)
    return db.add_event(conn, event, user_id)


def test_first_real_account_takes_over_the_data_saved_before_sign_in(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    make_event(conn, 1, "Saved before sign-in")
    joseph = db.create_user(conn, "google", "g-1")
    assert joseph == 2
    assert [e.title for e in db.list_events(conn, joseph)] == ["Saved before sign-in"]
    assert db.list_events(conn, 1) == []


def test_data_is_handed_over_only_once(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    make_event(conn, 1, "Old")
    first = db.create_user(conn, "google", "g-1")
    make_event(conn, 1, "Added later under user 1")
    second = db.create_user(conn, "microsoft", "m-1")
    assert db.list_events(conn, second) == []
    assert [e.title for e in db.list_events(conn, first)] == ["Old"]


def test_test_login_never_takes_over_the_old_data(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    make_event(conn, 1, "Old")
    tester = db.create_user(conn, "dev", "dev")
    assert db.list_events(conn, tester) == [] and db.real_user_count(conn) == 0
    real = db.create_user(conn, "google", "g-1")
    assert [e.title for e in db.list_events(conn, real)] == ["Old"]


def test_same_person_gets_the_same_account_again(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    a = db.create_user(conn, "google", "g-1")
    assert db.find_user(conn, "google", "g-1") == a
    assert db.create_user(conn, "google", "g-1") == a
    assert db.find_user(conn, "microsoft", "g-1") is None


def test_accounts_cannot_see_or_change_each_others_data(tmp_path):
    from orbitly.config import DEFAULT_ROTATION
    from orbitly.events import event_from_payload, series_from_event
    from orbitly.rotation import DayException

    conn = db.connect(str(tmp_path / "a.db"))
    a, b = db.create_user(conn, "google", "a"), db.create_user(conn, "google", "b")
    saved = make_event(conn, a, "A's item")
    db.add_exception(conn, DayException(day=date(2026, 12, 16), kind="cancel"), a)
    series = db.add_series(conn, series_from_event(event_from_payload(
        {"kind": "meeting", "day": "2026-12-15", "title": "A's series", "start": "15:00", "end": "15:15",
         "repeat": {"every_weeks": 1, "count": 3}}, DEFAULT_ROTATION)), a)

    assert db.list_events(conn, b) == [] and db.list_exceptions(conn, b) == [] and db.list_series(conn, b) == []
    assert db.delete_event(conn, saved.id, b) is False
    assert db.update_event(conn, saved.id, saved, b) is False
    assert db.get_series(conn, series.id, b) is None
    assert db.delete_series(conn, series.id, b) is False
    assert db.add_skip(conn, series.id, date(2026, 12, 22), b) is False
    assert db.add_skip(conn, series.id, date(2026, 12, 22), a) is True
    assert db.remove_skip(conn, series.id, date(2026, 12, 22), b) is False
    assert db.delete_exception(conn, 1, b) is False
    assert len(db.list_events(conn, a)) == 1


def test_deleting_an_account_removes_its_data_and_only_its_data(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    a, b = db.create_user(conn, "google", "a"), db.create_user(conn, "google", "b")
    make_event(conn, a)
    make_event(conn, b, "B's")
    db.delete_user(conn, a)
    assert not db.user_exists(conn, a) and db.user_exists(conn, b)
    assert db.list_events(conn, a) == [] and [e.title for e in db.list_events(conn, b)] == ["B's"]


# --- name and photo from the sign-in ----------------------------------------------


def test_start_asks_only_for_what_it_is_told_to():
    address, _ = oidc.start("google", CLIENT_ID, REDIRECT, FakeProvider(), scope="openid profile")
    assert urllib.parse.parse_qs(urllib.parse.urlparse(address).query)["scope"] == ["openid profile"]
    assert "email" not in address.split("scope=")[1].split("&")[0]


def test_name_and_photo_are_read_from_a_verified_token():
    profile = {}
    id_token = token(name="  Joseph   Fornito ", picture="https://lh3.googleusercontent.com/a/photo=s96-c", email="x@example.com")
    oidc.verify_id_token("google", id_token, client_id=CLIENT_ID, nonce="N",
                         jwks_uri="https://fake.example/keys", http=FakeProvider(), profile=profile)
    assert profile == {"name": "Joseph Fornito", "picture": "https://lh3.googleusercontent.com/a/photo=s96-c"}  # no email kept


def test_odd_names_and_photo_addresses_are_dropped():
    profile = {}
    id_token = token(name=42, picture="javascript:alert(1)")
    oidc.verify_id_token("google", id_token, client_id=CLIENT_ID, nonce="N",
                         jwks_uri="https://fake.example/keys", http=FakeProvider(), profile=profile)
    assert profile == {}
    profile = {}
    id_token = token(picture="http://insecure.example/p.png")
    oidc.verify_id_token("google", id_token, client_id=CLIENT_ID, nonce="N",
                         jwks_uri="https://fake.example/keys", http=FakeProvider(), profile=profile)
    assert profile == {}


def test_profile_is_optional_and_saved_per_account(tmp_path):
    assert verify(token(name="Someone")) == "1234567890"  # callers that ignore the profile still work
    conn = db.connect(str(tmp_path / "p.db"))
    one, two = db.create_user(conn, "google", "g-1"), db.create_user(conn, "google", "g-2")
    assert db.get_profile(conn, one) == {"name": None, "picture": None}
    db.set_profile(conn, one, "Joseph", "https://example.com/p.png")
    assert db.get_profile(conn, one) == {"name": "Joseph", "picture": "https://example.com/p.png"}
    assert db.get_profile(conn, two) == {"name": None, "picture": None}


def test_an_older_database_gets_the_new_columns(tmp_path):
    import sqlite3

    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, provider TEXT NOT NULL, subject TEXT NOT NULL, "
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (provider, subject))")
    old.execute("INSERT INTO users (id, provider, subject) VALUES (2, 'google', 'g-1')")
    old.commit()
    old.close()
    conn = db.connect(path)
    assert db.get_profile(conn, 2) == {"name": None, "picture": None}

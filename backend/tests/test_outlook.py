"""Outlook calendar: only times come in, the saved key is locked, and a sync never touches your own items."""

import sqlite3
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from orbitly import db, oidc, outlook, secretbox
from test_signin import CLIENT_ID, KEY_JWK, REDIRECT, token

TZ = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 14, 19, 0, tzinfo=TZ)
SECRET = "s" * 40


def item(start, end, **extra):
    return {"start": {"dateTime": start + ".0000000", "timeZone": "UTC"},
            "end": {"dateTime": end + ".0000000", "timeZone": "UTC"}, "isAllDay": False, "isCancelled": False,
            "showAs": "busy", **extra}


class FakeMicrosoft:
    """Stands in for Microsoft: the token address and the calendar address."""

    def __init__(self, pages=None, refresh_error=None, graph_error=None):
        self.pages = pages if pages is not None else [{"value": []}]
        self.refresh_error, self.graph_error = refresh_error, graph_error
        self.posted, self.requested = [], []

    def get_json(self, url, headers=None):
        if "openid-configuration" in url:
            return {"authorization_endpoint": "https://fake.example/auth", "token_endpoint": "https://fake.example/token",
                    "jwks_uri": "https://fake.example/keys"}
        self.requested.append((url, headers))
        if self.graph_error:
            raise self.graph_error
        return self.pages[len(self.requested) - 1]

    def post_form(self, url, data):
        self.posted.append((url, data))
        if self.refresh_error:
            raise self.refresh_error
        return {"access_token": "access-1", "refresh_token": "refresh-2"}


@pytest.fixture(autouse=True)
def fresh_discovery():
    oidc._discovery_cache.clear()


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(str(tmp_path / "o.db"))
    yield connection
    connection.close()


def linked_user(conn, refresh="refresh-1"):
    user = db.create_user(conn, "google", "g-1")
    db.save_outlook_link(conn, user, secretbox.lock(SECRET, refresh))
    return user


def run_sync(conn, user, http):
    return outlook.sync(conn, user, secret=SECRET, client_id="cid", client_secret="csec", http=http, now=NOW, tz=TZ)


# --- the lock ---------------------------------------------------------------------


def test_secretbox_round_trip_and_tampering():
    locked = secretbox.lock(SECRET, "my-refresh-token")
    assert "my-refresh-token" not in locked
    assert secretbox.unlock(SECRET, locked) == "my-refresh-token"
    assert secretbox.unlock("x" * 40, locked) is None  # another secret cannot open it
    assert secretbox.unlock(SECRET, locked[:-4] + "AAAA") is None  # a changed copy is refused


def test_the_saved_key_is_never_stored_in_plain_text(conn, tmp_path):
    user = db.create_user(conn, "google", "g-1")
    outlook.connect(conn, user, SECRET, {"refresh_token": "plain-refresh-token", "access_token": "a"})
    raw = sqlite3.connect(str(tmp_path / "o.db")).execute("SELECT refresh_token FROM outlook_links").fetchone()[0]
    assert "plain-refresh-token" not in raw
    with pytest.raises(oidc.SignInError):
        outlook.connect(conn, user, SECRET, {"access_token": "only-access"})  # no refresh token: not connected


# --- turning Graph's answer into items ----------------------------------------------


def test_meetings_become_times_only_in_amsterdam_time():
    events = outlook.to_events([item("2026-12-15T14:00:00", "2026-12-15T15:00:00")], TZ)
    assert len(events) == 1
    only = events[0]
    assert (only.title, only.kind, only.source) == ("Outlook meeting", "meeting", "outlook")
    assert only.start.strftime("%H:%M") == "15:00" and only.end.strftime("%H:%M") == "16:00"  # UTC+1 in December
    assert only.day == date(2026, 12, 15)


def test_all_day_cancelled_free_and_broken_items_are_skipped():
    items = [
        item("2026-12-15T00:00:00", "2026-12-16T00:00:00", isAllDay=True),
        item("2026-12-15T10:00:00", "2026-12-15T11:00:00", isCancelled=True),
        item("2026-12-15T12:00:00", "2026-12-15T13:00:00", showAs="free"),
        item("2026-12-15T12:00:00", "2026-12-15T12:00:00"),  # zero length
        {"start": {}, "end": {}}, "not even a dict", None,
        item("2026-12-15T09:00:00", "2026-12-15T09:30:00", showAs="tentative"),
    ]
    events = outlook.to_events(items, TZ)
    assert [e.start.strftime("%H:%M") for e in events] == ["10:00"]


def test_a_meeting_over_midnight_is_cut_at_the_end_of_its_first_day():
    events = outlook.to_events([item("2026-12-15T22:30:00", "2026-12-16T01:00:00")], TZ)  # 23:30 to 02:00 local
    assert events[0].day == date(2026, 12, 15) and events[0].end.strftime("%H:%M") == "23:59"


def test_the_calendar_request_never_asks_for_titles_or_people():
    address = outlook._view_address(date(2026, 12, 13), date(2027, 2, 12), TZ)
    select = address.split("%24select=")[1].split("&")[0]
    for secret_field in ("subject", "attendees", "organizer", "location", "body"):
        assert secret_field not in select
    assert address.startswith("https://graph.microsoft.com/v1.0/me/calendarView?")


# --- a sync -------------------------------------------------------------------------


def test_a_sync_replaces_outlook_items_and_leaves_your_own_alone(conn):
    user = linked_user(conn)
    from orbitly.config import DEFAULT_ROTATION
    from orbitly.events import event_from_payload

    mine = db.add_event(conn, event_from_payload({"kind": "meeting", "day": "2026-12-16", "title": "My own", "start": "09:00", "end": "10:00"}, DEFAULT_ROTATION), user)
    fake = FakeMicrosoft(pages=[{"value": [item("2026-12-15T14:00:00", "2026-12-15T15:00:00")]}])
    assert run_sync(conn, user, fake) == {"ok": True, "count": 1}
    assert [e.title for e in db.list_events(conn, user)] == ["Outlook meeting", "My own"]

    fake = FakeMicrosoft(pages=[{"value": [item("2026-12-17T08:00:00", "2026-12-17T09:00:00")]}])
    run_sync(conn, user, fake)  # the 15 Dec meeting was moved in Outlook: the old copy must go
    days = [(e.day.isoformat(), e.source) for e in db.list_events(conn, user)]
    assert days == [("2026-12-16", "manual"), ("2026-12-17", "outlook")]
    assert mine.id in [e.id for e in db.list_events(conn, user)]


def test_the_new_key_microsoft_hands_back_is_saved_locked(conn):
    user = linked_user(conn, "refresh-1")
    fake = FakeMicrosoft()
    run_sync(conn, user, fake)
    sent = fake.posted[0][1]
    assert sent["grant_type"] == "refresh_token" and sent["refresh_token"] == "refresh-1"
    link = db.get_outlook_link(conn, user)
    assert secretbox.unlock(SECRET, link["refresh_token"]) == "refresh-2" and link["state"] == "ok" and link["last_sync"]
    assert fake.requested[0][1]["Authorization"] == "Bearer access-1"


def test_more_pages_are_followed_but_never_to_another_site(conn):
    user = linked_user(conn)
    two = FakeMicrosoft(pages=[
        {"value": [item("2026-12-15T10:00:00", "2026-12-15T11:00:00")], "@odata.nextLink": "https://graph.microsoft.com/v1.0/next"},
        {"value": [item("2026-12-15T12:00:00", "2026-12-15T13:00:00")]},
    ])
    assert run_sync(conn, user, two)["count"] == 2
    evil = FakeMicrosoft(pages=[{"value": [], "@odata.nextLink": "https://evil.example/steal"}])
    assert run_sync(conn, user, evil)["needs_reconnect"] is True and len(evil.requested) == 1


def test_a_refused_key_asks_for_reconnecting_and_keeps_the_items(conn):
    user = linked_user(conn)
    run_sync(conn, user, FakeMicrosoft(pages=[{"value": [item("2026-12-15T14:00:00", "2026-12-15T15:00:00")]}]))
    refused = FakeMicrosoft(refresh_error=oidc.SignInError("provider_refused", "no"))
    assert run_sync(conn, user, refused) == {"ok": False, "needs_reconnect": True}
    assert db.get_outlook_link(conn, user)["state"] == "reconnect"
    assert len(db.list_events(conn, user)) == 1  # nothing is wiped because of a refused key


def test_a_busy_microsoft_is_only_a_temporary_problem(conn):
    user = linked_user(conn)
    busy = FakeMicrosoft(graph_error=oidc.SignInError("provider_unreachable", "later"))
    assert run_sync(conn, user, busy) == {"ok": False, "temporary": True}
    assert db.get_outlook_link(conn, user)["state"] == "ok"


def test_a_key_that_cannot_be_unlocked_needs_reconnecting(conn):
    user = db.create_user(conn, "google", "g-1")
    db.save_outlook_link(conn, user, secretbox.lock("another-secret-entirely-another-secret", "r"))
    assert run_sync(conn, user, FakeMicrosoft()) == {"ok": False, "needs_reconnect": True}


def test_syncs_are_spaced_out():
    assert outlook.is_due(None, NOW) and outlook.is_due({"last_sync": None}, NOW)
    assert not outlook.is_due({"last_sync": (NOW - timedelta(seconds=60)).isoformat()}, NOW)
    assert outlook.is_due({"last_sync": (NOW - timedelta(seconds=301)).isoformat()}, NOW)


def test_disconnect_removes_the_key_and_every_outlook_item_but_not_other_items(conn):
    user = linked_user(conn)
    other = db.create_user(conn, "google", "g-2")
    db.save_outlook_link(conn, other, secretbox.lock(SECRET, "theirs"))
    run_sync(conn, user, FakeMicrosoft(pages=[{"value": [item("2026-12-15T14:00:00", "2026-12-15T15:00:00")]}]))
    run_sync(conn, other, FakeMicrosoft(pages=[{"value": [item("2026-12-15T10:00:00", "2026-12-15T11:00:00")]}]))
    assert db.delete_outlook_link(conn, user) == 1
    assert db.get_outlook_link(conn, user) is None and db.list_events(conn, user) == []
    assert len(db.list_events(conn, other)) == 1 and db.get_outlook_link(conn, other)  # someone else's data is untouched


def test_deleting_the_account_deletes_the_connection(conn):
    user = linked_user(conn)
    db.delete_user(conn, user)
    assert db.get_outlook_link(conn, user) is None


def test_synced_items_can_be_told_apart(conn):
    user = linked_user(conn)
    run_sync(conn, user, FakeMicrosoft(pages=[{"value": [item("2026-12-15T14:00:00", "2026-12-15T15:00:00")]}]))
    event = db.list_events(conn, user)[0]
    assert db.event_source(conn, event.id, user) == "outlook"
    assert db.event_source(conn, event.id, user + 99) is None  # another user cannot even see it


# --- the Microsoft round trip hands back the tokens ----------------------------------


def test_finish_can_hand_back_the_tokens_for_a_calendar_connection():
    class Provider:
        def __init__(self):
            self.id_token = token("microsoft")

        def get_json(self, url, headers=None):
            if "openid-configuration" in url:
                return {"authorization_endpoint": "https://fake.example/auth", "token_endpoint": "https://fake.example/token",
                        "jwks_uri": "https://fake.example/keys"}
            return {"keys": [KEY_JWK]}

        def post_form(self, url, data):
            return {"id_token": self.id_token, "access_token": "acc", "refresh_token": "ref"}

    fake = Provider()
    _, remembered = oidc.start("microsoft", CLIENT_ID, REDIRECT, fake, scope=outlook.SCOPE)
    tokens = {}
    fake.id_token = token("microsoft", nonce=remembered["n"])
    subject = oidc.finish("microsoft", code="c", returned_state=remembered["s"], remembered=remembered,
                          client_id=CLIENT_ID, client_secret="x", redirect_uri=REDIRECT, http=fake, tokens_out=tokens)
    assert subject == "1234567890" and tokens == {"access_token": "acc", "refresh_token": "ref"}


def test_start_asks_microsoft_for_calendar_access_read_only():
    class Provider:
        def get_json(self, url, headers=None):
            return {"authorization_endpoint": "https://fake.example/auth", "token_endpoint": "https://fake.example/token",
                    "jwks_uri": "https://fake.example/keys"}

    address, _ = oidc.start("microsoft", CLIENT_ID, REDIRECT, Provider(), scope=outlook.SCOPE)
    assert "Calendars.Read" in address and "ReadWrite" not in address and "offline_access" in address

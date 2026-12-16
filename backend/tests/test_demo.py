"""Demo mode: invented data only, one throw-away account per visitor, nothing real reachable."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from orbitly import auth, db, demo  # noqa: E402

TZ = ZoneInfo("Europe/Amsterdam")


def _app(tmp_path, monkeypatch, demo_on=True):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "demo.db"))
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET",
                 "ORBITLY_DEV_LOGIN", "ORBITLY_OWNER_USER", "ORBITLY_DEMO"):
        monkeypatch.delenv(name, raising=False)
    if demo_on:
        monkeypatch.setenv("ORBITLY_DEMO", "1")
    from orbitly.main import app

    return app


def _window():
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.weekday())
    return {"start": monday.isoformat(), "end": (monday + timedelta(days=20)).isoformat()}


def _visit(app):
    visitor = TestClient(app)
    reply = visitor.get("/auth/demo/login", follow_redirects=False)
    assert reply.status_code == 303
    return visitor


def test_demo_login_does_not_exist_outside_demo_mode(tmp_path, monkeypatch):
    visitor = TestClient(_app(tmp_path, monkeypatch, demo_on=False))
    assert visitor.get("/auth/demo/login", follow_redirects=False).status_code == 404


def test_demo_login_gives_a_signed_in_visitor_with_invented_items(tmp_path, monkeypatch):
    visitor = _visit(_app(tmp_path, monkeypatch))
    me = visitor.get("/auth/me").json()
    assert me["signed_in"] is True and me["demo"] is True
    assert me["is_owner"] is True   # every demo visitor plays the owner of their own demo support desk
    assert me["providers"] == [] and me["dev"] is False
    events = visitor.get("/events", params=_window()).json()
    titles = {item["title"] for item in events}
    assert {"Team planning", "Parcel delivery"} <= titles


def test_every_visitor_has_their_own_account_and_data(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    first, second = _visit(app), _visit(app)
    assert first.get("/auth/me").json()["account_number"] != second.get("/auth/me").json()["account_number"]
    first.delete("/data")
    assert first.get("/events", params=_window()).json() == []
    assert len(second.get("/events", params=_window()).json()) >= 1  # the other visitor still has theirs


def test_demo_is_closed_to_real_sign_in_and_outlook(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    # _app clears the keys; set them after, to prove the demo ignores them
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"):
        monkeypatch.setenv(name, "value")
    visitor = _visit(app)
    assert visitor.get("/auth/me").json()["providers"] == []
    assert visitor.get("/auth/google/login", follow_redirects=False).status_code == 404
    assert visitor.get("/outlook/status").json()["available"] is False


# --- the SupportGuard part of the demo ---------------------------------------------


def _with_engine(tmp_path, monkeypatch, engine):
    from test_reports import FakeSupportGuard

    app = _app(tmp_path, monkeypatch)
    from orbitly import main

    monkeypatch.setattr(main, "_support_client", lambda: engine)
    return app


def test_every_visitor_plays_the_owner_of_a_desk_full_of_invented_customers(tmp_path, monkeypatch):
    from test_reports import ANSWER, FakeSupportGuard

    visitor = _visit(_with_engine(tmp_path, monkeypatch, FakeSupportGuard(ANSWER)))
    assert visitor.get("/auth/me").json()["is_owner"] is True
    inbox = visitor.get("/support/inbox").json()
    assert sorted(r["subject"] for r in inbox["reports"]) == sorted(s for s, _ in demo.SAMPLE_TICKETS)
    assert len({r["number"] for r in inbox["reports"]}) == len(demo.SAMPLE_TICKETS)  # each one is a different customer
    assert visitor.get("/reports").json() == []  # as a customer the visitor has not written anything yet
    assert all(r["checked"] and r["route"] for r in inbox["reports"])  # SupportGuard already looked at each one


def test_a_visitor_only_sees_and_opens_their_own_tickets(tmp_path, monkeypatch):
    from test_reports import ANSWER, FakeSupportGuard

    app = _with_engine(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    first, second = _visit(app), _visit(app)
    mine = {r["id"] for r in first.get("/support/inbox").json()["reports"]}
    theirs = {r["id"] for r in second.get("/support/inbox").json()["reports"]}
    assert len(mine) == len(demo.SAMPLE_TICKETS) and mine.isdisjoint(theirs)
    other_id = next(iter(theirs))
    assert first.get(f"/support/reports/{other_id}").status_code == 404
    assert first.post(f"/support/reports/{other_id}/reply", json={"text": "hi"}).status_code == 404
    assert first.delete(f"/support/reports/{other_id}").status_code == 404
    assert first.get(f"/support/reports/{other_id}/brief").status_code == 404


def test_the_whole_loop_works_in_the_demo(tmp_path, monkeypatch):
    from test_reports import ANSWER, FakeSupportGuard

    engine = FakeSupportGuard(ANSWER)
    visitor = _visit(_with_engine(tmp_path, monkeypatch, engine))
    made = visitor.post("/reports", json={"subject": "Calendar", "body": "My meeting is not showing"})
    assert made.status_code == 201
    report_id = made.json()["id"]
    detail = visitor.get(f"/support/reports/{report_id}").json()
    assert detail["case"]["citations"] == ["KB-101"]
    assert visitor.get(f"/support/reports/{report_id}/brief").status_code == 200
    visitor.post(f"/support/reports/{report_id}/reply", json={"text": "Try Update now."})
    mine = next(r for r in visitor.get("/reports").json() if r["id"] == report_id)
    assert mine["state"]["code"] == "PENDING" and mine["messages"][-1]["text"] == "Try Update now."


def test_demo_refuses_screenshots_and_the_language_model(tmp_path, monkeypatch):
    from test_reports import ANSWER, FakeSupportGuard

    monkeypatch.delenv("SUPPORTGUARD_MODEL", raising=False)
    monkeypatch.delenv("ORBITLY_DRAFT_MODEL", raising=False)
    visitor = _visit(_with_engine(tmp_path, monkeypatch, FakeSupportGuard(ANSWER)))
    shot = {"data": "aGVsbG8="}
    assert visitor.post("/reports", json={"subject": "a", "body": "b", "images": [shot]}).status_code == 422
    report_id = visitor.get("/support/inbox").json()["reports"][0]["id"]
    reply = visitor.post(f"/support/reports/{report_id}/draft", json={})
    assert reply.status_code == 502 and "demo" in reply.json()["detail"]


def test_expired_demo_accounts_take_their_tickets_with_them(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    user = db.create_user(conn, "demo", "old")
    report = demo.add_sample_reports(conn, user, "2026-12-15T00:00:00+00:00")
    assert db.count_demo_users(conn) == 1  # the invented customers are not visitors
    conn.execute("UPDATE users SET created_at = datetime('now', '-25 hours') WHERE id = ?", (user,))
    conn.commit()
    assert sorted(demo.expire(conn)) == sorted(report)
    assert db.list_reports(conn) == []


def test_old_demo_accounts_are_removed(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    old = db.create_user(conn, "demo", "old")
    new = db.create_user(conn, "demo", "new")
    conn.execute("UPDATE users SET created_at = datetime('now', '-25 hours') WHERE id = ?", (old,))
    conn.commit()
    demo.seed(conn, old, date(2026, 12, 15), TZ)
    assert db.delete_old_demo_users(conn, 24) == 1
    assert not db.user_exists(conn, old) and db.user_exists(conn, new)
    assert db.list_events(conn, user_id=old) == []
    assert db.list_series(conn, user_id=old) == []


def test_demo_is_full_after_the_limit(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "a.db"))
    monkeypatch.setattr(demo, "MAX_DEMO_ACCOUNTS", 2)
    assert demo.start_visit(conn, date(2026, 12, 15), TZ)
    assert demo.start_visit(conn, date(2026, 12, 15), TZ)
    assert demo.start_visit(conn, date(2026, 12, 15), TZ) == 0


def test_demo_accounts_never_take_over_real_data(tmp_path):
    conn = db.connect(str(tmp_path / "a.db"))
    demo.start_visit(conn, date(2026, 12, 15), TZ)
    assert db.real_user_count(conn) == 0  # a demo visitor is not a real account


def test_a_demo_cookie_does_not_open_the_real_app(monkeypatch):
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    monkeypatch.setenv("ORBITLY_DEMO", "1")
    demo_settings = auth.settings()
    monkeypatch.delenv("ORBITLY_DEMO")
    real_settings = auth.settings()
    cookie = auth.make_session(demo_settings, 2)
    assert auth.read_session(demo_settings, cookie) == 2
    assert auth.read_session(real_settings, cookie) is None


def test_demo_login_can_go_straight_to_the_desk_but_only_there(tmp_path, monkeypatch):
    """The desk page links to /auth/demo/login?to=/desk; any other target must fall back to the home page."""
    app = _app(tmp_path, monkeypatch)
    to_desk = TestClient(app).get("/auth/demo/login?to=/desk", follow_redirects=False)
    assert to_desk.status_code == 303 and to_desk.headers["location"] == "/desk"
    elsewhere = TestClient(app).get("/auth/demo/login?to=https://example.com", follow_redirects=False)
    assert elsewhere.status_code == 303 and elsewhere.headers["location"] == "/"

"""Your own rotation through the web API. Skipped automatically when FastAPI is not installed."""

import pytest

from orbitly import db as real_db
from test_rotation_settings import GOOD

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402


def _client(tmp_path, monkeypatch, subject):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET", "ORBITLY_DEV_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    from orbitly import auth
    from orbitly.main import app

    conn = real_db.connect()
    user = real_db.create_user(conn, "google", subject)
    conn.close()
    visitor = TestClient(app)
    visitor.cookies.set(auth.SESSION_COOKIE, auth.make_session(auth.settings(), user))
    return visitor


def test_api_default_then_save_then_reset(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, "x")
    start = client.get("/rotation").json()
    assert start["is_default"] is True and len(start["week_pattern"]) == 7
    saved = client.put("/rotation", json=GOOD)
    assert saved.status_code == 200 and saved.json()["week_pattern"] == ["night", "normal", "off"]
    assert client.get("/rotation").json()["is_default"] is False
    shifts = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-14"}).json()["shifts"]
    assert shifts and shifts[0]["kind"] == "normal"                   # week 2 of the saved rotation
    assert client.delete("/rotation").json()["is_default"] is True


def test_api_refuses_a_bad_rotation_with_a_reason(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, "y")
    reply = client.put("/rotation", json={**GOOD, "anchor_monday": "2026-12-08"})
    assert reply.status_code == 422 and "Monday" in reply.json()["detail"]
    assert client.get("/rotation").json()["is_default"] is True


def test_api_day_changes_use_your_own_shift_times(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, "z")
    client.put("/rotation", json={**GOOD, "templates": {"normal": {"start": "06:00", "end": "14:00"},
                                                         "night": {"start": "22:30", "end": "07:00"}}})
    made = client.post("/exceptions", json={"day": "2026-12-19", "kind": "extra", "preset": "normal"})
    assert made.status_code == 201
    shifts = client.get("/shifts", params={"start": "2026-12-19", "end": "2026-12-19"}).json()["shifts"]
    assert shifts[0]["start"].endswith(("06:00:00+01:00",)) or "T06:00" in shifts[0]["start"]

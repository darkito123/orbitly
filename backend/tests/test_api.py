"""Tests of the web layer. They are skipped automatically when FastAPI is not installed."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "api.db"))
    from orbitly.main import app

    return TestClient(app)


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_web_app_is_served_next_to_the_api(client):
    page = client.get("/")
    assert page.status_code == 200 and "Orbitly" in page.text
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/rotation").json()["timezone"] == "Europe/Amsterdam"  # API still wins


def test_next_during_the_night_shift(client):
    reply = client.get("/next", params={"now": "2026-12-09T00:19:00+01:00"}).json()
    assert reply["in_progress"] is True
    assert reply["shift"]["kind"] == "night"


def test_next_without_a_time_zone_is_rejected(client):
    assert client.get("/next", params={"now": "2026-12-09T00:19:00"}).status_code == 422


def test_shifts_range(client):
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-18"}).json()
    assert len(reply["shifts"]) == 5
    assert {s["kind"] for s in reply["shifts"]} == {"normal"}


def test_leave_then_undo(client):
    created = client.post("/exceptions", json={"day": "2026-12-14", "kind": "leave", "reason": "vacation"})
    assert created.status_code == 201
    exc_id = created.json()["id"]
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-14"}).json()
    assert reply["shifts"] == [] and reply["markers"][0]["reason"] == "vacation"
    assert client.delete(f"/exceptions/{exc_id}").status_code == 204
    reply = client.get("/shifts", params={"start": "2026-12-14", "end": "2026-12-14"}).json()
    assert len(reply["shifts"]) == 1
    assert client.delete(f"/exceptions/{exc_id}").status_code == 404


def test_bad_exception_gets_a_plain_message(client):
    reply = client.post("/exceptions", json={"day": "2026-12-14", "kind": "leave"})
    assert reply.status_code == 422
    assert "reason" in reply.json()["detail"]

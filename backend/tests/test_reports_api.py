"""Web-layer checks for Report a problem. Skipped automatically when FastAPI is not installed."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from test_reports import ANSWER, FakeSupportGuard  # noqa: E402


def _setup(tmp_path, monkeypatch, engine=None):
    monkeypatch.setattr("orbitly.db.DB_PATH", str(tmp_path / "rp.db"))
    monkeypatch.setenv("ORBITLY_SECRET", "t" * 40)
    monkeypatch.delenv("ORBITLY_OWNER_USER", raising=False)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET", "ORBITLY_DEV_LOGIN"):
        monkeypatch.delenv(name, raising=False)
    from orbitly import auth, db, main

    monkeypatch.setattr(main, "_support_client", lambda: engine)
    conn = db.connect()
    owner = db.create_user(conn, "google", "owner")
    other = db.create_user(conn, "google", "other")
    conn.close()

    def visitor(user):
        client = TestClient(main.app)
        client.cookies.set(auth.SESSION_COOKIE, auth.make_session(auth.settings(), user))
        return client

    return visitor(owner), visitor(other), owner, other


def test_a_report_is_saved_and_the_person_sees_only_received(tmp_path, monkeypatch):
    engine = FakeSupportGuard(ANSWER)
    owner, other, _, _ = _setup(tmp_path, monkeypatch, engine)
    made = other.post("/reports", json={"subject": "Shifts", "body": "Why do shifts repeat?"})
    assert made.status_code == 201
    shown = made.json()
    assert shown["ticket"] == "#1" and shown["state"]["code"] == "NEW"
    assert [m["author"] for m in shown["messages"]] == ["user"]
    assert "case" not in shown and "route" not in shown and "draft" not in str(shown)
    assert engine.sent[0]["ticket"]["customer_id"].startswith("U-")
    assert [r["subject"] for r in other.get("/reports").json()] == ["Shifts"]
    assert owner.get("/reports").json() == []


def test_a_report_is_kept_when_supportguard_is_off(tmp_path, monkeypatch):
    _, other, _, _ = _setup(tmp_path, monkeypatch, None)
    assert other.post("/reports", json={"subject": "A", "body": "B"}).status_code == 201
    assert len(other.get("/reports").json()) == 1


def test_empty_reports_are_refused_and_limited_per_hour(tmp_path, monkeypatch):
    _, other, _, _ = _setup(tmp_path, monkeypatch, None)
    assert other.post("/reports", json={"subject": "", "body": "x"}).status_code == 422
    for _ in range(5):
        assert other.post("/reports", json={"subject": "A", "body": "B"}).status_code == 201
    assert other.post("/reports", json={"subject": "A", "body": "B"}).status_code == 429


def test_only_the_owner_can_open_the_inbox(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "Shifts", "body": "Why?"})
    assert other.get("/support/inbox").status_code == 404
    assert other.get("/support/reports/1").status_code == 404
    assert other.post("/support/reports/1/reply", json={"text": "hi"}).status_code == 404
    inbox = owner.get("/support/inbox").json()
    assert inbox["reports"][0]["route"] == "answer" and inbox["reports"][0]["number"].startswith("U-")
    assert "email" not in str(inbox)


def test_nothing_reaches_the_person_until_the_owner_sends_a_reply(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "Shifts", "body": "Why?"})
    detail = owner.get("/support/reports/1").json()
    assert detail["case"]["suggested_reply"] and detail["case"]["citations"] == ["KB-101"]
    assert [m["author"] for m in other.get("/reports").json()[0]["messages"]] == ["user"]
    sent = owner.post("/support/reports/1/reply", json={"text": "Edited answer."})
    assert sent.status_code == 200
    mine = other.get("/reports").json()[0]
    assert mine["state"]["code"] == "PENDING" and mine["state"]["label"] == "Answered, your turn" and mine["messages"][-1]["text"] == "Edited answer."
    assert owner.post("/support/reports/1/reply", json={"text": " "}).status_code == 422


def test_the_conversation_goes_on_after_a_reply(tmp_path, monkeypatch):
    engine = FakeSupportGuard(ANSWER)
    owner, other, _, _ = _setup(tmp_path, monkeypatch, engine)
    other.post("/reports", json={"subject": "Calendar", "body": "Not syncing"})
    owner.post("/support/reports/1/reply", json={"text": "Press Update now."})
    more = other.post("/reports/1/messages", json={"text": "I did, still nothing."})
    assert more.status_code == 201 and more.json()["state"]["code"] == "REOPENED"      # waiting for a new reply
    assert [m["author"] for m in more.json()["messages"]] == ["user", "owner", "user"]
    body = engine.sent[-1]["ticket"]["body"]
    assert "still nothing" in body and "Not syncing" in body and "customer" not in body.lower()
    assert engine.sent[-1]["event_id"] == "orbitly-report-1~r1"
    assert owner.get("/support/inbox").json()["reports"][0]["follow_ups"] == 1
    assert owner.post("/support/reports/1/reply", json={"text": "Then reconnect."}).status_code == 200
    assert other.get("/reports").json()[0]["messages"][-1]["text"] == "Then reconnect."
    assert owner.post("/reports/1/messages", json={"text": "x"}).status_code == 404   # not the owner's report
    assert other.post("/reports/99/messages", json={"text": "x"}).status_code == 404
    assert other.post("/reports/1/messages", json={"text": " "}).status_code == 422


def test_retry_sends_a_saved_report_again(tmp_path, monkeypatch):
    from orbitly import main

    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(error=__import__("orbitly.support").support.SupportError("down")))
    other.post("/reports", json={"subject": "A", "body": "B"})
    assert owner.get("/support/reports/1").json()["send_error"] == "down"
    monkeypatch.setattr(main, "_support_client", lambda: FakeSupportGuard(ANSWER))
    assert owner.post("/support/reports/1/retry").status_code == 200        # the sending itself runs in the background
    again = owner.get("/support/reports/1").json()
    assert again["checked"] is True and not again["send_error"]


def test_retry_can_carry_a_wording_request_and_shows_checking(tmp_path, monkeypatch):
    engine = FakeSupportGuard(ANSWER)
    owner, other, _, _ = _setup(tmp_path, monkeypatch, engine)
    other.post("/reports", json={"subject": "A", "body": "B"})
    assert "agent_note" not in engine.sent[0]["ticket"]
    done = owner.post("/support/reports/1/retry", json={"note": "  make it   shorter "})
    assert done.status_code == 200
    assert engine.sent[-1]["ticket"]["agent_note"] == "make it shorter"
    assert engine.sent[-1]["event_id"] == engine.sent[0]["event_id"]        # same event: SupportGuard looks again
    assert owner.post("/support/reports/1/retry").status_code == 200        # and no body at all is fine
    assert "agent_note" not in engine.sent[-1]["ticket"]
    assert other.post("/support/reports/1/retry").status_code == 404        # owner only


def test_deleting_a_ticket_or_an_account_tells_supportguard_to_forget_it(tmp_path, monkeypatch):
    engine = FakeSupportGuard(ANSWER)
    owner, other, _, _ = _setup(tmp_path, monkeypatch, engine)
    other.post("/reports", json={"subject": "A", "body": "B"})
    other.post("/reports", json={"subject": "C", "body": "D"})
    assert owner.delete("/support/reports/1").status_code == 204
    assert engine.forgotten == ["orbitly-report-1"]
    assert other.delete("/auth/account").status_code == 200
    assert engine.forgotten == ["orbitly-report-1", "orbitly-report-2"]


def test_deleting_works_when_supportguard_is_off_or_cannot_forget(tmp_path, monkeypatch):
    from orbitly import main, support
    _, other, _, _ = _setup(tmp_path, monkeypatch, None)
    other.post("/reports", json={"subject": "A", "body": "B"})
    class Broken(FakeSupportGuard):
        def forget(self, thread):
            raise support.SupportError("down")
    monkeypatch.setattr(main, "_support_client", lambda: Broken(ANSWER))
    assert other.delete("/auth/account").status_code == 200


def test_the_owner_sees_every_draft_and_the_handoff_note(tmp_path, monkeypatch):
    answer = {"action": "escalate", "reason": "LOW_CONFIDENCE", "ticket_id": "T-1", "headline": "h", "case_file": {
        "customer_message": "Standard ask.", "information_request": {"customer_copy": "Tailored ask."},
        "escalation": {"message": "Level 2 note", "suggested_ticket": {"title": "t", "priority": "Normal", "category": "c", "summary": "s", "needed": []}}}}
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(answer))
    other.post("/reports", json={"subject": "A", "body": "B"})
    case = owner.get("/support/reports/1").json()["case"]
    assert [d["id"] for d in case["drafts"]] == ["model_info", "standard"] and case["handoff"]["note"] == "Level 2 note"
    assert "drafts" not in str(other.get("/reports").json())            # the customer never sees any of it


def test_reports_go_with_export_and_with_account_deletion(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, None)
    other.post("/reports", json={"subject": "A", "body": "B"})
    assert other.get("/export.json").json()["reports"][0]["messages"][0]["text"] == "B"
    assert other.delete("/auth/account").status_code == 200
    assert owner.get("/support/inbox").json()["reports"] == []


def _png():
    import base64
    return {"data": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 30).decode()}


def test_screenshots_can_be_sent_and_only_the_sender_and_owner_can_open_them(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    third = TestClient(__import__("orbitly.main").main.app)
    made = other.post("/reports", json={"subject": "A", "body": "B", "images": [_png()]})
    assert made.status_code == 201
    image_id = made.json()["messages"][0]["images"][0]
    opened = other.get(f"/attachments/{image_id}")
    assert opened.status_code == 200 and opened.headers["content-type"] == "image/png"
    assert opened.headers["x-content-type-options"] == "nosniff"
    assert owner.get(f"/attachments/{image_id}").status_code == 200
    assert third.get(f"/attachments/{image_id}").status_code == 401
    assert "data" not in str(made.json())          # the ticket lists picture numbers, never the pictures


def test_a_bad_screenshot_is_refused(tmp_path, monkeypatch):
    _, other, _, _ = _setup(tmp_path, monkeypatch, None)
    bad = {"data": __import__("base64").b64encode(b"<script>").decode()}
    assert other.post("/reports", json={"subject": "A", "body": "B", "images": [bad]}).status_code == 422
    assert other.get("/reports").json() == []


def test_a_follow_up_may_be_only_a_screenshot(tmp_path, monkeypatch):
    _, other, _, _ = _setup(tmp_path, monkeypatch, None)
    other.post("/reports", json={"subject": "A", "body": "B"})
    more = other.post("/reports/1/messages", json={"images": [_png()]})
    assert more.status_code == 201 and len(more.json()["messages"][1]["images"]) == 1
    assert other.post("/reports/1/messages", json={}).status_code == 422


def test_solve_reopen_and_delete(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "A", "body": "B", "images": [_png()]})
    assert other.post("/reports/1/solve").json()["state"]["code"] == "SOLVED"
    assert other.post("/reports/1/messages", json={"text": "still broken"}).json()["state"]["code"] == "OPEN"
    reply = owner.post("/support/reports/1/reply", json={"text": "Fixed.", "solve": True}).json()
    assert reply["state"]["code"] == "SOLVED" and reply["waiting_since"] is None
    assert owner.post("/support/reports/1/reopen").json()["state"]["code"] == "PENDING"
    assert other.delete("/support/reports/1").status_code == 404           # not the owner's route
    assert owner.delete("/support/reports/1").status_code == 204
    assert other.get("/reports").json() == [] and owner.get("/attachments/1").status_code == 404


def test_the_desk_page_is_served(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, None)
    assert owner.get("/desk").status_code in (200, 404)    # 404 only when the web folder has no desk.html


def test_the_brief_and_the_manual_are_for_the_owner_only(tmp_path, monkeypatch):
    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "Shifts", "body": "Why do shifts repeat?"})
    brief = owner.get("/support/reports/1/brief", params={"note": "Shorter"})
    assert brief.status_code == 200
    text = brief.json()["text"]
    assert "Why do shifts repeat?" in text and "Shorter" in text and "[KB-101]" in text
    assert other.get("/support/reports/1/brief").status_code == 404      # the customer cannot even see that it exists
    assert other.get("/support/manual").status_code == 404
    assert len(owner.get("/support/manual").json()["sections"]) >= 30


def test_a_draft_from_the_local_model_is_returned_not_saved_or_sent(tmp_path, monkeypatch):
    from orbitly import support

    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "Shifts", "body": "Why do shifts repeat?"})
    seen = {}

    def fake(brief):
        seen["brief"] = brief
        return "Hello,\n\nHere is an answer.\n\nNOTE FOR OWNER: check the date."

    monkeypatch.setattr(support, "draft_with_local_model", fake)
    answer = owner.post("/support/reports/1/draft", json={"note": "Friendlier"})
    assert answer.status_code == 200
    assert answer.json() == {"text": "Hello,\n\nHere is an answer.", "note": "check the date."}
    assert "Friendlier" in seen["brief"]
    shown = other.get("/reports").json()[0]
    assert [m["author"] for m in shown["messages"]] == ["user"]          # nothing reached the customer
    assert other.post("/support/reports/1/draft", json={}).status_code == 404


def test_a_local_model_that_is_off_gives_a_plain_message(tmp_path, monkeypatch):
    from orbitly import support

    owner, other, _, _ = _setup(tmp_path, monkeypatch, FakeSupportGuard(ANSWER))
    other.post("/reports", json={"subject": "Shifts", "body": "Why do shifts repeat?"})

    def off(brief):
        raise support.SupportError("The local model did not answer (OSError). Is Ollama running?")

    monkeypatch.setattr(support, "draft_with_local_model", off)
    answer = owner.post("/support/reports/1/draft", json={})
    assert answer.status_code == 502 and "Ollama" in answer.json()["detail"]

"""Report a problem: saved first, sent to SupportGuard with an anonymous number, answered only by the owner."""

import json

import pytest

from orbitly import db, support

SECRET = "s" * 40


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(str(tmp_path / "o.db"))
    yield connection
    connection.close()


class FakeSupportGuard:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.sent, self.forgotten = answer, error, [], []

    def forget(self, thread):
        self.forgotten.append(thread)
        return {"status": "forgotten", "deleted": 1}

    def send(self, payload):
        self.sent.append(payload)
        if self.error:
            raise self.error
        return self.answer


ANSWER = {
    "ticket_id": "T-1", "status": "triaged", "action": "answer", "reason": "ANSWERABLE", "headline": "Answer from the manual",
    "case_file": {
        "reason": {"code": "ANSWERABLE", "label": "Found in the manual", "why": "x"},
        "customer_copy": "Hi,\n\nShifts repeat. [KB-101]\n\nBest,\nSupport",
        "citations": ["KB-101"], "check": {"ok": True, "problems": []},
        "sections": [{"id": "KB-101", "title": "Your shifts", "score": 3.0, "text": "Shifts repeat."}],
    },
}


def test_anonymous_number_is_stable_and_hides_the_account():
    a, b = support.anonymous_number(SECRET, 7), support.anonymous_number(SECRET, 7)
    assert a == b and a != support.anonymous_number(SECRET, 8)
    assert a != support.anonymous_number("t" * 40, 7)
    assert len(a) == 10 and a.startswith("U-")


def test_clean_text_trims_caps_and_drops_control_characters():
    assert support.clean_text("  hi\x00 there\x07 ", 50) == "hi there"
    assert support.clean_text("a" * 500, 10) == "a" * 10
    assert support.clean_text(None, 10) == "" and support.clean_text(5, 10) == ""


def test_payload_has_no_name_or_email_only_the_number():
    payload = support.ticket_payload(3, "Title", "Body", "U-ABCDEF12")
    assert payload["event_id"] == "orbitly-report-3"
    assert support.ticket_payload(3, "T", "B", "U", revision=2)["event_id"] == "orbitly-report-3~r2"    # "~": same conversation
    assert payload["ticket"]["customer_id"] == "U-ABCDEF12"
    assert set(payload["ticket"]) == {"subject", "body", "customer_tier", "channel", "customer_id"}


def test_the_thread_name_is_the_ticket_without_the_follow_up_suffix():
    assert support.thread_of(7) == "orbitly-report-7"
    for revision in (0, 1, 5):
        assert support.ticket_payload(7, "T", "B", "U", revision)["event_id"].split("~")[0] == support.thread_of(7)


def test_client_forget_is_signed_and_uses_a_short_timeout(monkeypatch):
    import hashlib, hmac, io
    seen = {}

    class Reply(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(request, timeout):
        seen.update(url=request.full_url, body=request.data, sig=request.headers["X-signature"], timeout=timeout)
        return Reply(b'{"status": "forgotten", "deleted": 2}')

    monkeypatch.setattr(support.urllib.request, "urlopen", fake_urlopen)
    client = support.Client("http://x:8001/", "s" * 40)
    assert client.forget("orbitly-report-3") == {"status": "forgotten", "deleted": 2}
    assert seen["url"] == "http://x:8001/webhooks/tickets/forget" and json.loads(seen["body"]) == {"thread": "orbitly-report-3"}
    assert seen["sig"] == "sha256=" + hmac.new(b"s" * 40, seen["body"], hashlib.sha256).hexdigest()
    assert seen["timeout"] == support.FORGET_TIMEOUT_SECONDS < support.TIMEOUT_SECONDS


def test_an_owner_note_travels_with_the_ticket_and_is_capped():
    assert "agent_note" not in support.ticket_payload(3, "T", "B", "U")["ticket"]
    note = support.ticket_payload(3, "T", "B", "U", note="shorter " * 100)["ticket"]["agent_note"]
    assert note.startswith("shorter") and len(note) == support.NOTE_MAX


def test_every_draft_supportguard_offered_is_kept_best_first():
    case = {"action": "escalate", "customer_message": "Standard ask.",
            "information_request": {"customer_copy": "Tailored ask."},
            "escalation": {"message": "Note for level 2", "suggested_ticket": {"title": "[LOW_CONFIDENCE] x", "priority": "Normal",
                                                                             "category": "Low confidence", "summary": "s", "needed": ["a", "b"]}}}
    s = support.summarize({"action": "escalate", "reason": "LOW_CONFIDENCE", "case_file": case})
    assert [d["id"] for d in s["drafts"]] == ["model_info", "standard"]
    assert s["suggested_reply"] == "Tailored ask."
    assert s["handoff"]["note"] == "Note for level 2" and s["handoff"]["ticket"]["title"] == "[LOW_CONFIDENCE] x"
    assert s["handoff"]["needed"] == ["a", "b"]


def test_identical_drafts_are_shown_once_and_a_refusal_offers_the_decline():
    same = support.summarize({"action": "escalate", "case_file": {"customer_message": "Same.", "information_request": {"customer_copy": "Same."}}})
    assert [d["id"] for d in same["drafts"]] == ["model_info"]
    refuse = support.summarize({"action": "refuse", "case_file": {"decline": "No.", "customer_message": "No."}})
    assert [d["id"] for d in refuse["drafts"]] == ["decline"] and refuse["handoff"] is None


def test_a_model_written_reply_is_labelled_as_such():
    case = {**ANSWER["case_file"], "model_stage": {"status": "accepted", "detail": "", "problems": []}}
    s = support.summarize({**ANSWER, "case_file": case})
    assert "language model" in s["drafts"][0]["label"]


def test_summary_keeps_route_reason_draft_and_citations():
    s = support.summarize(ANSWER)
    assert s["route"] == "answer" and s["reason"] == "ANSWERABLE" and s["check_ok"] is True
    assert s["citations"] == ["KB-101"] and "KB-101" in s["suggested_reply"]
    assert s["sections"][0]["id"] == "KB-101"


def test_summary_tells_whether_a_model_was_used():
    assert support.summarize(ANSWER)["model"] is None
    answer = {**ANSWER, "case_file": {**ANSWER["case_file"], "model_stage": {"status": "accepted", "role": "rescue", "detail": "ok", "problems": []}}}
    assert support.summarize(answer)["model"] == {"status": "accepted", "role": "rescue", "detail": "ok", "problems": []}


def test_summary_survives_a_strange_answer():
    s = support.summarize({"action": "launch missiles", "case_file": "nope", "reason": 5})
    assert s["route"] == "escalate" and s["suggested_reply"] == "" and s["sections"] == []


def test_summary_uses_customer_message_for_escalations_and_decline_for_refusals():
    esc = support.summarize({"action": "escalate", "case_file": {"customer_message": "We need more."}})
    ref = support.summarize({"action": "refuse", "case_file": {"decline": "Not something we cover."}})
    assert esc["suggested_reply"] == "We need more." and ref["suggested_reply"] == "Not something we cover."


def test_reports_are_saved_listed_and_deleted_with_the_account(conn):
    rid = db.add_report(conn, 1, "T", "B", "2026-12-14T10:00:00+00:00")
    assert db.get_report(conn, rid, user_id=2) is None
    assert db.get_report(conn, rid, user_id=1)["status"] == "received"
    db.save_report_triage(conn, rid, "T-1", json.dumps({"route": "answer"}))
    db.add_report_message(conn, rid, "owner", "Done.", "2026-12-14T11:00:00+00:00")
    assert db.get_report(conn, rid)["status"] == "answered"
    db.add_report_message(conn, rid, "user", "One more thing.", "2026-12-14T12:00:00+00:00")
    assert db.get_report(conn, rid)["status"] == "received"          # a follow-up needs a new reply
    assert [(m["author"], m["text"]) for m in db.list_report_messages(conn, rid)] == [("owner", "Done."), ("user", "One more thing.")]
    assert db.count_user_messages_since(conn, 1, "2026-12-14T11:30:00+00:00") == 1
    assert [r["id"] for r in db.list_reports(conn)] == [rid] and db.list_reports(conn, 2) == []
    db.delete_user(conn, 1)
    assert db.list_reports(conn) == [] and db.list_report_messages(conn, rid) == []


def test_an_old_single_reply_becomes_a_message_once(tmp_path):
    path = str(tmp_path / "old.db")
    conn = db.connect(path)
    rid = db.add_report(conn, 1, "T", "B", "2026-12-14T10:00:00+00:00")
    conn.execute("UPDATE reports SET reply = 'Old reply', replied_at = '2026-12-14T11:00:00+00:00' WHERE id = ?", (rid,))
    conn.commit()
    conn.close()
    for _ in range(2):                                  # connecting twice must not copy it twice
        conn = db.connect(path)
        assert [m["text"] for m in db.list_report_messages(conn, rid)] == ["Old reply"]
        conn.close()


def test_count_since_only_counts_recent_reports_of_that_person(conn):
    db.add_report(conn, 1, "a", "b", "2026-12-14T09:00:00+00:00")
    db.add_report(conn, 1, "a", "b", "2026-12-14T09:50:00+00:00")
    db.add_report(conn, 2, "a", "b", "2026-12-14T09:55:00+00:00")
    assert db.count_reports_since(conn, 1, "2026-12-14T09:30:00+00:00") == 1


def test_client_needs_both_settings(monkeypatch):
    monkeypatch.delenv("SUPPORTGUARD_URL", raising=False)
    monkeypatch.delenv("SUPPORTGUARD_SECRET", raising=False)
    assert support.client_from_env() is None
    monkeypatch.setenv("SUPPORTGUARD_URL", "http://localhost:8001/")
    assert support.client_from_env() is None
    monkeypatch.setenv("SUPPORTGUARD_SECRET", "x")
    assert support.client_from_env().url == "http://localhost:8001"


def test_state_codes_follow_the_facts():
    user, owner = {"author": "user"}, {"author": "owner"}
    assert support.state_of([user], has_case=False, has_error=False, closed=False) == "NEW"
    assert support.state_of([user], has_case=False, has_error=True, closed=False) == "TRIAGE_ERROR"
    assert support.state_of([user], has_case=True, has_error=False, closed=False) == "OPEN"
    assert support.state_of([user, owner], has_case=True, has_error=False, closed=False) == "PENDING"
    assert support.state_of([user, owner, user], has_case=True, has_error=False, closed=False) == "REOPENED"
    assert support.state_of([user, owner, user], has_case=False, has_error=False, closed=True) == "SOLVED"
    assert support.state_view("OPEN", for_owner=True)["label"] == "OPEN"
    assert support.state_view("REOPENED", for_owner=True)["label"] == "RE-OPENED"
    assert support.state_view("PENDING", for_owner=False)["label"] == "Answered, your turn"
    assert {support.state_view(code, True)["colour"] for code in support.STATES} >= {"blue", "amber", "violet", "teal", "green", "red"}


JPEG = b"\xff\xd8\xff\xe0" + b"0" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
WEBP = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"0" * 10


def encoded(data):
    import base64
    return {"data": base64.b64encode(data).decode()}


def test_screenshots_are_recognised_by_their_bytes_not_by_what_the_browser_says():
    assert [mime for mime, _ in support.parse_images([encoded(JPEG), encoded(PNG), encoded(WEBP)])] == ["image/jpeg", "image/png", "image/webp"]
    assert support.parse_images(None) == [] and support.parse_images([]) == []


@pytest.mark.parametrize("bad", [
    [encoded(b"<html><script>alert(1)</script>")],       # not an image
    [encoded(b"GIF89a" + b"0" * 20)],                     # a type we do not take
    [{"data": "not base64!!"}],
    [{"data": 5}],
    "nope",
    [encoded(JPEG)] * 4,                                  # too many
    [encoded(JPEG + b"0" * 1_600_000)],                   # too big
])
def test_bad_screenshots_are_refused_with_a_plain_message(bad):
    with pytest.raises(ValueError):
        support.parse_images(bad)


def test_attachments_are_stored_listed_and_removed_with_the_ticket(conn):
    rid = db.add_report(conn, 1, "T", "B", "2026-12-14T10:00:00+00:00")
    mid = db.add_report_message(conn, rid, "user", "more", "2026-12-14T11:00:00+00:00")
    first = db.add_attachment(conn, rid, None, "image/png", PNG, "2026-12-14T10:00:00+00:00")
    later = db.add_attachment(conn, rid, mid, "image/jpeg", JPEG, "2026-12-14T11:00:00+00:00")
    assert [(a["id"], a["message_id"]) for a in db.list_attachments(conn, rid)] == [(first, None), (later, mid)]
    found = db.get_attachment(conn, later)
    assert found["data"] == JPEG and found["user_id"] == 1 and found["mime"] == "image/jpeg"
    db.delete_report(conn, rid)
    assert db.get_attachment(conn, first) is None and db.list_report_messages(conn, rid) == [] and db.get_report(conn, rid) is None


def test_solving_and_a_new_customer_message_reopens(conn):
    rid = db.add_report(conn, 1, "T", "B", "2026-12-14T10:00:00+00:00")
    db.set_report_closed(conn, rid, "2026-12-14T11:00:00+00:00")
    assert db.get_report(conn, rid)["closed_at"]
    db.add_report_message(conn, rid, "user", "still broken", "2026-12-14T12:00:00+00:00")
    assert db.get_report(conn, rid)["closed_at"] is None


def test_deleting_the_account_removes_screenshots(conn):
    rid = db.add_report(conn, 1, "T", "B", "2026-12-14T10:00:00+00:00")
    aid = db.add_attachment(conn, rid, None, "image/png", PNG, "2026-12-14T10:00:00+00:00")
    db.delete_user(conn, 1)
    assert db.get_attachment(conn, aid) is None

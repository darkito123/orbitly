"""The Orbitly web API (FastAPI).

Start it with:   uvicorn orbitly.main:app --reload
Then open:       http://127.0.0.1:8000/docs   (a page where you can try every endpoint)
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth, db, demo, oidc, outlook, support
from .config import DEFAULT_ROTATION
from .events import (
    event_from_payload,
    event_to_dict,
    expand_series,
    find_clashes,
    parse_day,
    series_from_event,
    series_from_payload,
)
from .export import to_csv
from .rotation import UTC, Rotation, build_timeline, next_shift
from .service import (
    describe_next,
    exception_from_payload,
    exception_to_dict,
    marker_to_dict,
    rotation_from_payload,
    rotation_to_dict,
    shift_to_dict,
)

app = FastAPI(
    title="Orbitly",
    description="Know your next shift. Step 1: rotation, day changes and 'what is next'.",
    version="0.1.0",
)

ROTATION = DEFAULT_ROTATION
MAX_RANGE_DAYS = 366


def _now() -> datetime:
    return datetime.now(ROTATION.tz)


def _rotation_for(conn, user: int) -> Rotation:
    """The rotation this person saved, or the default one when they never changed it."""
    saved = db.get_user_rotation(conn, user)
    if saved is None:
        return ROTATION
    try:
        return rotation_from_payload(saved, ROTATION)
    except ValueError:
        return ROTATION


# --- who is asking ---------------------------------------------------------------
# Every route that shows or changes data asks `current_user` first and gets a
# user number (or a 401, and the web app then shows the sign-in screen).

NO_STORE = {"Cache-Control": "no-store"}
_http = oidc.Http()  # the real internet; tests swap it for a fake


def _session_user(request: Request, cfg: auth.Settings):
    user = auth.read_session(cfg, request.cookies.get(auth.SESSION_COOKIE))
    if user is None:
        return None
    conn = db.connect()
    try:
        return user if db.user_exists(conn, user) else None
    finally:
        conn.close()


def _owner_id(conn, cfg: auth.Settings):
    """Who may open the support inbox: ORBITLY_OWNER_USER, or else the first account ever made. Nobody in demo mode."""
    if cfg.demo:
        return None
    return cfg.owner_user if cfg.owner_user is not None else db.first_user_id(conn)


def current_user(request: Request) -> int:
    user = _session_user(request, auth.settings())
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


def _cookie_options(cfg: auth.Settings) -> dict:
    return {"httponly": True, "samesite": "lax", "secure": cfg.secure_cookies}


def _set_session(response: Response, cfg: auth.Settings, user: int) -> None:
    response.set_cookie(auth.SESSION_COOKIE, auth.make_session(cfg, user), max_age=auth.SESSION_DAYS * 86400,
                        path="/", **_cookie_options(cfg))


def _sign_in_failed(code: str) -> RedirectResponse:
    return RedirectResponse(f"/?signin_error={code}", status_code=303, headers=NO_STORE)


@app.get("/auth/me")
def auth_me(request: Request) -> Response:
    """Am I signed in, and which sign-in buttons exist?"""
    cfg = auth.settings()
    user = _session_user(request, cfg)
    body = {
        "signed_in": user is not None,
        "providers": [{"id": p, "name": auth.PROVIDER_NAMES[p]} for p in cfg.configured()],
        "dev": auth.dev_login_allowed(cfg),
        "demo": cfg.demo,
    }
    if user is not None:
        conn = db.connect()
        try:
            body["profile"] = {"name": "Demo Owner", "picture": None} if cfg.demo else db.get_profile(conn, user)
            body["is_owner"] = cfg.demo or user == _owner_id(conn, cfg)
            body["account_number"] = user
        finally:
            conn.close()
    return Response(json.dumps(body), media_type="application/json", headers=NO_STORE)


@app.get("/auth/dev/login")
def dev_sign_in() -> RedirectResponse:
    """A test sign-in for this computer only. Off unless ORBITLY_DEV_LOGIN=1 and the address is localhost."""
    cfg = auth.settings()
    if not auth.dev_login_allowed(cfg):
        raise HTTPException(404, "Not found")
    conn = db.connect()
    try:
        user = db.find_user(conn, "dev", "dev") or db.create_user(conn, "dev", "dev")
    finally:
        conn.close()
    response = RedirectResponse("/", status_code=303, headers=NO_STORE)
    _set_session(response, cfg, user)
    return response


@app.get("/auth/demo/login")
def demo_sign_in(background: BackgroundTasks, to: str = Query("/")) -> RedirectResponse:
    """Demo mode only: a new throw-away account with invented data and three sample tickets. Anywhere else this does not exist."""
    cfg = auth.settings()
    if not cfg.demo:
        raise HTTPException(404, "Not found")
    now = _now()
    conn = db.connect()
    try:
        gone = demo.expire(conn)
        user = demo.start_visit(conn, now.date(), ROTATION.tz)
        sent = demo.add_sample_reports(conn, user, now.astimezone(UTC).isoformat()) if user else []
    finally:
        conn.close()
    if gone:
        background.add_task(_forget_in_support, gone)
    if not user:
        return _sign_in_failed("demo_full")
    for report_id in sent:
        background.add_task(_send_to_support, cfg, report_id)
    # Only these two places are allowed, so the link cannot send a visitor to another site.
    response = RedirectResponse("/desk" if to == "/desk" else "/", status_code=303, headers=NO_STORE)
    _set_session(response, cfg, user)
    return response


@app.get("/auth/{provider}/login")
def sign_in(provider: str) -> RedirectResponse:
    """Send the browser to Google or Microsoft."""
    cfg = auth.settings()
    if provider not in cfg.keys:
        raise HTTPException(404, "That sign-in is not set up.")
    client_id = cfg.keys[provider][0]
    try:
        address, remembered = oidc.start(provider, client_id, f"{cfg.base_url}/auth/{provider}/callback", _http,
                                         scope="openid profile" if provider == "google" else "openid")
    except oidc.SignInError as error:
        return _sign_in_failed(error.code)
    response = RedirectResponse(address, status_code=303, headers=NO_STORE)
    response.set_cookie(auth.OAUTH_COOKIE, auth.make_oauth_state(cfg, remembered), max_age=auth.OAUTH_MINUTES * 60,
                        path="/auth", **_cookie_options(cfg))
    return response


@app.get("/auth/{provider}/callback")
def sign_in_callback(
    provider: str,
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    """Google or Microsoft sends the browser back here."""
    cfg = auth.settings()
    if provider not in cfg.keys:
        raise HTTPException(404, "That sign-in is not set up.")

    def finished(response: RedirectResponse) -> RedirectResponse:
        response.delete_cookie(auth.OAUTH_COOKIE, path="/auth")  # a sign-in attempt can only be used once
        return response

    if error or not code:
        return finished(_sign_in_failed("cancelled"))
    remembered = auth.read_oauth_state(cfg, request.cookies.get(auth.OAUTH_COOKIE))
    client_id, client_secret = cfg.keys[provider]
    if remembered and remembered.get("link") == "outlook":
        return finished(_finish_outlook_connect(request, cfg, code, state, remembered, client_id, client_secret))
    profile: dict = {}
    try:
        subject = oidc.finish(
            provider, code=code, returned_state=state or "", remembered=remembered,
            client_id=client_id, client_secret=client_secret,
            redirect_uri=f"{cfg.base_url}/auth/{provider}/callback", http=_http, profile=profile,
        )
    except oidc.SignInError as failure:
        return finished(_sign_in_failed(failure.code))
    conn = db.connect()
    try:
        user = db.find_user(conn, provider, subject)
        if user is None:
            if db.real_user_count(conn) > 0 and not cfg.allow_signups:
                return finished(_sign_in_failed("closed"))
            user = db.create_user(conn, provider, subject)
        if profile:
            db.set_profile(conn, user, profile.get("name"), profile.get("picture"))
    finally:
        conn.close()
    response = RedirectResponse(f"/?signed_in={provider}", status_code=303, headers=NO_STORE)
    _set_session(response, cfg, user)
    return finished(response)


def _outlook_failed(code: str) -> RedirectResponse:
    return RedirectResponse(f"/?outlook_error={code}", status_code=303, headers=NO_STORE)


def _finish_outlook_connect(request, cfg, code, state, remembered, client_id, client_secret) -> RedirectResponse:
    """Microsoft is back after "Connect Outlook". The person must still be signed in to Orbitly."""
    user = _session_user(request, cfg)
    if user is None:
        return _outlook_failed("expired")
    tokens: dict = {}
    try:
        oidc.finish(
            "microsoft", code=code, returned_state=state or "", remembered=remembered,
            client_id=client_id, client_secret=client_secret,
            redirect_uri=f"{cfg.base_url}/auth/microsoft/callback", http=_http, tokens_out=tokens,
        )
        conn = db.connect()
        try:
            outlook.connect(conn, user, cfg.secret, tokens)
            outlook.sync(conn, user, secret=cfg.secret, client_id=client_id, client_secret=client_secret,
                         http=_http, now=_now(), tz=ROTATION.tz)
        finally:
            conn.close()
    except oidc.SignInError as failure:
        return _outlook_failed(failure.code)
    return RedirectResponse("/?outlook=connected", status_code=303, headers=NO_STORE)


@app.post("/auth/logout", status_code=204)
def sign_out() -> Response:
    response = Response(status_code=204, headers=NO_STORE)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@app.delete("/auth/account")
def delete_account(background: BackgroundTasks, user: int = Depends(current_user)) -> Response:
    """Delete my account and everything in it (SupportGuard is told to forget my reports too)."""
    conn = db.connect()
    try:
        report_ids = [row["id"] for row in db.list_reports(conn, user)]
        removed = db.delete_user(conn, user)
    finally:
        conn.close()
    background.add_task(_forget_in_support, report_ids)
    response = Response(json.dumps(removed), media_type="application/json", headers=NO_STORE)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


# --- Outlook calendar (times only) ------------------------------------------------


def _outlook_status(conn, cfg, user: int) -> dict:
    link = db.get_outlook_link(conn, user)
    return {
        "available": "microsoft" in cfg.keys,
        "connected": link is not None,
        "needs_reconnect": bool(link and link["state"] == "reconnect"),
        "last_sync": link["last_sync"] if link else None,
    }


@app.get("/outlook/status")
def outlook_status(user: int = Depends(current_user)) -> Response:
    cfg = auth.settings()
    conn = db.connect()
    try:
        body = _outlook_status(conn, cfg, user)
    finally:
        conn.close()
    return Response(json.dumps(body), media_type="application/json", headers=NO_STORE)


@app.get("/outlook/connect")
def outlook_connect(user: int = Depends(current_user)) -> RedirectResponse:
    """Send the signed-in person to Microsoft to allow read-only calendar access."""
    cfg = auth.settings()
    if "microsoft" not in cfg.keys:
        raise HTTPException(404, "Outlook is not set up.")
    try:
        address, remembered = oidc.start("microsoft", cfg.keys["microsoft"][0], f"{cfg.base_url}/auth/microsoft/callback",
                                         _http, scope=outlook.SCOPE, prompt="select_account")
    except oidc.SignInError as error:
        return _outlook_failed(error.code)
    remembered["link"] = "outlook"
    response = RedirectResponse(address, status_code=303, headers=NO_STORE)
    response.set_cookie(auth.OAUTH_COOKIE, auth.make_oauth_state(cfg, remembered), max_age=auth.OAUTH_MINUTES * 60,
                        path="/auth", **_cookie_options(cfg))
    return response


@app.post("/outlook/sync")
def outlook_sync(force: bool = False, user: int = Depends(current_user)) -> Response:
    """Refresh the Outlook meetings. Without force, nothing happens if it ran in the last five minutes."""
    cfg = auth.settings()
    conn = db.connect()
    try:
        link = db.get_outlook_link(conn, user)
        if link is None or "microsoft" not in cfg.keys:
            result = {"ok": False, "connected": False}
        elif not force and link["state"] == "ok" and not outlook.is_due(link, _now()):
            result = {"ok": True, "skipped": True}
        else:
            client_id, client_secret = cfg.keys["microsoft"]
            result = outlook.sync(conn, user, secret=cfg.secret, client_id=client_id, client_secret=client_secret,
                                  http=_http, now=_now(), tz=ROTATION.tz)
        result["status"] = _outlook_status(conn, cfg, user)
    finally:
        conn.close()
    return Response(json.dumps(result), media_type="application/json", headers=NO_STORE)


@app.delete("/outlook")
def outlook_disconnect(user: int = Depends(current_user)) -> dict:
    """Forget the connection and remove every Outlook meeting."""
    conn = db.connect()
    try:
        removed = db.delete_outlook_link(conn, user)
    finally:
        conn.close()
    return {"removed": removed}


# --- Report a problem -------------------------------------------------------------
# A person writes a report; Orbitly saves it, sends it to SupportGuard, and keeps SupportGuard's case file for the
# owner. The person sees "Received" until the owner reads the case file and sends a reply (see support.py).


def _support_client():
    """The connection to SupportGuard, or None when it is not set up. Tests replace this."""
    return support.client_from_env()


def owner_user(user: int = Depends(current_user)) -> int:
    cfg = auth.settings()
    if cfg.demo:
        return user  # in the demo every visitor plays the owner of their own tickets (see _owner_report)
    conn = db.connect()
    try:
        owner = _owner_id(conn, cfg)
    finally:
        conn.close()
    if owner != user:
        raise HTTPException(404, "Not found.")  # not 403: the inbox does not announce that it exists
    return user


def _thread(conn, report: dict) -> list:
    """The conversation: the first message, then every message after it, oldest first. Screenshots ride along."""
    images = db.list_attachments(conn, report["id"])
    first = {"author": "user", "text": report["body"], "created_at": report["created_at"],
             "images": [i["id"] for i in images if i["message_id"] is None]}
    rest = []
    for message in db.list_report_messages(conn, report["id"]):
        rest.append({"author": message["author"], "text": message["text"], "created_at": message["created_at"],
                     "images": [i["id"] for i in images if i["message_id"] == message["id"]]})
    return [first] + rest


def _state(report: dict, thread: list) -> str:
    return support.state_of(thread, bool(report["case_json"]), bool(report["send_error"]), bool(report["closed_at"]))


def _report_for_person(conn, report: dict) -> dict:
    thread = _thread(conn, report)
    return {
        "id": report["id"],
        "ticket": f"#{report['id']}",
        "subject": report["subject"],
        "created_at": report["created_at"],
        "state": support.state_view(_state(report, thread), for_owner=False),
        "updated_at": thread[-1]["created_at"],
        "messages": thread,
    }


def _case(report: dict) -> dict:
    try:
        return json.loads(report["case_json"]) if report["case_json"] else {}
    except ValueError:
        return {}


def _report_for_owner(conn, report: dict, cfg: auth.Settings, full: bool) -> dict:
    case = _case(report)
    thread = _thread(conn, report)
    last_customer = max((t["created_at"] for t in thread if t["author"] == "user"), default=report["created_at"])
    row = {
        "id": report["id"],
        "ticket": f"#{report['id']}",
        "number": support.anonymous_number(cfg.secret, report["user_id"]),
        "subject": report["subject"],
        "created_at": report["created_at"],
        "updated_at": thread[-1]["created_at"],
        "state": support.state_view(_state(report, thread), for_owner=True),
        # since when the customer has been waiting for us (None when we answered last, or it is solved)
        "waiting_since": last_customer if thread[-1]["author"] == "user" and not report["closed_at"] else None,
        "follow_ups": sum(1 for t in thread[1:] if t["author"] == "user"),
        "images": sum(len(t["images"]) for t in thread),
        "route": case.get("route"),
        "reason": case.get("reason"),
        "reason_label": case.get("reason_label"),
        "headline": case.get("headline"),
        "checked": bool(case),
        "checking": report["send_error"] == "",       # "" = sent, answer not back yet (NULL = nothing pending)
        "send_error": report["send_error"] or None,
    }
    if full:
        row.update({"case": case, "messages": thread})
    return row


def _images(payload: dict) -> list:
    if auth.settings().demo and payload.get("images"):
        raise HTTPException(422, "Screenshots are switched off in the demo.")
    try:
        return support.parse_images(payload.get("images"))
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


def _forget_in_support(report_ids: list) -> None:
    """Best effort, in the background: tell SupportGuard these conversations are gone. If SupportGuard is off the
    deletion here has already happened; its copy (an anonymous number and the text) stays until it is reset."""
    client = _support_client()
    if client is None:
        return
    for report_id in report_ids:
        try:
            client.forget(support.thread_of(report_id))
        except (support.SupportError, AttributeError):
            pass


def _send_to_support(cfg: auth.Settings, report_id: int, note: str = "") -> bool:
    """Send one report (with the person's follow-ups) to SupportGuard and keep its case file.
    note is the owner's wording request for a re-draft (it only steers the language model).

    Runs in the background, with its own database connection, because a language model can take minutes.
    Never raises: the report is already saved."""
    conn = db.connect()
    try:
        report = db.get_report(conn, report_id)
        if report is None:
            return False
        client = _support_client()
        if client is None:
            db.save_report_error(conn, report_id, "SupportGuard is not set up yet (SUPPORTGUARD_URL and SUPPORTGUARD_SECRET).")
            return False
        follow_ups = [t["text"] for t in db.list_report_messages(conn, report_id) if t["author"] == "user"]
        body = "\n\n".join([report["body"]] + follow_ups)[: support.TICKET_BODY_MAX]    # plain paragraphs: no extra words for the manual to not know
        payload = support.ticket_payload(report_id, report["subject"], body,
                                         support.anonymous_number(cfg.secret, report["user_id"]), len(follow_ups), note)
        try:
            answer = client.send(payload)
            if "action" not in answer:
                raise support.SupportError("SupportGuard did not return a case file")
        except support.SupportError as error:
            db.save_report_error(conn, report_id, str(error))
            return False
        ticket = answer.get("ticket_id")
        db.save_report_triage(conn, report_id, ticket if isinstance(ticket, str) else None,
                              json.dumps(support.summarize(answer)))
        return True
    finally:
        conn.close()


@app.get("/reports")
def my_reports(user: int = Depends(current_user)) -> Response:
    """Your tickets, newest first."""
    conn = db.connect()
    try:
        reports = [_report_for_person(conn, r) for r in db.list_reports(conn, user)]
    finally:
        conn.close()
    return Response(json.dumps(reports), media_type="application/json", headers=NO_STORE)


@app.post("/reports", status_code=201)
def send_report(background: BackgroundTasks, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Write to support. The report is saved first; sending it on to SupportGuard can fail without losing it."""
    subject = support.clean_text(payload.get("subject"), support.SUBJECT_MAX)
    body = support.clean_text(payload.get("body"), support.BODY_MAX)
    if not subject or not body:
        raise HTTPException(422, "Write a short title and a message.")
    images = _images(payload)
    cfg = auth.settings()
    now = _now().astimezone(UTC)
    conn = db.connect()
    try:
        recent = db.count_reports_since(conn, user, (now - timedelta(hours=1)).isoformat())
        if recent >= support.MAX_PER_HOUR:
            raise HTTPException(429, f"You sent {recent} reports in the last hour. Try again a little later.")
        report_id = db.add_report(conn, user, subject, body, now.isoformat())
        for mime, data in images:
            db.add_attachment(conn, report_id, None, mime, data, now.isoformat())
        background.add_task(_send_to_support, cfg, report_id)
        return _report_for_person(conn, db.get_report(conn, report_id))
    finally:
        conn.close()


@app.post("/reports/{report_id}/messages", status_code=201)
def add_to_report(report_id: int, background: BackgroundTasks, payload: dict = Body(...),
                  user: int = Depends(current_user)) -> dict:
    """Add more information to a report, whenever it is needed, also after it was answered."""
    text = support.clean_text(payload.get("text"), support.BODY_MAX)
    images = _images(payload)
    if not text and not images:
        raise HTTPException(422, "Write your message first, or attach a screenshot.")
    text = text or "(screenshot)"
    cfg = auth.settings()
    now = _now().astimezone(UTC)
    conn = db.connect()
    try:
        if db.get_report(conn, report_id, user_id=user) is None:
            raise HTTPException(404, "Report not found.")
        recent = db.count_user_messages_since(conn, user, (now - timedelta(hours=1)).isoformat())
        if recent >= support.MAX_FOLLOW_UPS_PER_HOUR:
            raise HTTPException(429, "You sent a lot of messages in the last hour. Try again a little later.")
        message_id = db.add_report_message(conn, report_id, "user", text, now.isoformat())
        for mime, data in images:
            db.add_attachment(conn, report_id, message_id, mime, data, now.isoformat())
        background.add_task(_send_to_support, cfg, report_id)
        return _report_for_person(conn, db.get_report(conn, report_id))
    finally:
        conn.close()


@app.post("/reports/{report_id}/solve")
def solve_my_report(report_id: int, user: int = Depends(current_user)) -> dict:
    """The customer says it is solved. Writing again reopens the ticket."""
    conn = db.connect()
    try:
        if db.get_report(conn, report_id, user_id=user) is None:
            raise HTTPException(404, "Report not found.")
        db.set_report_closed(conn, report_id, _now().astimezone(UTC).isoformat())
        return _report_for_person(conn, db.get_report(conn, report_id))
    finally:
        conn.close()


@app.get("/attachments/{attachment_id}")
def attachment(attachment_id: int, user: int = Depends(current_user)) -> Response:
    """A screenshot. Only the person who sent it, and the owner of the support desk, can open it."""
    cfg = auth.settings()
    conn = db.connect()
    try:
        found = db.get_attachment(conn, attachment_id)
        if found is None or user not in (found["user_id"], _owner_id(conn, cfg)):
            raise HTTPException(404, "Not found.")
    finally:
        conn.close()
    headers = {**NO_STORE, "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}
    return Response(found["data"], media_type=found["mime"], headers=headers)


@app.get("/support/inbox")
def support_inbox(user: int = Depends(owner_user)) -> Response:
    cfg = auth.settings()
    conn = db.connect()
    try:
        rows = db.list_reports_of(conn, db.demo_family(conn, user)) if cfg.demo else db.list_reports(conn)
        reports = [_report_for_owner(conn, r, cfg, full=False) for r in rows]
    finally:
        conn.close()
    body = {"engine_configured": _support_client() is not None, "reports": reports}
    return Response(json.dumps(body), media_type="application/json", headers=NO_STORE)


def _owner_report(conn, report_id: int, user: int) -> dict:
    cfg = auth.settings()
    report = db.get_report_of(conn, report_id, db.demo_family(conn, user)) if cfg.demo else db.get_report(conn, report_id)
    if report is None:
        raise HTTPException(404, "Report not found.")
    return report


@app.get("/support/reports/{report_id}")
def support_report(report_id: int, user: int = Depends(owner_user)) -> Response:
    cfg = auth.settings()
    conn = db.connect()
    try:
        row = _report_for_owner(conn, _owner_report(conn, report_id, user), cfg, full=True)
    finally:
        conn.close()
    return Response(json.dumps(row), media_type="application/json", headers=NO_STORE)


@app.post("/support/reports/{report_id}/retry")
def support_retry(report_id: int, background: BackgroundTasks, payload: dict = Body(default=None),
                  user: int = Depends(owner_user)) -> dict:
    """Send a report to SupportGuard again: it was saved but SupportGuard was off or refused it, or SupportGuard
    (or its manual, or its synonyms) changed and the owner wants a fresh look. An optional "note" asks the language
    model for a different wording ("shorter", "ask which account type"); it never changes the route."""
    note = support.clean_text((payload or {}).get("note"), support.NOTE_MAX) if isinstance(payload, dict) else ""
    cfg = auth.settings()
    conn = db.connect()
    try:
        _owner_report(conn, report_id, user)
        db.save_report_error(conn, report_id, "")      # shows "Checking" until the answer is back
        background.add_task(_send_to_support, cfg, report_id, " ".join(note.split()))
        return _report_for_owner(conn, db.get_report(conn, report_id), cfg, full=True)
    finally:
        conn.close()


def _brief_for(report_id: int, note: str, user: int) -> str:
    cfg = auth.settings()
    conn = db.connect()
    try:
        report = _owner_report(conn, report_id, user)
        thread = _thread(conn, report)
        case = _case(report)
        number = support.anonymous_number(cfg.secret, report["user_id"])
        subject = report["subject"]
    finally:
        conn.close()
    thread = [{"author": m["author"], "text": m["text"], "created_at": m["created_at"]} for m in thread]
    return support.build_brief(number=number, subject=subject, thread=thread, case=case, note=note)


@app.get("/support/reports/{report_id}/brief")
def support_brief(report_id: int, note: str = "", user: int = Depends(owner_user)) -> Response:
    """The text to paste into any assistant to draft the reply (the whole conversation, the manual, the first check)."""
    text = _brief_for(report_id, " ".join(support.clean_text(note, support.NOTE_MAX).split()), user)
    return Response(json.dumps({"text": text}), media_type="application/json", headers=NO_STORE)


@app.post("/support/reports/{report_id}/draft")
def support_draft(report_id: int, payload: dict = Body(default=None), user: int = Depends(owner_user)) -> Response:
    """Draft a reply with the local model from the same brief. Nothing is saved or sent: the text goes into the owner's box."""
    note = support.clean_text((payload or {}).get("note"), support.NOTE_MAX) if isinstance(payload, dict) else ""
    brief = _brief_for(report_id, " ".join(note.split()), user)
    if auth.settings().demo and not (os.environ.get("ORBITLY_DRAFT_MODEL") or os.environ.get("SUPPORTGUARD_MODEL")):
        raise HTTPException(502, "Drafting with a language model is switched off in this demo. Use \"Copy brief for any AI\", or write the reply yourself.")
    try:
        answer = support.draft_with_local_model(brief)
    except support.SupportError as error:
        raise HTTPException(502, str(error))
    reply, owner_note = support.split_note(answer)
    return Response(json.dumps({"text": reply, "note": owner_note}), media_type="application/json", headers=NO_STORE)


@app.get("/support/manual")
def support_manual(user: int = Depends(owner_user)) -> Response:
    """The manual's sections, for the desk's check of a reply."""
    return Response(json.dumps({"sections": support.load_manual()}), media_type="application/json", headers=NO_STORE)


@app.post("/support/reports/{report_id}/reply")
def support_reply(report_id: int, payload: dict = Body(...), user: int = Depends(owner_user)) -> dict:
    """Send a reply the person will see. This is the only way an answer reaches them. It can be used again and again.
    With "solve": true the ticket is marked solved at the same time."""
    text = support.clean_text(payload.get("text"), support.REPLY_MAX)
    if not text:
        raise HTTPException(422, "Write the reply first.")
    cfg = auth.settings()
    now = _now().astimezone(UTC).isoformat()
    conn = db.connect()
    try:
        _owner_report(conn, report_id, user)
        db.add_report_message(conn, report_id, "owner", text, now)
        db.set_report_closed(conn, report_id, now if payload.get("solve") is True else None)
        return _report_for_owner(conn, db.get_report(conn, report_id), cfg, full=True)
    finally:
        conn.close()


@app.post("/support/reports/{report_id}/solve")
def support_solve(report_id: int, user: int = Depends(owner_user)) -> dict:
    cfg = auth.settings()
    conn = db.connect()
    try:
        _owner_report(conn, report_id, user)
        db.set_report_closed(conn, report_id, _now().astimezone(UTC).isoformat())
        return _report_for_owner(conn, db.get_report(conn, report_id), cfg, full=True)
    finally:
        conn.close()


@app.post("/support/reports/{report_id}/reopen")
def support_reopen(report_id: int, user: int = Depends(owner_user)) -> dict:
    cfg = auth.settings()
    conn = db.connect()
    try:
        _owner_report(conn, report_id, user)
        db.set_report_closed(conn, report_id, None)
        return _report_for_owner(conn, db.get_report(conn, report_id), cfg, full=True)
    finally:
        conn.close()


@app.delete("/support/reports/{report_id}", status_code=204)
def support_delete(report_id: int, background: BackgroundTasks, user: int = Depends(owner_user)) -> Response:
    """Delete a ticket for good: its messages and screenshots go too, and SupportGuard forgets the conversation."""
    conn = db.connect()
    try:
        _owner_report(conn, report_id, user)
        db.delete_report(conn, report_id)
    finally:
        conn.close()
    background.add_task(_forget_in_support, [report_id])
    return Response(status_code=204, headers=NO_STORE)


@app.get("/desk")
def desk_page() -> Response:
    """The support desk page. The page itself holds nothing: everything it shows comes from owner-only routes."""
    page = WEB_DIR / "desk.html"
    if not page.is_file():
        raise HTTPException(404, "Not found.")
    return FileResponse(page, headers=NO_STORE)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/rotation")
def get_rotation(user: int = Depends(current_user)) -> dict:
    """The rotation that is in use for you: the one you saved, or the default."""
    conn = db.connect()
    try:
        return {**rotation_to_dict(_rotation_for(conn, user)), "is_default": db.get_user_rotation(conn, user) is None}
    finally:
        conn.close()


@app.put("/rotation")
def set_rotation(
    payload: dict = Body(
        ...,
        examples=[{
            "anchor_monday": "2026-12-07",
            "week_pattern": ["night", "normal", "normal", "normal", "normal", "normal", "normal"],
            "workdays": [0, 1, 2, 3, 4],
            "templates": {"normal": {"start": "08:00", "end": "16:30"}, "night": {"start": "22:30", "end": "07:00"}},
        }],
    ),
    user: int = Depends(current_user),
) -> dict:
    """Save your own rotation. Your day changes, meetings and life items are not touched."""
    try:
        rotation = rotation_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        db.set_user_rotation(conn, user, rotation_to_dict(rotation))
    finally:
        conn.close()
    return {**rotation_to_dict(rotation), "is_default": False}


@app.delete("/rotation")
def reset_rotation(user: int = Depends(current_user)) -> dict:
    """Go back to the default rotation."""
    conn = db.connect()
    try:
        db.reset_user_rotation(conn, user)
    finally:
        conn.close()
    return {**rotation_to_dict(ROTATION), "is_default": True}


@app.get("/next")
def get_next(
    now: Optional[datetime] = Query(
        None, description="Pretend it is this moment (with time zone, e.g. 2026-12-09T00:19:00+01:00). Handy for testing."
    ),
    user: int = Depends(current_user),
) -> dict:
    """What is my next shift? (Or the one I am in right now.)"""
    moment = now or _now()
    if moment.tzinfo is None:
        raise HTTPException(422, "now needs a time zone, for example 2026-12-09T00:19:00+01:00")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user)
        rotation = _rotation_for(conn, user)
    finally:
        conn.close()
    shift, in_progress = next_shift(rotation, exceptions, moment)
    return describe_next(shift, in_progress, moment.astimezone(ROTATION.tz))


@app.get("/shifts")
def get_shifts(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default 13 days after start"),
    user: int = Depends(current_user),
) -> dict:
    """All shifts that START between two days, with your day changes applied."""
    first = start or _now().date()
    last = end or first + timedelta(days=13)
    if last < first:
        raise HTTPException(422, "end must not be before start")
    if (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"ask for at most {MAX_RANGE_DAYS} days at a time")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user, start=first, end=last)
        rotation = _rotation_for(conn, user)
    finally:
        conn.close()
    timeline = build_timeline(rotation, exceptions, first, last)
    return {
        "start": first.isoformat(),
        "end": last.isoformat(),
        "shifts": [shift_to_dict(s) for s in timeline.shifts],
        "markers": [marker_to_dict(m) for m in timeline.markers],
    }


@app.get("/exceptions")
def get_exceptions(start: Optional[date] = None, end: Optional[date] = None, user: int = Depends(current_user)) -> list:
    """Every day change you made (leave, extra shifts, swaps ...)."""
    conn = db.connect()
    try:
        return [exception_to_dict(e) for e in db.list_exceptions(conn, user, start=start, end=end)]
    finally:
        conn.close()


@app.post("/exceptions", status_code=201)
def create_exception(
    payload: dict = Body(
        ...,
        examples=[
            {"day": "2026-12-14", "kind": "leave", "reason": "vacation"},
            {"day": "2026-12-19", "kind": "extra", "preset": "normal"},
            {"day": "2026-12-25", "kind": "label", "label": "Public holiday"},
            {"day": "2026-12-16", "kind": "swap", "preset": "night"},
            {"day": "2026-12-17", "kind": "cancel"},
            {"day": "2026-12-18", "kind": "extra", "start": "14:00", "end": "18:00"},
        ],
    ),
    user: int = Depends(current_user),
) -> dict:
    """Add a change to one day. kind: leave, label, cancel, extra or swap."""
    conn = db.connect()
    try:
        try:
            exc = exception_from_payload(payload, _rotation_for(conn, user))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        saved = db.add_exception(conn, exc, user)
    finally:
        conn.close()
    return exception_to_dict(saved)


@app.put("/exceptions/{exception_id}")
def edit_exception(exception_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change a day change you made earlier."""
    conn = db.connect()
    try:
        try:
            exc = exception_from_payload(payload, _rotation_for(conn, user))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if not db.update_exception(conn, exception_id, exc, user):
            raise HTTPException(404, "no such change")
    finally:
        conn.close()
    return exception_to_dict(exc)


@app.delete("/exceptions/{exception_id}", status_code=204)
def undo_exception(exception_id: int, user: int = Depends(current_user)) -> Response:
    """Undo a day change."""
    conn = db.connect()
    try:
        removed = db.delete_exception(conn, exception_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such change")
    return Response(status_code=204)


# --- meetings and life items ---------------------------------------------------


def _refuse_synced(conn, event_id: int, user: int) -> None:
    if db.event_source(conn, event_id, user) == "outlook":
        raise HTTPException(409, "This meeting comes from Outlook. Change it there, or disconnect Outlook.")


def _timeline_with_neighbours(conn, user: int, first: date, last: date):
    """Shifts for a range plus the day before, so a night shift that began yesterday still counts."""
    before = first - timedelta(days=1)
    exceptions = db.list_exceptions(conn, user, start=before, end=last)
    return build_timeline(_rotation_for(conn, user), exceptions, before, last)


def _load_events(conn, user: int, first: date, last: date) -> list:
    """One-off items plus the occurrences of repeating series, in time order."""
    events = db.list_events(conn, user, start=first, end=last)
    series_list = db.list_series(conn, user, until=last)
    skips = db.list_skips(conn, [s.id for s in series_list])
    for series in series_list:
        events.extend(expand_series(series, skips[series.id], first, last, ROTATION.tz))
    events.sort(key=lambda e: (e.start.astimezone(UTC), e.key))
    return events


def _events_with_clashes(conn, user: int, first: date, last: date) -> list:
    events = _load_events(conn, user, first, last)
    shifts = _timeline_with_neighbours(conn, user, first, last).shifts
    clashes = find_clashes(events, shifts)
    return [event_to_dict(e, clashes[e.key]) for e in events]


@app.get("/events")
def get_events(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default same as start"),
    user: int = Depends(current_user),
) -> list:
    """Meetings and life items for a range of days (repeats included), each with what it clashes with."""
    first = start or _now().date()
    last = end or first
    if last < first:
        raise HTTPException(422, "end must not be before start")
    if (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"ask for at most {MAX_RANGE_DAYS} days at a time")
    conn = db.connect()
    try:
        return _events_with_clashes(conn, user, first, last)
    finally:
        conn.close()


@app.post("/events", status_code=201)
def create_event(
    payload: dict = Body(
        ...,
        examples=[
            {"kind": "meeting", "day": "2026-12-15", "title": "Shop floor", "start": "15:00", "end": "15:15",
             "needs_office": True, "repeat": {"every_weeks": 1, "until": "2027-03-31"}},
            {"kind": "meeting", "day": "2026-12-17", "start": "15:00", "end": "15:15", "optional": True,
             "repeat": {"every_weeks": 1, "count": 10}},
            {"kind": "life", "day": "2026-12-14", "title": "Package delivery", "start": "13:00", "end": "17:00"},
        ],
    ),
    user: int = Depends(current_user),
) -> dict:
    """Add a meeting or a life item. Add "repeat" (every_weeks plus either until or count) for a repeating one."""
    try:
        event = event_from_payload(payload, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if event.repeat is not None:
            series = db.add_series(conn, series_from_event(event), user)
            key = f"s{series.id}:{event.day.isoformat()}"
        else:
            saved = db.add_event(conn, event, user)
            key = saved.key
        day_items = _events_with_clashes(conn, user, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == key)


@app.put("/events/{event_id}")
def edit_event(event_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change a one-off meeting or life item."""
    try:
        event = event_from_payload({**payload, "repeat": None}, ROTATION)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        _refuse_synced(conn, event_id, user)
        if not db.update_event(conn, event_id, event, user):
            raise HTTPException(404, "no such item")
        day_items = _events_with_clashes(conn, user, event.day, event.day)
    finally:
        conn.close()
    return next(item for item in day_items if item["key"] == f"e{event_id}")


@app.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: int, user: int = Depends(current_user)) -> Response:
    """Remove a one-off meeting or life item."""
    conn = db.connect()
    try:
        _refuse_synced(conn, event_id, user)
        removed = db.delete_event(conn, event_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such item")
    return Response(status_code=204)


# --- repeating series ----------------------------------------------------------


@app.put("/series/{series_id}")
def edit_series(series_id: int, payload: dict = Body(...), user: int = Depends(current_user)) -> dict:
    """Change every occurrence of a repeating meeting (title, times, office, optional, how long it repeats)."""
    conn = db.connect()
    try:
        current = db.get_series(conn, series_id, user)
        if current is None:
            raise HTTPException(404, "no such repeating meeting")
        try:
            series = series_from_payload(payload, current.start_day)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        db.update_series(conn, series_id, series, user)
    finally:
        conn.close()
    return {"series_id": series_id, "updated": True}


@app.delete("/series/{series_id}", status_code=204)
def delete_series(series_id: int, user: int = Depends(current_user)) -> Response:
    """Remove a repeating meeting, every occurrence."""
    conn = db.connect()
    try:
        removed = db.delete_series(conn, series_id, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "no such repeating meeting")
    return Response(status_code=204)


@app.post("/series/{series_id}/skips", status_code=201)
def skip_occurrence(series_id: int, payload: dict = Body(..., examples=[{"day": "2026-12-22"}]), user: int = Depends(current_user)) -> dict:
    """Remove just one occurrence of a repeating meeting."""
    try:
        day = parse_day(payload.get("day"))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    conn = db.connect()
    try:
        if not db.add_skip(conn, series_id, day, user):
            raise HTTPException(404, "no such repeating meeting")
    finally:
        conn.close()
    return {"series_id": series_id, "day": day.isoformat()}


@app.delete("/series/{series_id}/skips/{day}", status_code=204)
def restore_occurrence(series_id: int, day: date, user: int = Depends(current_user)) -> Response:
    """Bring back one occurrence that was removed (this is the Undo of a single removal)."""
    conn = db.connect()
    try:
        removed = db.remove_skip(conn, series_id, day, user)
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, "that occurrence was not removed")
    return Response(status_code=204)


# --- your data: export and delete ----------------------------------------------


@app.get("/export.json")
def export_json(user: int = Depends(current_user)) -> Response:
    """Everything you entered, as one JSON file."""
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user)
        rotation_export = {**rotation_to_dict(_rotation_for(conn, user)), "is_default": db.get_user_rotation(conn, user) is None}
        events = db.list_events(conn, user)
        series_list = db.list_series(conn, user)
        skips = db.list_skips(conn, [s.id for s in series_list])
        reports = [{"id": r["id"], "subject": r["subject"], "messages": _thread(conn, r), "closed": r["closed_at"]} for r in db.list_reports(conn, user)]
    finally:
        conn.close()
    body = {
        "exported_at": _now().isoformat(),
        "rotation": rotation_export,
        "day_changes": [exception_to_dict(e) for e in exceptions],
        "events": [event_to_dict(e) for e in events],
        "reports": [
            {"ticket": f"#{r['id']}", "title": r["subject"], "solved": r["closed"], "messages": r["messages"]}
            for r in reports
        ],
        "repeating": [
            {
                "series_id": s.id,
                "kind": s.kind,
                "title": s.title,
                "first_day": s.start_day.isoformat(),
                "start": s.start.strftime("%H:%M"),
                "end": s.end.strftime("%H:%M"),
                "every_weeks": s.every_weeks,
                "until": s.until.isoformat() if s.until else None,
                "count": s.count,
                "needs_office": s.needs_office,
                "optional": s.optional,
                "removed_days": sorted(d.isoformat() for d in skips[s.id]),
            }
            for s in series_list
        ],
    }
    return Response(
        json.dumps(body, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="orbitly-export.json"'},
    )


@app.get("/export.csv")
def export_csv(
    start: Optional[date] = Query(None, description="First day, default today"),
    end: Optional[date] = Query(None, description="Last day, default one year after start"),
    user: int = Depends(current_user),
) -> Response:
    """Shifts, day changes, meetings (repeats included) and life items for a range, as a CSV file."""
    first = start or _now().date()
    last = end or first + timedelta(days=364)
    if last < first or (last - first).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"choose a range of at most {MAX_RANGE_DAYS} days")
    conn = db.connect()
    try:
        exceptions = db.list_exceptions(conn, user, start=first, end=last)
        events = _load_events(conn, user, first, last)
        rotation = _rotation_for(conn, user)
    finally:
        conn.close()
    timeline = build_timeline(rotation, exceptions, first, last)
    return Response(
        to_csv(timeline.shifts, timeline.markers, events),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="orbitly-calendar.csv"'},
    )


@app.delete("/data")
def delete_my_data(user: int = Depends(current_user)) -> dict:
    """Delete everything you entered (day changes, meetings, repeats, life items). Your rotation stays."""
    conn = db.connect()
    try:
        return db.delete_all_user_data(conn, user)
    finally:
        conn.close()


# The web app (the screens). Mounted last so the API routes above win.
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

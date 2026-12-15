"""The link between Orbitly and SupportGuard (the support engine, in its own repo).

How a report travels:

1. A person writes a report in Orbitly. Orbitly saves it first, so nothing is lost if anything below fails.
2. Orbitly sends it to SupportGuard as a signed ticket. The only thing that identifies the person is an
   anonymous number made from their account number and Orbitly's secret. No name, no email.
3. SupportGuard answers with a case file: a route (answer, escalate or refuse), a reason, and a draft
   with citations to the manual. Orbitly keeps a short summary of it for the owner.
4. The person sees only "Received" until the owner reads the case file and sends a reply.
   Nothing the engine drafts reaches a person without a human choosing to send it.

SupportGuard is reached with SUPPORTGUARD_URL and SUPPORTGUARD_SECRET (the same secret as its
WEBHOOK_SECRET). If either is missing, or SupportGuard is off, the report is still saved and the owner
can send it again later.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from typing import Optional

SUBJECT_MAX = 100
BODY_MAX = 2000
REPLY_MAX = 2000
MAX_PER_HOUR = 5
MAX_FOLLOW_UPS_PER_HOUR = 10
TICKET_BODY_MAX = 9000
NOTE_MAX = 300            # the owner's wording request for a re-draft
FORGET_TIMEOUT_SECONDS = 15
TIMEOUT_SECONDS = 900     # SupportGuard may wait for a local language model; this runs in the background
MAX_ANSWER_BYTES = 200_000


class SupportError(Exception):
    """SupportGuard could not be reached or did not accept the ticket."""


def anonymous_number(secret: str, user_id: int) -> str:
    """The same person always gets the same number, and the number cannot be turned back into the account."""
    digest = hmac.new(secret.encode("utf-8"), f"orbitly-report:{user_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return "U-" + digest[:8].upper()


def clean_text(value, limit: int) -> str:
    """Trim, collapse stray control characters, and cap the length."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch in "\n\t" or ch >= " ").strip()
    return cleaned[:limit]


def thread_of(report_id: int) -> str:
    """SupportGuard's name for one conversation: the ticket's first message and every follow-up share it."""
    return f"orbitly-report-{report_id}"


def ticket_payload(report_id: int, subject: str, body: str, customer: str, revision: int = 0, note: str = "") -> dict:
    """revision counts the person's follow-ups: each one is a new event, so SupportGuard looks at the whole story again.
    "~" marks the conversation: SupportGuard does not count a person's own follow-ups as repeat contacts.
    note is the owner's wording request for a re-draft; it is not part of the ticket and only steers the model."""
    ticket = {
        "subject": subject,
        "body": body,
        "customer_tier": "starter",              # Orbitly has no plans; SupportGuard needs a value
        "channel": "chat",
        "customer_id": customer,
    }
    if note:
        ticket["agent_note"] = note[:NOTE_MAX]
    return {
        "event_id": thread_of(report_id) + (f"~r{revision}" if revision else ""),   # the same event twice is safe
        "ticket": ticket,
    }


class Client:
    """Talks to SupportGuard over HTTP. Tests replace it with a fake that has the same send()."""

    def __init__(self, url: str, secret: str, timeout: float = TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.secret = secret
        self.timeout = timeout

    def send(self, payload: dict) -> dict:
        return self._post("/webhooks/tickets/triage", payload, self.timeout)

    def forget(self, thread: str) -> dict:
        """Tell SupportGuard a conversation was deleted here, so it stops counting as a repeat contact."""
        return self._post("/webhooks/tickets/forget", {"thread": thread}, FORGET_TIMEOUT_SECONDS)

    def _post(self, path: str, payload: dict, timeout: float) -> dict:
        raw = json.dumps(payload).encode("utf-8")
        signature = "sha256=" + hmac.new(self.secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        request = urllib.request.Request(
            self.url + path,
            data=raw,
            headers={"Content-Type": "application/json", "X-Signature": signature},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (own service)
                answer = response.read(MAX_ANSWER_BYTES)
        except urllib.error.HTTPError as error:
            raise SupportError(f"SupportGuard answered {error.code}") from error
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise SupportError("SupportGuard is not reachable") from error
        try:
            data = json.loads(answer)
        except ValueError as error:
            raise SupportError("SupportGuard sent something that is not JSON") from error
        if not isinstance(data, dict):
            raise SupportError("SupportGuard sent an unexpected answer")
        return data


def client_from_env() -> Optional[Client]:
    url = os.environ.get("SUPPORTGUARD_URL", "").strip()
    secret = os.environ.get("SUPPORTGUARD_SECRET", "").strip()
    return Client(url, secret) if url and secret else None


def _text(value, limit: int = 2000) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _drafts(case: dict, stage: Optional[dict]) -> list:
    """Every customer reply SupportGuard offered, best first. The owner picks one (or writes their own)."""
    out = []

    def add(kind: str, label: str, text) -> None:
        text = _text(text, REPLY_MAX).strip()
        if text and all(d["text"] != text for d in out):
            out.append({"id": kind, "label": label, "text": text})

    written_by_model = bool(stage and stage.get("status") == "accepted")
    add("reply", "Reply from the manual" + (", written by the language model" if written_by_model else ""),
        case.get("customer_copy"))
    info = case.get("information_request") if isinstance(case.get("information_request"), dict) else {}
    add("model_info", "Request for details, written by the language model", info.get("customer_copy"))
    if case.get("action") == "refuse" or case.get("decline"):
        add("decline", "Polite decline", case.get("decline") or case.get("customer_message"))
    else:
        add("standard", "Standard request for details", case.get("customer_message"))
    return out


def _handoff(case: dict) -> Optional[dict]:
    """The note for the next level and the suggested ticket (SupportGuard builds them when a person must act)."""
    escalation = case.get("escalation") if isinstance(case.get("escalation"), dict) else None
    if not escalation:
        return None
    ticket = escalation.get("suggested_ticket") if isinstance(escalation.get("suggested_ticket"), dict) else {}
    return {
        "note": _text(escalation.get("message"), 4000),
        "ticket": {key: _text(ticket.get(key), 400) for key in ("title", "priority", "category", "summary")},
        "needed": [_text(item, 300) for item in (ticket.get("needed") or []) if isinstance(item, str)][:6],
    }


def summarize(answer: dict) -> dict:
    """The part of SupportGuard's case file the owner needs, in a fixed small shape."""
    case = answer.get("case_file") if isinstance(answer.get("case_file"), dict) else {}
    reason = answer.get("reason")
    if isinstance(reason, dict):
        reason = reason.get("code")
    reason_info = case.get("reason") if isinstance(case.get("reason"), dict) else {}
    check = case.get("check") if isinstance(case.get("check"), dict) else {}
    sections = []
    for item in case.get("sections") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            sections.append({"id": item["id"][:20], "title": _text(item.get("title"), 120), "text": _text(item.get("text"), 1200)})
    stage = case.get("model_stage") if isinstance(case.get("model_stage"), dict) else None
    model = None
    if stage:
        model = {"status": stage.get("status") if stage.get("status") in ("accepted", "flagged", "fell_back") else "fell_back",
                 "role": stage.get("role") if stage.get("role") in ("rescue",) else "reply",
                 "detail": _text(stage.get("detail"), 300),
                 "problems": [_text(p, 200) for p in (stage.get("problems") or []) if isinstance(p, str)][:3]}
    brief = [_text(line, 600) for line in (case.get("brief") or []) if isinstance(line, str)][:8]
    drafts = _drafts(case, stage)
    return {
        "route": answer.get("action") if answer.get("action") in ("answer", "escalate", "refuse") else "escalate",
        "reason": reason if isinstance(reason, str) else None,
        "reason_label": _text(reason_info.get("label"), 80),
        "headline": _text(answer.get("headline"), 300),
        "suggested_reply": drafts[0]["text"] if drafts else "",
        "drafts": drafts,
        "handoff": _handoff(case),
        "citations": [c for c in (case.get("citations") or []) if isinstance(c, str)][:10],
        "model": model,
        "check_ok": bool(check.get("ok")) if check else None,
        "check_problems": [_text(p, 300) for p in (check.get("problems") or []) if isinstance(p, str)][:5],
        "brief": brief,
        "sections": sections[:3],
        "next_step": _text(case.get("next_step"), 400),
    }


# --- ticket states -----------------------------------------------------------------
# One code per ticket, worked out from the facts (never stored, so it cannot go out of date).
# The owner sees the code; the customer sees the plain words next to it. The colour is the same for both.

STATES = {
    #  code           owner label          customer wording             colour
    "NEW":          ("NEW",              "Received",                  "blue"),
    "OPEN":         ("OPEN",             "Received",                  "amber"),
    "REOPENED":     ("RE-OPENED",        "We are looking again",      "violet"),
    "PENDING":      ("PENDING",          "Answered, your turn",       "teal"),
    "SOLVED":       ("SOLVED",           "Solved",                    "green"),
    "TRIAGE_ERROR": ("TRIAGE ERROR",     "Received",                  "red"),
}


def state_of(thread: list, has_case: bool, has_error: bool, closed: bool) -> str:
    """thread: [{"author": "user"|"owner"}, ...], oldest first, the first message is the customer's report."""
    if closed:
        return "SOLVED"
    if thread[-1]["author"] == "owner":
        return "PENDING"
    if not has_case:
        return "TRIAGE_ERROR" if has_error else "NEW"
    return "REOPENED" if any(t["author"] == "owner" for t in thread) else "OPEN"


def state_view(code: str, for_owner: bool) -> dict:
    label, customer, colour = STATES[code]
    return {"code": code, "label": label if for_owner else customer, "colour": colour}


# --- screenshots -------------------------------------------------------------------

MAX_IMAGES = 3
MAX_IMAGE_BYTES = 1_500_000
_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


def image_type(data: bytes):
    """The real type of an image from its first bytes (never from the name or the type the browser claims), or None."""
    for signature, mime in _SIGNATURES:
        if data.startswith(signature):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def parse_images(raw) -> list:
    """The list of {"data": base64} the browser sends -> [(mime, bytes)]. Raises ValueError with a plain message."""
    import base64
    import binascii

    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_IMAGES:
        raise ValueError(f"You can attach up to {MAX_IMAGES} screenshots.")
    images = []
    for item in raw:
        text = item.get("data") if isinstance(item, dict) else None
        if not isinstance(text, str) or len(text) > MAX_IMAGE_BYTES * 4 // 3 + 16:
            raise ValueError("A screenshot is too large. Each one can be up to 1.5 MB.")
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("A screenshot could not be read.") from None
        mime = image_type(data)
        if mime is None or len(data) > MAX_IMAGE_BYTES:
            raise ValueError("Screenshots must be JPEG, PNG or WebP images of at most 1.5 MB.")
        images.append((mime, data))
    return images

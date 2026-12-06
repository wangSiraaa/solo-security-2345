"""Signed call tickets (HMAC-SHA256, stdlib only).

A ticket is ``base64url(payload_json).hex_hmac``.  It is not encrypted: the
pseudonyms and queue numbers are public anyway, and there is no real visitor
data in the programme.  What the MAC gives is unforgeability and tamper
evidence: the door verifies that the ticket's bindings
(acceptance number, pseudonym, call sequence, room, expiry) were issued by
the desk and have not been altered.

This is the same encrypt-then-MAC/HMAC discipline as :mod:`synth_ime.seal`,
in the compact token form used for a bearer ticket.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any, Dict

TICKET_DOMAIN = b"hall-ticket-v1"


class TicketError(Exception):
    """A ticket is malformed, wrongly signed, or otherwise unusable."""


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64url(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def issue_ticket(key: bytes, claims: Dict[str, Any]) -> str:
    """Mint a signed ticket token for ``claims``."""
    payload = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = _b64url(payload)
    tag = hmac.new(key, TICKET_DOMAIN + b":" + body.encode("ascii"), hashlib.sha256).hexdigest()
    return body + "." + tag


def parse_ticket(key: bytes, token: str) -> Dict[str, Any]:
    """Verify and decode a ticket.

    Raises :class:`TicketError` for any malformed token or bad MAC.  Expiry is
    the caller's policy (the desk compares ``exp`` against its clock so
    tests can drive time).
    """
    if not isinstance(token, str) or token.count(".") != 1:
        raise TicketError("malformed ticket")
    body, tag = token.split(".", 1)
    expected = hmac.new(key, TICKET_DOMAIN + b":" + body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(tag, expected):
        raise TicketError("ticket signature mismatch")
    try:
        claims = json.loads(_unb64url(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TicketError("ticket payload unreadable") from exc
    if not isinstance(claims, dict):
        raise TicketError("ticket payload not an object")
    return claims

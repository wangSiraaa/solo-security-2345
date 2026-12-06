"""The 取号台 (number desk): registrations, claims, calls, ticket release.

The desk is the only component that *actually* opens public call numbers,
selects the next waiting person and verifies tickets before release.  It
trusts a :class:`~hall.catalog.CatalogManifest` only after verifying its
signature and revision chain; every other fact (valid registrations, open
rooms/capacity, the ticket holder) lives in this ledger.

Concurrency
-----------
All check-then-act state transitions run under one re-entrant lock, so two
visitors choosing the same pseudonym concurrently produce exactly one active
claim (linearizable).  The threaded scene in
:mod:`hall.scenarios` / ``tests/test_hall_scenarios.py`` stresses this.

The operating scheme implemented here (the one delivered in ``HALL.md``) is
**claim the conflict-free name early, issue the public call only when a room
slot is confirmed, verify a signed one-call ticket three ways at the door,
and re-contact on lapse/source withdrawal**:

* :meth:`choose_pseudonym` atomically binds one public word to one
  registration for the life of that waiting engagement;
* :meth:`call_next` only creates a call when the target room is open and has
  a free slot counting both occupants and outstanding calls;
* :meth:`admit` checks ticket MAC/expiry/one-time use plus
  ticket == call == announced name/room;
* catalog revisions that remove a word before its call flag the holder for
  re-contact; a call already issued stays redeemable through its grace
  window (the call was lawful against the pinned revision).
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from .catalog import verify_manifest
from .tickets import TicketError, issue_ticket, parse_ticket

# Registration / engagement statuses.
WAITING = "waiting"
CALLED = "called"
ADMITTED = "admitted"
FINISHED = "finished"
LEFT = "left"

# Call dispositions.
CALL_CALLED = "called"
CALL_ADMITTED = "admitted"
CALL_LAPSED = "lapsed"
CALL_NO_SHOW = "no_show"
CALL_CANCELLED = "cancelled"


class DeskError(Exception):
    pass


class Clock:
    def now(self) -> float:
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> float:
        return time.time()


class FakeClock(Clock):
    """Deterministic clock for grace/expiry policy tests."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


@dataclass
class Registration:
    acceptance_no: str
    intake_seq: int
    user_id: Optional[str] = None
    status: str = WAITING
    pseudonym: Optional[str] = None
    needs_recontact: bool = False
    recontact_reason: Optional[str] = None
    created_at: float = 0.0
    note: str = ""


@dataclass
class Room:
    room_id: str
    capacity: int = 1
    open: bool = True
    occupancy: int = 0
    pending_calls: int = 0

    def can_receive(self) -> bool:
        return self.open and self.occupancy + self.pending_calls < self.capacity


@dataclass
class Call:
    call_seq: int
    acceptance_no: str
    pseudonym: str
    room_id: str
    catalog_revision: int
    ticket: str
    nonce: str
    called_at: float
    deadline: float
    status: str = CALL_CALLED
    admitted_at: Optional[float] = None
    closed_at: Optional[float] = None
    disposition_note: str = ""


@dataclass
class ChooseResult:
    ok: bool
    acceptance_no: str
    word: Optional[str] = None
    reason: Optional[str] = None
    holder: Optional[str] = None
    suggested: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "acceptance_no": self.acceptance_no,
            "word": self.word,
            "reason": self.reason,
            "holder": self.holder,
            "suggested": self.suggested,
        }


@dataclass
class CallResult:
    ok: bool
    call: Optional[Call] = None
    reason: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "call": None if self.call is None else {
                "call_seq": self.call.call_seq,
                "acceptance_no": self.call.acceptance_no,
                "pseudonym": self.call.pseudonym,
                "room_id": self.call.room_id,
                "status": self.call.status,
                "deadline": self.call.deadline,
            },
        }


@dataclass
class AdmitResult:
    ok: bool
    reason: Optional[str] = None
    call: Optional[Call] = None
    destination: Optional[str] = None
    detail: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "destination": self.destination,
            "call_seq": None if self.call is None else self.call.call_seq,
            "pseudonym": None if self.call is None else self.call.pseudonym,
            "detail": self.detail,
        }


@dataclass
class CatalogUpdate:
    revision: int
    changes: List[Dict[str, Any]] = field(default_factory=list)
    recontact: List[str] = field(default_factory=list)
    in_flight_calls: List[int] = field(default_factory=list)


class NumberDesk:
    """The station's number-taking window."""

    def __init__(
        self,
        catalog_key: bytes,
        ticket_key: Optional[bytes] = None,
        shift_id: str = "experience-station-shift",
        ticket_grace: float = 120.0,
        clock: Optional[Clock] = None,
    ) -> None:
        self.catalog_key = catalog_key
        self.ticket_key = ticket_key or catalog_key
        self.shift_id = shift_id
        self.grace = ticket_grace
        self.clock = clock or SystemClock()
        self._lock = threading.RLock()

        self.manifest: Optional[Dict[str, Any]] = None
        self.catalog_revision = 0
        self._last_manifest_sig = ""

        self.rooms: Dict[str, Room] = {}
        self.regs: Dict[str, Registration] = {}
        self.order: List[str] = []
        # Live unique pseudonym binding: public word -> acceptance number.
        self.claims: Dict[str, str] = {}
        self.claims_by_reg: Dict[str, str] = {}
        self.stale_words: Set[str] = set()

        self.calls: Dict[int, Call] = {}
        self._call_seq = 0
        self._event_seq = 0
        self.events: List[Dict[str, Any]] = []
        self._used_nonces: Set[str] = set()

    # ------------------------------------------------------------- audit
    def _event(self, kind: str, **details: Any) -> Dict[str, Any]:
        self._event_seq += 1
        ev = {"seq": self._event_seq, "ts": self.clock.now(), "type": kind, **details}
        self.events.append(ev)
        return ev

    def audit_trail(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self.events]

    # ------------------------------------------------------------ catalog
    def ingest_catalog(self, manifest: Dict[str, Any]) -> CatalogUpdate:
        """Verify and apply a word-library manifest (signature + chain)."""
        with self._lock:
            verify_manifest(self.catalog_key, manifest)
            rev = int(manifest["revision"])
            if rev <= self.catalog_revision:
                raise DeskError("catalog revision %d is not newer than %d" % (rev, self.catalog_revision))
            if manifest.get("shift_id") != self.shift_id:
                raise DeskError("manifest shift mismatch")
            if rev == 1:
                if manifest.get("prev_sig"):
                    raise DeskError("first manifest must have empty prev_sig")
            elif manifest.get("prev_sig") != self._last_manifest_sig:
                raise DeskError("catalog signature chain broken at revision %d" % rev)

            self.manifest = manifest
            self.catalog_revision = rev
            self._last_manifest_sig = manifest["sig"]
            public = set(manifest["visitor_words"])

            update = CatalogUpdate(revision=rev, changes=list(manifest.get("changes", [])))
            outstanding = {
                c.acceptance_no: c
                for c in self.calls.values()
                if c.status == CALL_CALLED
            }
            for no, reg in self.regs.items():
                word = self.claims_by_reg.get(no) or reg.pseudonym
                if not word or word in public:
                    continue
                if no in outstanding:
                    # Lawfully issued call against the pinned revision: the
                    # grace window still lets the holder redeem the ticket.
                    update.in_flight_calls.append(outstanding[no].call_seq)
                    self._event(
                        "catalog-word-revoked-in-flight",
                        acceptance_no=no,
                        pseudonym=word,
                        call_seq=outstanding[no].call_seq,
                        revision=rev,
                    )
                    continue
                # No live call: the reserved name can no longer be public.
                self.claims.pop(word, None)
                self.claims_by_reg.pop(no, None)
                self.stale_words.add(word)
                reg.pseudonym = word
                reg.needs_recontact = True
                reg.recontact_reason = "word-no-longer-public@rev%d" % rev
                update.recontact.append(no)
                self._event(
                    "recontact-required",
                    acceptance_no=no,
                    pseudonym=word,
                    reason=reg.recontact_reason,
                    revision=rev,
                )
            self._event("catalog-ingested", revision=rev, changes=len(update.changes))
            return update

    def public_sheet(self) -> List[str]:
        with self._lock:
            if self.manifest is None:
                raise DeskError("no catalog manifest ingested")
            return list(self.manifest["visitor_words"])

    def internal_words(self) -> List[str]:
        with self._lock:
            if self.manifest is None:
                raise DeskError("no catalog manifest ingested")
            return list(self.manifest["internal_words"])

    # ------------------------------------------------------------- rooms
    def open_room(self, room_id: str, capacity: int = 1) -> Room:
        with self._lock:
            room = self.rooms.get(room_id)
            if room is None:
                room = Room(room_id=room_id, capacity=capacity, open=True)
                self.rooms[room_id] = room
            else:
                room.open = True
                room.capacity = capacity
            self._event("room-opened", room=room_id, capacity=capacity)
            return room

    def close_room(self, room_id: str) -> None:
        with self._lock:
            room = self.rooms.get(room_id)
            if room is not None:
                room.open = False
                self._event("room-closed", room=room_id)

    # --------------------------------------------------------- registration
    def register(self, acceptance_no: str, user_id: Optional[str] = None) -> Registration:
        """Take an intake acceptance number (受理号) into the waiting queue."""
        with self._lock:
            if acceptance_no in self.regs:
                raise DeskError("acceptance number already registered: %s" % acceptance_no)
            reg = Registration(
                acceptance_no=acceptance_no,
                intake_seq=len(self.order) + 1,
                user_id=user_id,
                created_at=self.clock.now(),
            )
            self.regs[acceptance_no] = reg
            self.order.append(acceptance_no)
            self._event("registered", acceptance_no=acceptance_no, seq=reg.intake_seq, user=user_id)
            return reg

    def queue_snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "intake_seq": self.regs[no].intake_seq,
                    "acceptance_no": no,
                    "status": self.regs[no].status,
                    "pseudonym": self.regs[no].pseudonym,
                    "needs_recontact": self.regs[no].needs_recontact,
                    "recontact_reason": self.regs[no].recontact_reason,
                }
                for no in self.order
            ]

    # ----------------------------------------------------- pseudonym choice
    def next_available_word(self, forbidden: Iterable[str] = ()) -> Optional[str]:
        """Highest-ranked public word that is unclaimed and not forbidden."""
        with self._lock:
            if self.manifest is None:
                raise DeskError("no catalog manifest ingested")
            banned = set(forbidden)
            for w in self.manifest["visitor_words"]:
                if w in banned or w in self.claims:
                    continue
                return w
            return None

    def choose_pseudonym(
        self,
        acceptance_no: str,
        word: str,
        forbidden: Iterable[str] = (),
    ) -> ChooseResult:
        """Atomically bind ``word`` to ``acceptance_no``.

        The check-and-bind is atomic under the desk lock, so concurrent
        choices of the same word have exactly one winner.
        """
        with self._lock:
            reg = self.regs.get(acceptance_no)
            if reg is None:
                return ChooseResult(False, acceptance_no, reason="unknown-registration")
            if reg.status not in (WAITING,):
                return ChooseResult(
                    False, acceptance_no, word=word, reason="registration-%s" % reg.status
                )
            if self.manifest is None:
                return ChooseResult(False, acceptance_no, reason="catalog-not-loaded")
            public = set(self.manifest["visitor_words"])
            if word not in public:
                # Internal-only / withdrawn words can never be claimed for a
                # public call, even if a stale client still shows them.
                return ChooseResult(False, acceptance_no, word=word, reason="word-not-public")
            if word in set(forbidden):
                return ChooseResult(False, acceptance_no, word=word, reason="user-excluded")

            holder = self.claims.get(word)
            if holder is not None and holder != acceptance_no:
                suggested = self.next_available_word(forbidden)
                self._event(
                    "pseudonym-conflict",
                    acceptance_no=acceptance_no,
                    word=word,
                    holder=holder,
                )
                return ChooseResult(
                    False,
                    acceptance_no,
                    word=word,
                    reason="name-taken",
                    holder=holder,
                    suggested=suggested,
                )

            # Replace this registration's previous choice if it changed.
            old = self.claims_by_reg.get(acceptance_no)
            if old is not None and old != word:
                self.claims.pop(old, None)
            self.claims[word] = acceptance_no
            self.claims_by_reg[acceptance_no] = word
            reg.pseudonym = word
            reg.needs_recontact = False
            reg.recontact_reason = None
            self.stale_words.discard(word)
            self._event("pseudonym-chosen", acceptance_no=acceptance_no, word=word)
            return ChooseResult(True, acceptance_no, word=word)

    def confirm_recontact(self, acceptance_no: str) -> bool:
        """Record that the desk re-contacted a waiting holder.

        Succeeds (clears the flag) only when the current binding is still
        publicly callable; otherwise the visitor must re-choose a name.
        """
        with self._lock:
            reg = self.regs.get(acceptance_no)
            if reg is None:
                return False
            word = self.claims_by_reg.get(acceptance_no) or reg.pseudonym
            public = set(self.manifest["visitor_words"]) if self.manifest else set()
            if reg.status == WAITING and word in public and self.claims.get(word) == acceptance_no:
                reg.needs_recontact = False
                reg.recontact_reason = None
                self._event("recontact-confirmed", acceptance_no=acceptance_no)
                return True
            return False

    # ------------------------------------------------------------- calling
    def _callable_head(self) -> Optional[Registration]:
        for no in self.order:
            reg = self.regs[no]
            if reg.status != WAITING or reg.needs_recontact:
                continue
            word = self.claims_by_reg.get(no)
            if not word:
                continue
            if self.manifest and word not in set(self.manifest["visitor_words"]):
                continue
            return reg
        return None

    def call_next(self, room_id: str) -> CallResult:
        """Open the next public call for ``room_id`` if it can receive."""
        with self._lock:
            room = self.rooms.get(room_id)
            if room is None:
                return CallResult(False, reason="room-not-open")
            if not room.open:
                return CallResult(False, reason="room-closed")
            if not room.can_receive():
                return CallResult(False, reason="room-at-capacity")
            reg = self._callable_head()
            if reg is None:
                return CallResult(False, reason="no-callable-waiter")
            word = self.claims_by_reg[reg.acceptance_no]

            now = self.clock.now()
            self._call_seq += 1
            seq = self._call_seq
            deadline = now + self.grace
            nonce = secrets.token_hex(8)
            claims = {
                "typ": "hall-call-v1",
                "shift": self.shift_id,
                "call_seq": seq,
                "acceptance_no": reg.acceptance_no,
                "pseudonym": word,
                "room_id": room_id,
                "catalog_revision": self.catalog_revision,
                "iat": now,
                "exp": deadline,
                "nonce": nonce,
            }
            ticket = issue_ticket(self.ticket_key, claims)
            call = Call(
                call_seq=seq,
                acceptance_no=reg.acceptance_no,
                pseudonym=word,
                room_id=room_id,
                catalog_revision=self.catalog_revision,
                ticket=ticket,
                nonce=nonce,
                called_at=now,
                deadline=deadline,
            )
            self.calls[seq] = call
            reg.status = CALLED
            room.pending_calls += 1
            self._event(
                "public-call",
                call_seq=seq,
                acceptance_no=reg.acceptance_no,
                pseudonym=word,
                room=room_id,
                deadline=deadline,
                catalog_revision=self.catalog_revision,
            )
            return CallResult(True, call=call)

    # ------------------------------------------------------- ticket release
    def admit(
        self,
        ticket: str,
        expected_name: Optional[str] = None,
        room_id: Optional[str] = None,
    ) -> AdmitResult:
        """Verify the presented ticket and release the holder into the room.

        The checks are deliberately ordered so every failure leaves the
        ledger unchanged except for audited rejection / lapse bookkeeping.
        """
        with self._lock:
            try:
                claims = parse_ticket(self.ticket_key, ticket)
            except TicketError as exc:
                self._event("admit-rejected", reason="bad-ticket", detail=str(exc))
                return AdmitResult(False, reason="bad-ticket", detail=str(exc))

            if claims.get("typ") != "hall-call-v1" or claims.get("shift") != self.shift_id:
                self._event("admit-rejected", reason="wrong-ticket-context")
                return AdmitResult(False, reason="bad-ticket")

            now = self.clock.now()
            seq = claims.get("call_seq")
            call = self.calls.get(seq) if isinstance(seq, int) else None
            if call is None:
                self._event("admit-rejected", reason="unknown-call", call_seq=seq)
                return AdmitResult(False, reason="unknown-call")

            if now > claims.get("exp", 0):
                if call.status == CALL_CALLED:
                    call.status = CALL_LAPSED
                    call.closed_at = now
                    call.disposition_note = "call grace expired before ticket verification"
                    room = self.rooms.get(call.room_id)
                    if room is not None and room.pending_calls > 0:
                        room.pending_calls -= 1
                    reg = self.regs[call.acceptance_no]
                    reg.status = WAITING
                    reg.needs_recontact = True
                    reg.recontact_reason = "call-grace-expired@call%d" % call.call_seq
                    self._event(
                        "call-lapsed",
                        call_seq=call.call_seq,
                        acceptance_no=call.acceptance_no,
                        pseudonym=call.pseudonym,
                    )
                    self._event(
                        "recontact-required",
                        acceptance_no=call.acceptance_no,
                        reason=reg.recontact_reason,
                        call_seq=call.call_seq,
                    )
                self._event("admit-rejected", reason="expired", call_seq=call.call_seq)
                return AdmitResult(False, reason="expired", call=call)

            if call.status != CALL_CALLED:
                self._event(
                    "admit-rejected",
                    reason="already-resolved",
                    call_seq=call.call_seq,
                    status=call.status,
                )
                return AdmitResult(False, reason="already-resolved", call=call)

            if claims.get("nonce") in self._used_nonces:
                self._event("admit-rejected", reason="replay", call_seq=call.call_seq)
                return AdmitResult(False, reason="replay", call=call)

            # Three-way binding: signed ticket == desk call == announced name.
            if (
                claims.get("acceptance_no") != call.acceptance_no
                or claims.get("pseudonym") != call.pseudonym
                or claims.get("room_id") != call.room_id
                or claims.get("nonce") != call.nonce
            ):
                self._event("admit-rejected", reason="ticket-binding-mismatch", call_seq=call.call_seq)
                return AdmitResult(False, reason="ticket-binding-mismatch", call=call)

            if expected_name is not None and expected_name != call.pseudonym:
                self._event(
                    "admit-rejected",
                    reason="name-mismatch",
                    call_seq=call.call_seq,
                    announced=call.pseudonym,
                    presented=expected_name,
                )
                return AdmitResult(
                    False,
                    reason="name-mismatch",
                    call=call,
                    detail="presented name %r != called name %r" % (expected_name, call.pseudonym),
                )

            if room_id is not None and room_id != call.room_id:
                self._event(
                    "admit-rejected",
                    reason="wrong-room",
                    call_seq=call.call_seq,
                    called_room=call.room_id,
                    presented_room=room_id,
                )
                return AdmitResult(False, reason="wrong-room", call=call)

            room = self.rooms.get(call.room_id)
            if room is None or not room.open:
                self._event("admit-rejected", reason="room-unavailable", call_seq=call.call_seq)
                return AdmitResult(False, reason="room-unavailable", call=call)

            # Release: one-time ticket consumed, slot moved pending -> occupied.
            call.status = CALL_ADMITTED
            call.admitted_at = now
            self._used_nonces.add(call.nonce)
            room.pending_calls = max(0, room.pending_calls - 1)
            room.occupancy += 1
            reg = self.regs[call.acceptance_no]
            reg.status = ADMITTED
            self._event(
                "admitted",
                call_seq=call.call_seq,
                acceptance_no=call.acceptance_no,
                pseudonym=call.pseudonym,
                room=call.room_id,
                destination=call.room_id,
            )
            return AdmitResult(True, call=call, destination=call.room_id)

    # ------------------------------------------------------- leave / finish
    def mark_left(self, acceptance_no: str) -> Dict[str, Any]:
        """The ticket holder leaves (or is a confirmed no-show).

        Any outstanding call is closed as ``no_show``, its room slot is
        released, the pseudonym claim is freed for reuse, and the
        acceptance number becomes terminal (not redeemable).
        """
        with self._lock:
            reg = self.regs.get(acceptance_no)
            if reg is None:
                raise DeskError("unknown acceptance number: %s" % acceptance_no)
            closed_calls: List[int] = []
            for call in self.calls.values():
                if call.acceptance_no == acceptance_no and call.status == CALL_CALLED:
                    call.status = CALL_NO_SHOW
                    call.closed_at = self.clock.now()
                    call.disposition_note = "holder left before verification"
                    room = self.rooms.get(call.room_id)
                    if room is not None and room.pending_calls > 0:
                        room.pending_calls -= 1
                    closed_calls.append(call.call_seq)
                    self._event(
                        "call-no-show",
                        call_seq=call.call_seq,
                        acceptance_no=acceptance_no,
                        pseudonym=call.pseudonym,
                    )
            word = self.claims_by_reg.pop(acceptance_no, None)
            if word is not None:
                self.claims.pop(word, None)
            reg.status = LEFT
            reg.needs_recontact = False
            reg.recontact_reason = None
            self._event("visitor-left", acceptance_no=acceptance_no, released_word=word,
                        closed_calls=closed_calls)
            return {"acceptance_no": acceptance_no, "closed_calls": closed_calls,
                    "released_word": word}

    def finish_visit(self, acceptance_no: str) -> None:
        """Mark the examination finished: free the room and the name."""
        with self._lock:
            reg = self.regs.get(acceptance_no)
            if reg is None:
                raise DeskError("unknown acceptance number: %s" % acceptance_no)
            admitted = [
                c for c in self.calls.values()
                if c.acceptance_no == acceptance_no and c.status == CALL_ADMITTED
            ]
            for call in admitted:
                room = self.rooms.get(call.room_id)
                if room is not None and room.occupancy > 0:
                    room.occupancy -= 1
            word = self.claims_by_reg.pop(acceptance_no, None)
            if word is not None:
                self.claims.pop(word, None)
            reg.status = FINISHED
            self._event("visit-finished", acceptance_no=acceptance_no, released_word=word)

    # ------------------------------------------------------------- reports
    def call_ledger(self) -> List[Dict[str, Any]]:
        """Every public call and its tracked destination/disposition."""
        with self._lock:
            return [
                {
                    "call_seq": c.call_seq,
                    "call_label": "第%d号" % c.call_seq,
                    "acceptance_no": c.acceptance_no,
                    "pseudonym": c.pseudonym,
                    "room_id": c.room_id,
                    "catalog_revision": c.catalog_revision,
                    "status": c.status,
                    "destination": c.room_id if c.status == CALL_ADMITTED else None,
                    "called_at": c.called_at,
                    "deadline": c.deadline,
                    "closed_at": c.closed_at,
                    "note": c.disposition_note,
                }
                for c in sorted(self.calls.values(), key=lambda c: c.call_seq)
            ]

    def destinations(self) -> Dict[str, Any]:
        """Answer 'where did the called numbers go?' in one summary."""
        ledger = self.call_ledger()
        return {
            "admitted_to_room": [
                {"call_seq": e["call_seq"], "acceptance_no": e["acceptance_no"],
                 "pseudonym": e["pseudonym"], "room": e["destination"]}
                for e in ledger if e["status"] == CALL_ADMITTED
            ],
            "not_released": [
                {"call_seq": e["call_seq"], "acceptance_no": e["acceptance_no"],
                 "pseudonym": e["pseudonym"], "status": e["status"], "note": e["note"]}
                for e in ledger if e["status"] != CALL_ADMITTED
            ],
            "outstanding": [
                {"call_seq": e["call_seq"], "acceptance_no": e["acceptance_no"],
                 "pseudonym": e["pseudonym"], "room": e["room_id"]}
                for e in ledger if e["status"] == CALL_CALLED
            ],
        }

    def room_status(self, room_id: str) -> Dict[str, Any]:
        with self._lock:
            room = self.rooms.get(room_id)
            if room is None:
                return {"room_id": room_id, "exists": False}
            return {
                "room_id": room.room_id,
                "open": room.open,
                "capacity": room.capacity,
                "occupancy": room.occupancy,
                "pending_calls": room.pending_calls,
                "can_receive": room.can_receive(),
            }

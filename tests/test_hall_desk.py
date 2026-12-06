"""Tests for the number desk: claims, capacity-gated calls, ticket
verification, the redeemability/re-contact policy and wrong-person defence.
"""

from __future__ import annotations

import unittest

from hall import seed
from hall.desk import (
    CALL_ADMITTED,
    CALL_LAPSED,
    CALL_NO_SHOW,
    FakeClock,
    NumberDesk,
)
from hall.tickets import issue_ticket
from synth_ime import seal


def make_desk(grace: float = 300.0, clock=None, ingest: bool = True):
    cat = seed.build_catalog(clock=clock)
    ticket_key = seal.new_key()
    desk = NumberDesk(
        cat.key,
        ticket_key=ticket_key,
        shift_id=cat.shift_id,
        ticket_grace=grace,
        clock=clock or FakeClock(1_000_000.0),
    )
    if ingest:
        desk.ingest_catalog(cat.latest)
    return cat, desk, ticket_key


def register_choose(desk, no, word, user=None):
    desk.register(no, user_id=user)
    return desk.choose_pseudonym(no, word)


class RegistrationAndClaims(unittest.TestCase):
    def test_register_is_fifo_and_rejects_duplicate_number(self):
        _cat, desk, _k = make_desk()
        desk.register("A1")
        desk.register("A2")
        snap = desk.queue_snapshot()
        self.assertEqual([q["acceptance_no"] for q in snap], ["A1", "A2"])
        self.assertEqual([q["intake_seq"] for q in snap], [1, 2])
        with self.assertRaises(Exception):
            desk.register("A1")

    def test_choose_rejects_internal_withdrawn_and_taken_words(self):
        _cat, desk, _k = make_desk()
        desk.register("A1")
        # Internal-only protected words cannot be claimed.
        r = desk.choose_pseudonym("A1", "nava")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "word-not-public")
        # Unknown registration.
        r2 = desk.choose_pseudonym("NOPE", "luno")
        self.assertFalse(r2.ok)
        # Successful bind.
        r3 = desk.choose_pseudonym("A1", "luno")
        self.assertTrue(r3.ok)
        self.assertEqual(desk.claims["luno"], "A1")
        # Second registration cannot take the same word.
        desk.register("A2")
        r4 = desk.choose_pseudonym("A2", "luno")
        self.assertFalse(r4.ok)
        self.assertEqual(r4.reason, "name-taken")
        self.assertEqual(r4.holder, "A1")
        self.assertEqual(r4.suggested, "kalo")  # next ranked free word

    def test_user_forbidden_word_is_rejected(self):
        _cat, desk, _k = make_desk()
        desk.register("A1")
        r = desk.choose_pseudonym("A1", "luno", forbidden={"luno"})
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "user-excluded")

    def test_rechoose_replaces_old_binding(self):
        _cat, desk, _k = make_desk()
        register_choose(desk, "A1", "luno")
        r = desk.choose_pseudonym("A1", "miko")
        self.assertTrue(r.ok)
        self.assertNotIn("luno", desk.claims)
        self.assertEqual(desk.claims["miko"], "A1")
        self.assertEqual(desk.claims_by_reg["A1"], "miko")


class RoomCapacityAndCalls(unittest.TestCase):
    def test_call_without_open_room_and_capacity_gate(self):
        _cat, desk, _k = make_desk()
        register_choose(desk, "A1", "luno")
        r = desk.call_next("R1")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "room-not-open")

        desk.open_room("R1", capacity=1)
        r1 = desk.call_next("R1")
        self.assertTrue(r1.ok)
        self.assertEqual(r1.call.call_seq, 1)
        self.assertEqual(r1.call.pseudonym, "luno")
        # The outstanding call occupies the single slot.
        r2 = desk.call_next("R1")
        self.assertFalse(r2.ok)
        self.assertEqual(r2.reason, "room-at-capacity")

    def test_call_skips_stale_and_unbound_registrations(self):
        cat, desk, _k = make_desk()
        desk.register("A1")  # no pseudonym
        register_choose(desk, "A2", "zura")
        desk.open_room("R1")
        # A1 has no name -> skipped; A2 is callable.
        r = desk.call_next("R1")
        self.assertTrue(r.ok)
        self.assertEqual(r.call.acceptance_no, "A2")

        # Withdraw zura before the call is verified? Here A2's call already
        # exists; instead test the pre-call stale path on a fresh desk.
        cat2, desk2, _k2 = make_desk()
        desk2.open_room("R1")
        register_choose(desk2, "B1", "zura")
        cat2.revoke_publication("zura")
        m2 = cat2.publish()
        upd = desk2.ingest_catalog(m2)
        self.assertEqual(upd.recontact, ["B1"])
        self.assertTrue(desk2.regs["B1"].needs_recontact)
        r = desk2.call_next("R1")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "no-callable-waiter")

    def test_full_admit_path_and_audit(self):
        _cat, desk, _k = make_desk()
        desk.open_room("R1")
        register_choose(desk, "A1", "luno")
        cr = desk.call_next("R1")
        ar = desk.admit(cr.call.ticket, expected_name="luno")
        self.assertTrue(ar.ok, ar.reason)
        self.assertEqual(ar.destination, "R1")
        self.assertEqual(desk.calls[1].status, CALL_ADMITTED)
        self.assertEqual(desk.room_status("R1")["occupancy"], 1)
        kinds = [e["type"] for e in desk.audit_trail()]
        self.assertIn("public-call", kinds)
        self.assertIn("admitted", kinds)
        dest = desk.destinations()
        self.assertEqual([d["acceptance_no"] for d in dest["admitted_to_room"]], ["A1"])


class TicketSecurity(unittest.TestCase):
    def _called(self, word="luno", no="A1"):
        _cat, desk, key = make_desk()
        desk.open_room("R1")
        register_choose(desk, no, word)
        cr = desk.call_next("R1")
        return desk, key, cr.call

    def test_tampered_and_wrong_key_tickets_rejected(self):
        desk, _key, call = self._called()
        tampered = call.ticket[:-1] + ("0" if call.ticket[-1] != "0" else "1")
        ar = desk.admit(tampered, expected_name=call.pseudonym)
        self.assertFalse(ar.ok)
        self.assertEqual(ar.reason, "bad-ticket")

        forged = issue_ticket(b"another-station-key", {
            "typ": "hall-call-v1", "shift": seed.SHIFT_ID, "call_seq": call.call_seq,
            "acceptance_no": call.acceptance_no, "pseudonym": call.pseudonym,
            "room_id": call.room_id, "exp": 10**12, "nonce": "x",
        })
        ar2 = desk.admit(forged, expected_name=call.pseudonym)
        self.assertFalse(ar2.ok)
        self.assertEqual(ar2.reason, "bad-ticket")

    def test_wrong_name_and_wrong_room_rejected(self):
        desk, _k, call = self._called()
        ar = desk.admit(call.ticket, expected_name="nava")
        self.assertFalse(ar.ok)
        self.assertEqual(ar.reason, "name-mismatch")
        # Failed checks must not consume the ticket or change the call.
        self.assertEqual(desk.calls[call.call_seq].status, "called")

        ar2 = desk.admit(call.ticket, room_id="R2")
        self.assertFalse(ar2.ok)
        self.assertEqual(ar2.reason, "wrong-room")

        ok = desk.admit(call.ticket, expected_name=call.pseudonym)
        self.assertTrue(ok.ok)

    def test_replay_after_admit_rejected(self):
        desk, _k, call = self._called()
        first = desk.admit(call.ticket, expected_name=call.pseudonym)
        self.assertTrue(first.ok)
        second = desk.admit(call.ticket, expected_name=call.pseudonym)
        self.assertFalse(second.ok)
        self.assertEqual(second.reason, "already-resolved")
        # Room occupancy counted once.
        self.assertEqual(desk.room_status("R1")["occupancy"], 1)

    def test_malformed_ticket_rejected(self):
        _cat, desk, _k = make_desk()
        for bad in ("", "not-a-ticket", "a.b.c", "@@@.###"):
            ar = desk.admit(bad)
            self.assertFalse(ar.ok)
            self.assertEqual(ar.reason, "bad-ticket")


class GraceAndRecontactPolicy(unittest.TestCase):
    def test_ticket_redeemable_within_grace_then_expires(self):
        clock = FakeClock(2_000_000.0)
        _cat, desk, _k = make_desk(grace=10.0, clock=clock)
        desk.open_room("R1")
        register_choose(desk, "A1", "luno")
        call = desk.call_next("R1").call

        clock.advance(9)
        ok = desk.admit(call.ticket, expected_name="luno")
        self.assertTrue(ok.ok, "within grace the original ticket is redeemable")
        desk.finish_visit("A1")

        # Second engagement whose call times out.
        desk.register("A2")
        desk.choose_pseudonym("A2", "tesi")
        call2 = desk.call_next("R1").call
        clock.advance(11)
        late = desk.admit(call2.ticket, expected_name="tesi")
        self.assertFalse(late.ok)
        self.assertEqual(late.reason, "expired")
        self.assertEqual(desk.calls[call2.call_seq].status, CALL_LAPSED)
        self.assertTrue(desk.regs["A2"].needs_recontact)
        # The room slot was released by the lapse.
        self.assertEqual(desk.room_status("R1")["pending_calls"], 0)

        # Re-contact confirmed -> fresh call with a fresh ticket.
        self.assertTrue(desk.confirm_recontact("A2"))
        renewed = desk.call_next("R1")
        self.assertTrue(renewed.ok)
        self.assertNotEqual(renewed.call.ticket, call2.ticket)
        ok2 = desk.admit(renewed.call.ticket, expected_name="tesi")
        self.assertTrue(ok2.ok)

    def test_source_revoked_after_call_still_redeemable_in_grace(self):
        clock = FakeClock(3_000_000.0)
        cat, desk, _k = make_desk(grace=300.0, clock=clock)
        desk.open_room("R1")
        register_choose(desk, "A1", "zura")
        call = desk.call_next("R1").call
        # Catalog moves zura to internal AFTER the lawful call was issued.
        cat.revoke_publication("zura")
        m2 = cat.publish()
        upd = desk.ingest_catalog(m2)
        self.assertEqual(upd.in_flight_calls, [call.call_seq])
        # The pinned in-flight call remains redeemable within its grace.
        ar = desk.admit(call.ticket, expected_name="zura")
        self.assertTrue(ar.ok, ar.reason)
        self.assertEqual(desk.calls[call.call_seq].status, CALL_ADMITTED)

    def test_source_revoked_before_call_requires_rechoose(self):
        cat, desk, _k = make_desk()
        desk.open_room("R1")
        register_choose(desk, "A1", "zura")
        cat.revoke_publication("zura")
        desk.ingest_catalog(cat.publish())
        # confirm_recontact cannot clear while the name is non-public.
        self.assertFalse(desk.confirm_recontact("A1"))
        r = desk.choose_pseudonym("A1", "miko")
        self.assertTrue(r.ok)
        cr = desk.call_next("R1")
        self.assertTrue(cr.ok)
        self.assertEqual(cr.call.pseudonym, "miko")


class LeaveAndQueueAdvance(unittest.TestCase):
    def test_mark_left_no_shows_call_frees_name_and_advances(self):
        _cat, desk, _k = make_desk()
        desk.open_room("R1")
        register_choose(desk, "A1", "luno")
        register_choose(desk, "A2", "miko")
        c1 = desk.call_next("R1").call
        left = desk.mark_left("A1")
        self.assertEqual(left["closed_calls"], [c1.call_seq])
        self.assertEqual(left["released_word"], "luno")
        self.assertEqual(desk.calls[c1.call_seq].status, CALL_NO_SHOW)
        self.assertEqual(desk.room_status("R1")["pending_calls"], 0)
        # Name reusable immediately.
        desk.register("A3")
        self.assertTrue(desk.choose_pseudonym("A3", "luno").ok)
        # Queue advances to A2 next.
        c2 = desk.call_next("R1").call
        self.assertEqual(c2.acceptance_no, "A2")
        self.assertEqual(c2.pseudonym, "miko")
        ok = desk.admit(c2.ticket, expected_name="miko")
        self.assertTrue(ok.ok)
        # A1's number is terminal and its old ticket can never be admitted.
        old = desk.admit(c1.ticket, expected_name="luno")
        self.assertFalse(old.ok)
        self.assertEqual(old.reason, "already-resolved")

    def test_leave_before_call_releases_reservation(self):
        _cat, desk, _k = make_desk()
        register_choose(desk, "A1", "luno")
        out = desk.mark_left("A1")
        self.assertEqual(out["closed_calls"], [])
        self.assertEqual(out["released_word"], "luno")
        self.assertEqual(desk.claims, {})
        desk.register("A2")
        self.assertTrue(desk.choose_pseudonym("A2", "luno").ok)


class ManifestChainGuards(unittest.TestCase):
    def test_stale_or_broken_manifest_rejected(self):
        cat, desk, _k = make_desk()
        m2 = cat.publish()  # revision 2 but desk already at 1
        # Replaying an older revision is refused.
        with self.assertRaises(Exception):
            desk.ingest_catalog(cat.history[0])
        # A valid newer manifest applies.
        upd = desk.ingest_catalog(m2)
        self.assertEqual(upd.revision, 2)
        # Chain break: craft revision 3 with a wrong prev_sig.
        m3 = cat.publish()
        m3["prev_sig"] = "deadbeef"
        from hall.catalog import sign_manifest
        m3["sig"] = sign_manifest(cat.key, m3)
        with self.assertRaises(Exception):
            desk.ingest_catalog(m3)


if __name__ == "__main__":
    unittest.main()

"""End-to-end tests for the staged hall sessions.

The scenario functions in :mod:`hall.scenarios` contain the executable show;
these tests run them and additionally hammer the duplicate-choice race to
prove the atomic claim under repeated threaded contention.
"""

from __future__ import annotations

import threading
import unittest

from hall import seed
from hall.desk import NumberDesk
from hall.scenarios import (
    scene_call_grace_policy,
    scene_contributor_removal,
    scene_duplicate_choice,
    scene_holder_left_candidate_kept,
    scene_shift_change_one_room,
    scene_source_withdrawn_quota_kept,
)
from synth_ime import seal


class StagedScenes(unittest.TestCase):
    def test_scene_1_duplicate_choice(self):
        rep = scene_duplicate_choice()
        self.assertTrue(all(line for line in rep.lines))
        f = rep.facts
        self.assertIn(f["winner"], ("P1", "P2"))
        self.assertIn(f["loser"], ("P1", "P2"))
        self.assertNotEqual(f["winner"], f["loser"])
        self.assertEqual(f["alternative"], "kalo")
        self.assertEqual(len(f["served"]), 2)
        self.assertEqual({s["pseudonym"] for s in f["served"]}, {"luno", "kalo"})

    def test_scene_2_source_withdrawn_quota_kept(self):
        rep = scene_source_withdrawn_quota_kept()
        f = rep.facts
        self.assertEqual(f["queue_after_change"], ["Q1", "Q2"])
        self.assertEqual(f["recontact"], ["Q1"])
        self.assertIn("zura", f["internal_words"])
        self.assertFalse(set(f["internal_words"]) & {"kalo", "luno", "miko", "pavi", "tesi"})
        self.assertEqual([c[2] for c in f["calls"]], ["luno", "miko"])
        self.assertTrue(all(c[3] == "admitted" for c in f["calls"]))

    def test_scene_3_contributor_removal_shared_survives(self):
        rep = scene_contributor_removal()
        self.assertEqual(rep.facts["before_counts"], {"tesi": 2, "sele": 1})
        self.assertEqual(rep.facts["after_counts"], {"tesi": 1})
        self.assertEqual(rep.facts["internal_words"], ["nava"])

    def test_scene_4_holder_left_candidate_kept(self):
        rep = scene_holder_left_candidate_kept()
        ledger = rep.facts["ledger"]
        self.assertEqual(ledger[0][3], "no_show")
        self.assertEqual(ledger[0][1], "H1")
        admitted_rooms = [(e["acceptance_no"], e["room"]) for e in rep.facts["admitted"]]
        self.assertIn(("H2", seed.ROOM), admitted_rooms)
        self.assertIn(("H3", seed.ROOM), admitted_rooms)
        self.assertEqual(rep.facts["luno_reused_by"], "H3")

    def test_scene_5_shift_change_one_room_defends_wrong_person(self):
        rep = scene_shift_change_one_room()
        f = rep.facts
        self.assertEqual(len(f["admitted"]), 2)
        self.assertEqual(
            sorted(f["rejected_attempts"]),
            ["already-resolved", "bad-ticket", "bad-ticket", "name-mismatch", "wrong-room"],
        )
        self.assertEqual(f["room_final"]["occupancy"], 0)
        self.assertTrue(f["audit_events"] > 10)

    def test_scene_6_grace_policy(self):
        rep = scene_call_grace_policy()
        f = rep.facts
        self.assertTrue(f["first_in_grace_admitted"])
        self.assertTrue(f["renewed_admitted"])
        self.assertEqual(f["renewed_call"], f["expired_call"] + 1)


class DuplicateChoiceRaceStress(unittest.TestCase):
    def test_many_threads_same_word_exactly_one_claim(self):
        # The rev-1 sheet has six public words; six contenders all reach for
        # ``luno``.  The invariant under stress is one winner for the
        # contested word; the five losers then take the other five names.
        n = 6
        for trial in range(20):
            cat = seed.build_catalog()
            desk = NumberDesk(cat.key, ticket_key=seal.new_key(), shift_id=cat.shift_id)
            desk.ingest_catalog(cat.latest)
            for i in range(n):
                desk.register("V%02d" % i)
            barrier = threading.Barrier(n)
            outcomes = []
            lock = threading.Lock()

            def choose(i):
                barrier.wait()
                res = desk.choose_pseudonym("V%02d" % i, "luno")
                with lock:
                    outcomes.append(res)

            threads = [threading.Thread(target=choose, args=(i,)) for i in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            winners = [r for r in outcomes if r.ok]
            losers = [r for r in outcomes if not r.ok]
            self.assertEqual(len(winners), 1, "trial %d: %d winners" % (trial, len(winners)))
            self.assertEqual(len(losers), n - 1)
            self.assertTrue(all(r.reason == "name-taken" for r in losers))
            winner_no = winners[0].acceptance_no
            self.assertEqual(desk.claims["luno"], winner_no)
            # Every loser can still get a distinct alternative and the whole
            # sheet ends with exactly one binding per public word.
            for r in losers:
                alt = desk.next_available_word()
                self.assertIsNotNone(alt)
                ok = desk.choose_pseudonym(r.acceptance_no, alt)
                self.assertTrue(ok.ok, (r.acceptance_no, alt, ok.reason))
            self.assertEqual(len(desk.claims), n)
            self.assertEqual(len(set(desk.claims.values())), n)


if __name__ == "__main__":
    unittest.main()

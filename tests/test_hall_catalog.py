"""Tests for the word-library side: scope classification, signed manifests,
change deltas, exact contributor removal and per-user exclusion isolation.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from hall import seed
from hall.catalog import ManifestError, WordCatalog, verify_manifest
from synth_ime.engine import Device, JsonStore


class SeedManifestContract(unittest.TestCase):
    def setUp(self):
        self.cat = seed.build_catalog()
        self.m = self.cat.latest

    def test_revision_one_public_sheet_matches_expected_ranking(self):
        self.assertEqual(self.m["revision"], 1)
        self.assertEqual(self.m["visitor_words"], seed.REV1_PUBLIC_WORDS)
        self.assertEqual(self.m["internal_words"], seed.REV1_INTERNAL_WORDS)

    def test_internal_group_words_are_never_public(self):
        public = set(self.m["visitor_words"])
        for w in ("nava", "sele"):
            self.assertNotIn(w, public)
        # zura is public at rev 1 because ga explicitly published it.
        self.assertIn("zura", public)

    def test_every_candidate_carries_auditable_provenance(self):
        by_word = {c["word"]: c for c in self.m["candidates"]}
        zura = by_word["zura"]
        kinds = {(s["kind"], s["visibility"]) for s in zura["sources"]}
        self.assertIn(("group-public", "public"), kinds)
        self.assertIn(("group-internal", "internal"), kinds)
        luno = by_word["luno"]
        self.assertTrue(any(s["kind"] == "public-base" for s in luno["sources"]))
        # Ranking is content-derived: ranks are contiguous and ordered.
        self.assertEqual([c["rank"] for c in self.m["candidates"]], list(range(len(self.m["candidates"]))))

    def test_manifest_is_signed_and_tamper_evident(self):
        verify_manifest(self.cat.key, self.m)  # does not raise
        tampered = json.loads(json.dumps(self.m))
        tampered["visitor_words"].append("nava")
        with self.assertRaises(ManifestError):
            verify_manifest(self.cat.key, tampered)
        wrong_key = WordCatalog(key=b"0" * 32)
        with self.assertRaises(ManifestError):
            verify_manifest(wrong_key.key, self.m)

    def test_initial_change_set_records_added_candidates(self):
        ops = {(c["op"], c["word"]) for c in self.m["changes"]}
        self.assertIn(("added", "luno"), ops)
        self.assertIn(("protected-internal", "nava"), ops)
        self.assertIn(("protected-internal", "sele"), ops)


class ScopeChangeAndRemoval(unittest.TestCase):
    def test_revoke_publication_moves_word_to_internal_with_change(self):
        cat = seed.build_catalog()
        self.assertEqual(cat.revoke_publication("zura"), 1)
        m2 = cat.publish(reason="withdraw publication")
        self.assertEqual(m2["revision"], 2)
        self.assertEqual(m2["prev_revision"], 1)
        self.assertEqual(m2["prev_sig"], cat.history[0]["sig"])
        self.assertNotIn("zura", m2["visitor_words"])
        self.assertIn("zura", m2["internal_words"])
        change = next(c for c in m2["changes"] if c["word"] == "zura" and c["op"] == "removed")
        self.assertEqual(change["to"], "group-internal")
        # Signature chain still verifies.
        verify_manifest(cat.key, m2)

    def test_contributor_exit_keeps_shared_transition_at_remaining_count(self):
        # Hall-layer reprise of baseline_checks/shared.py.
        cat = seed.build_catalog()
        self.assertEqual(cat.device.counts_for("nava "), {"tesi": 2, "sele": 1})
        self.assertEqual(cat.remove_contributor(seed.TOK_GA), "revoked")
        m = cat.publish(reason="ga leaves")
        # gb still taught nava -> tesi once.
        self.assertEqual(cat.device.counts_for("nava "), {"tesi": 1})
        # The shared internal word nava remains protected via gb's record.
        self.assertIn("nava", m["internal_words"])
        # ga-only sele has no surviving source at all.
        self.assertNotIn("sele", m["internal_words"])
        self.assertNotIn("sele", m["visitor_words"])
        # Public words are untouched by a group contributor exit.
        for w in ("luno", "kalo", "miko", "tesi", "pavi"):
            self.assertIn(w, m["visitor_words"])
        # Idempotent.
        self.assertEqual(cat.remove_contributor("ga"), "already-removed")

    def test_remove_by_contributor_id_and_token_equivalent(self):
        cat = seed.build_catalog()
        self.assertEqual(cat.remove_contributor("ga"), "revoked")
        self.assertEqual(cat.remove_contributor(seed.TOK_GB), "revoked")
        m = cat.publish()
        # No group sources remain; only the public base sheet survives.
        # luno has base weight 3; kalo/miko weight 2; pavi/tesi weight 1.
        self.assertEqual(m["visitor_words"], ["luno", "kalo", "miko", "pavi", "tesi"])
        self.assertEqual(m["internal_words"], [])


class PersonalExclusions(unittest.TestCase):
    def test_one_users_exclusion_changes_only_their_sheet(self):
        cat = seed.build_catalog()
        master_before = list(cat.public_words())
        model_before = json.dumps(cat.device._model, sort_keys=True)
        # reader-a excludes luno; reader-b has no exclusions.
        cat.add_user_exclusion("reader-a", "luno")
        self.assertEqual(cat.user_exclusions("reader-a"), {"luno"})
        self.assertEqual(cat.user_exclusions("reader-b"), set())

        sheet_a = cat.visitor_sheet("reader-a")
        sheet_b = cat.visitor_sheet("reader-b")
        master = cat.visitor_sheet()
        self.assertNotIn("luno", sheet_a)
        # The excluded word is post-filtered: the next ranked candidate leads.
        self.assertEqual(sheet_a[0], "kalo")
        self.assertIn("luno", sheet_b)
        self.assertEqual(sheet_b, master)
        # The master manifest and the merged model are untouched by filtering.
        self.assertEqual(cat.public_words(), master_before)
        self.assertIn("luno", cat.latest["visitor_words"])
        self.assertEqual(json.dumps(cat.device._model, sort_keys=True), model_before)

    def test_exclusion_is_scoped_per_user_and_removable(self):
        cat = seed.build_catalog()
        cat.add_user_exclusion("a", "miko")
        cat.add_user_exclusion("b", "kalo")
        self.assertNotIn("miko", cat.visitor_sheet("a"))
        self.assertIn("miko", cat.visitor_sheet("b"))
        self.assertNotIn("kalo", cat.visitor_sheet("b"))
        self.assertIn("kalo", cat.visitor_sheet("a"))
        cat.remove_user_exclusion("a", "miko")
        self.assertIn("miko", cat.visitor_sheet("a"))


class PersistentDeviceRoundtrip(unittest.TestCase):
    def test_sealed_device_and_per_user_exclusion_reload(self):
        path = tempfile.mktemp(prefix="hall-cat-", suffix=".json")
        catalog_key = b"station-catalog-key-0123456789ab"
        try:
            dev = Device(JsonStore(path))
            cat = WordCatalog(device=dev, key=catalog_key)
            cat.set_public_base(["luno kalo", "luno miko"])
            cat.teach("ga", "a" * 64, ["nava tesi"], visibility="internal")
            m1 = cat.publish()
            cat.add_user_exclusion("u1", "luno")
            self.assertTrue(os.path.exists(path))

            # A fresh device over the same file reloads sealed counts and the
            # per-user exclusion list (the post-filter lives in device state).
            dev2 = Device(JsonStore(path))
            self.assertIn("luno", dev2.vocabulary())
            self.assertEqual(dev2.local_disabled_for("u1"), {"luno"})
            verify_manifest(catalog_key, m1)
        finally:
            if os.path.exists(path):
                os.unlink(path)


if __name__ == "__main__":
    unittest.main()

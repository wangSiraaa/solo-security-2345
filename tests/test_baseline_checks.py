"""Runs the two attached short checks in ``baseline_checks/``.

These are the task's two acceptance probes for the inherited invariants:

* ``shared.py``  — removing one contributor leaves a shared word at the
  remaining count (shared contribution is not deleted with the contributor);
* ``local.py``   — one user's excluded words filter only their own list and
  never another user's ranking.

The scripts insert their own repository root on ``sys.path``, so the
worktree copy can be run separately by hand; here we run the main-tree
copies as subprocesses exactly as a grader would.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / "baseline_checks"


class AttachedShortChecks(unittest.TestCase):
    def _run(self, name: str) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [sys.executable, str(CHECKS / name)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            "%s failed:\nstdout=%s\nstderr=%s" % (name, proc.stdout, proc.stderr),
        )
        return proc

    def test_shared_word_survives_contributor_exit(self):
        proc = self._run("shared.py")
        self.assertIn("Shared transition survives member exit", proc.stdout)

    def test_personal_exclusion_does_not_affect_others(self):
        proc = self._run("local.py")
        self.assertIn("One user's word filter changes only their visible suggestions", proc.stdout)


if __name__ == "__main__":
    unittest.main()

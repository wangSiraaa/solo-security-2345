"""Command-line driver for the hall sessions.

Run from the repository root::

    python3 -m hall.demo

It runs every staged session in :mod:`hall.scenarios`, prints the Chinese
transcript, and exits non-zero if any asserted outcome fails.  The same
scenarios are exercised by ``tests/test_hall_scenarios.py``.
"""

from __future__ import annotations

import sys
import traceback
from typing import List

from .scenarios import SCENARIOS, SceneReport


def print_report(rep: SceneReport, index: int, total: int) -> None:
    bar = "=" * 72
    print()
    print(bar)
    print("[%d/%d] %s" % (index, total, rep.title))
    print(bar)
    for line in rep.lines:
        print("  " + line)
    print("  -> 事实核验: %s" % _short_facts(rep.facts))
    print("  [PASS] %s" % rep.key)


def _short_facts(facts: dict) -> str:
    keep = {
        k: v for k, v in facts.items()
        if k in ("winner", "loser", "alternative", "queue_after_change",
                 "recontact", "internal_words", "luno_reused_by",
                 "rejected_attempts", "grace_seconds", "expired_call",
                 "renewed_call", "first_in_grace_admitted", "renewed_admitted")
    }
    return ", ".join("%s=%r" % (k, v) for k, v in keep.items()) or "all assertions passed"


def main(argv: List[str] | None = None) -> int:
    total = len(SCENARIOS)
    failed = 0
    for i, fn in enumerate(SCENARIOS, start=1):
        try:
            rep = fn()
            print_report(rep, i, total)
        except Exception:  # noqa: BLE001 - the demo must report any scene failure
            failed += 1
            print()
            print("!" * 72)
            print("[%d/%d] SCENE FAILED: %s" % (i, total, fn.__name__))
            print("!" * 72)
            traceback.print_exc()
    print()
    print("=" * 72)
    if failed:
        print("HALL DEMO: %d/%d scenes FAILED" % (failed, total))
        return 1
    print("HALL DEMO: all %d scenes verified (duplicate choice, source withdrawal," % total)
    print("contributor removal, holder departure, one-room shift change, grace policy).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

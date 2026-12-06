"""Deterministic synthetic station seed for the hall sessions.

All words and sentences are invented (no real visitor data), matching the
repo convention.  The seed is deliberately shaped so every required check has
a concrete word:

``luno`` / ``kalo`` / ``miko`` / ``tesi`` / ``pavi``
    public-base words (always public; ``tesi`` is also used inside group
    sentences, which proves public sources survive mixed usage);
``nava`` / ``sele``
    group-internal nicknames only -> protected and absent from visitor
    sheets; ``nava tesi`` is taught by *two* contributors, so removing one
    keeps the shared transition at the remaining count;
``zura``
    a group word that has an explicit public publication *and* internal
    usage; withdrawing the publication moves it to protected internal and
    drives the "quota kept, source no longer public" session.
"""

from __future__ import annotations

from typing import Optional

from .catalog import WordCatalog

# Fixed 64-char tokens exactly like the baseline checks / walkthrough tests.
TOK_GA = "a" * 64   # contributor ga (familiar group member)
TOK_GB = "b" * 64   # contributor gb (second group member)

SHIFT_ID = "shift-2345"
ROOM = "R1"

# Public base corpus: gives luno/kalo/miko/tesi/pavi public sources.
BASE_SENTENCES = [
    "luno kalo miko",
    "luno miko kalo",
    "tesi pavi luno",
]

# ga's internal nickname teaching (shared nava->tesi with gb below).
GA_INTERNAL = [
    "nava tesi",
    "nava sele",
    "zura nava",
]

# ga's explicit public publication of zura (the source later withdrawn).
GA_PUBLIC = [
    "zura miko kalo",
]

# gb also teaches the shared internal pair nava->tesi.
GB_INTERNAL = [
    "nava tesi",
]

# Expected ranked public sheet at revision 1:
#   weights: luno=3, kalo=3 (base 2 + ga-public 1), miko=3 (base 2 + 1),
#            pavi=1, tesi=1, zura=1 (ga-public)
#   tie broken by word asc within weight 3 and weight 1.
REV1_PUBLIC_WORDS = ["kalo", "luno", "miko", "pavi", "tesi", "zura"]
REV1_INTERNAL_WORDS = ["nava", "sele"]  # zura is still public at rev 1


def build_catalog(clock=None, shift_id: str = SHIFT_ID) -> WordCatalog:
    """Create and seed a catalog and publish its revision-1 manifest."""
    cat = WordCatalog(shift_id=shift_id, clock=clock)
    cat.set_public_base(BASE_SENTENCES)
    cat.teach("ga", TOK_GA, GA_INTERNAL, visibility="internal", group="alpha-group")
    cat.teach("ga", TOK_GA, GA_PUBLIC, visibility="public", group="alpha-group")
    cat.teach("gb", TOK_GB, GB_INTERNAL, visibility="internal", group="alpha-group")
    cat.publish(reason="shift-open")
    return cat

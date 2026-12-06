"""Hall / waiting-room pseudonym system for the experience station.

The package turns the shareable input-method engine into the two roles of the
story:

* :mod:`hall.catalog` is the **词库端** (word-library side).  It keeps the
  public base corpus and the familiar group's contributions on top of the
  verified :class:`synth_ime.engine.Device` (merged counts + exact
  compensating receipts), classifies every candidate word by its *public
  usage scope*, protects group-internal nicknames, and hands the number desk
  a signed, revision-chained :class:`CatalogManifest` containing the candidate
  set **and** the changes since the previous revision.
* :mod:`hall.desk` is the **取号台** (number desk).  It verifies the manifest
  and then runs the real waiting room: valid registrations, unique pseudonym
  claims, room-capacity-gated public calls, signed tickets and three-way
  ticket verification at release.
* :mod:`hall.tickets` is the stdlib HMAC ticket format.
* :mod:`hall.scenarios` stages the required sessions (duplicate choice,
  source withdrawal with quota kept, holder departure with candidate kept,
  the one-room shift change, call grace) and :mod:`hall.demo` prints them.

Everything uses invented words and synthetic data only.
"""

from .catalog import (  # noqa: F401
    CatalogError,
    WordCatalog,
    verify_manifest,
)
from .desk import (  # noqa: F401
    AdmitResult,
    CallResult,
    ChooseResult,
    FakeClock,
    NumberDesk,
    SystemClock,
)
from .tickets import TicketError, issue_ticket, parse_ticket

__all__ = [
    "CatalogError",
    "WordCatalog",
    "verify_manifest",
    "AdmitResult",
    "CallResult",
    "ChooseResult",
    "FakeClock",
    "NumberDesk",
    "SystemClock",
    "TicketError",
    "issue_ticket",
    "parse_ticket",
]

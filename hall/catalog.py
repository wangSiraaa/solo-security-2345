"""Word-library side: public pseudonym candidates with verifiable scope.

The catalog is the trusted 词库端 of the experience station.  Its job is to
give the 取号台 (``NumberDesk``) one artefact it can audit: a signed,
revision-chained manifest that answers

* **which words may be used as this shift's public pseudonyms**
  (``visitor_words``, ranked by public usage weight);
* **where each word's public usage comes from** (``candidates[*].sources``:
  public base corpus vs. a group's explicitly published contribution);
* **which words are only group-internal nicknames** (``internal_words``) and
  must never reach a visitor sheet;
* **what changed since the previous revision** (``changes``), with a
  monotonic ``revision`` and a signature chain.

The count/revocation machinery is reused unchanged from
:mod:`synth_ime.engine`: every group contribution is taught to a real
``Device``, and removing a contributor applies the exact inverse of their
sentences.  Shared words therefore survive at their remaining count (the
property proven by ``baseline_checks/shared.py``), and a user's exclusion
list is the device's per-user post-filter, never a mutation of the shared
model (``baseline_checks/local.py``).

Scope rule (the protection for group-internal words)
----------------------------------------------------
A word is a public candidate iff it occurs in at least one **public-visible
source**: a sentence of the public base corpus, or a group sentence whose
visibility is ``public`` (the group explicitly published it for this shift).
A word that occurs only in ``internal`` group sentences is a protected
group-internal nickname: it is listed in the manifest's audit-only
``internal_words`` and filtered out of every visitor sheet.  Internal usage
coexisting with a public source does not taint the word; the full source
list stays in the manifest so the desk can see both.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from synth_ime.engine import Device, MemoryStore, normalize_sentence
from synth_ime import seal

# Source / visibility labels.
PUBLIC_BASE = "public-base"
GROUP_PUBLIC = "group-public"
GROUP_INTERNAL = "group-internal"

VIS_PUBLIC = "public"
VIS_INTERNAL = "internal"

MANIFEST_DOMAIN = b"hall-catalog-manifest-v1"


class CatalogError(Exception):
    """Base class for catalog / manifest problems."""


class ManifestError(CatalogError):
    """A manifest failed signature or revision-chain verification."""


def canonical_bytes(obj: Any) -> bytes:
    """Deterministic JSON encoding used for signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_manifest(key: bytes, manifest: Dict[str, Any]) -> str:
    """Attach an HMAC-SHA256 signature over every manifest field except sig."""
    body = {k: v for k, v in manifest.items() if k != "sig"}
    return hmac.new(key, MANIFEST_DOMAIN + b":" + canonical_bytes(body), hashlib.sha256).hexdigest()


def verify_manifest(key: bytes, manifest: Dict[str, Any]) -> None:
    """Raise :class:`ManifestError` if the signature is missing/wrong."""
    sig = manifest.get("sig")
    if not isinstance(sig, str):
        raise ManifestError("manifest has no signature")
    expected = sign_manifest(key, manifest)
    if not hmac.compare_digest(sig, expected):
        raise ManifestError("catalog manifest signature verification failed")


@dataclass
class SourceRecord:
    """One surviving provenance record for a taught/base sentence."""

    sid: str
    kind: str            # PUBLIC_BASE or GROUP_* (the source class)
    owner: str           # "public-base" or contributor id
    group: str           # group id ("-" for the base corpus)
    visibility: str      # VIS_PUBLIC / VIS_INTERNAL
    occurrences: Dict[str, int] = field(default_factory=dict)  # word -> count in sentence


def _word_occurrences(sentence: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for w in sentence.split(" "):
        out[w] = out.get(w, 0) + 1
    return out


class WordCatalog:
    """The word-library side.

    Parameters
    ----------
    device:
        Shared count model.  A fresh in-memory device is used when omitted;
        pass a ``Device(JsonStore(...))`` for a persistent library.
    key:
        HMAC key used to sign manifests; the number desk holds the same key
        to verify.  Generated at random when omitted (convenience for tests
        and the in-process demo).
    shift_id:
        Identifies the shift whose public pseudonym list this catalog serves.
    clock:
        Zero-arg callable returning epoch seconds (injectable for tests).
    """

    def __init__(
        self,
        device: Optional[Device] = None,
        key: Optional[bytes] = None,
        shift_id: str = "experience-station-shift",
        clock=None,
    ) -> None:
        self.device = device or Device(MemoryStore())
        self.key = key or seal.new_key()
        self.shift_id = shift_id
        if clock is None:
            self._clock = time.time
        elif hasattr(clock, "now"):  # hall.desk.Clock / FakeClock
            self._clock = clock.now
        else:  # plain zero-arg callable
            self._clock = clock
        self._base_sids: List[str] = []
        self._records: List[SourceRecord] = []
        # contributor id -> private token (so removal needs no external call)
        self._tokens: Dict[str, str] = {}
        self._revision = 0
        self._last_sig = ""
        self._last: Optional[Dict[str, Any]] = None
        self.history: List[Dict[str, Any]] = []

    # ------------------------------------------------------------- seeding
    def set_public_base(self, sentences: Iterable[str]) -> int:
        """Replace the public base corpus (always-public source)."""
        sids = [normalize_sentence(s) for s in sentences]
        self.device.set_base(sids)
        self._base_sids = sids
        self._records = [r for r in self._records if r.kind != PUBLIC_BASE]
        for sid in sids:
            self._records.append(
                SourceRecord(
                    sid=sid,
                    kind=PUBLIC_BASE,
                    owner="public-base",
                    group="-",
                    visibility=VIS_PUBLIC,
                    occurrences=_word_occurrences(sid),
                )
            )
        return len(sids)

    def add_public_base(self, sentences: Iterable[str]) -> int:
        """Append sentences to the public base corpus."""
        sids = [normalize_sentence(s) for s in sentences]
        self.device.add_base(sids)
        self._base_sids.extend(sids)
        for sid in sids:
            self._records.append(
                SourceRecord(
                    sid=sid,
                    kind=PUBLIC_BASE,
                    owner="public-base",
                    group="-",
                    visibility=VIS_PUBLIC,
                    occurrences=_word_occurrences(sid),
                )
            )
        return len(sids)

    def teach(
        self,
        contributor: str,
        token: str,
        sentences: Iterable[str],
        visibility: str = VIS_INTERNAL,
        group: str = "familiar-group",
    ) -> int:
        """Teach ``sentences`` on behalf of one group contributor.

        ``visibility`` is a catalog-level publication decision attached to
        these sentences: ``internal`` marks group nicknames (protected from
        public sheets) while ``public`` explicitly publishes the words for
        this shift's pseudonyms.  The counts go through the shared Device so
        contributor exit can be reversed exactly.
        """
        if visibility not in (VIS_PUBLIC, VIS_INTERNAL):
            raise CatalogError("visibility must be 'public' or 'internal'")
        sids = [normalize_sentence(s) for s in sentences]
        added = self.device.learn(token, sids)
        self._tokens[contributor] = token
        for sid in sids:
            # A contributor re-teaching the same sentence is deduped by the
            # device; the provenance record is likewise kept once per
            # (contributor, sentence, visibility).
            if any(
                r.owner == contributor and r.sid == sid and r.visibility == visibility
                for r in self._records
            ):
                continue
            kind = GROUP_PUBLIC if visibility == VIS_PUBLIC else GROUP_INTERNAL
            self._records.append(
                SourceRecord(
                    sid=sid,
                    kind=kind,
                    owner=contributor,
                    group=group,
                    visibility=visibility,
                    occurrences=_word_occurrences(sid),
                )
            )
        return added

    def revoke_publication(self, word: str) -> int:
        """Withdraw every *public* group sentence that uses ``word``.

        The group's own teaching stays in the model and the provenance
        ledger, but its visibility is flipped to ``internal``: the word's
        source is no longer public.  This is the "名额保持而词源不再能公开"
        transition; the returned count is the number of records reclassified.
        """
        moved = 0
        for r in self._records:
            if r.kind == GROUP_PUBLIC and word in r.occurrences:
                r.kind = GROUP_INTERNAL
                r.visibility = VIS_INTERNAL
                moved += 1
        return moved

    def remove_contributor(self, contributor_id_or_token: str) -> str:
        """Remove one contributor's exact contribution (shared words stay).

        Accepts either the catalog contributor id (e.g. ``"ga"``) or that
        contributor's private token.  Wraps ``Device.exit`` with the token
        (the same path as ``baseline_checks/shared.py``) and drops their
        provenance records.  Returns the device's revocation result.
        """
        key = contributor_id_or_token
        token = self._tokens.pop(key, None)
        owner = key
        if token is None:
            # A raw token was supplied instead of the contributor id.
            for cid, tok in list(self._tokens.items()):
                if tok == key:
                    token = self._tokens.pop(cid)
                    owner = cid
                    break
        if token is None:
            # Already removed / unknown to this catalog.
            return "already-removed"
        result = self.device.exit(token)
        self._records = [r for r in self._records if r.owner != owner]
        return result

    # ----------------------------------------------------------- scope view
    def _word_sources(self) -> Dict[str, Dict[str, Any]]:
        """Aggregate surviving provenance records per word."""
        words: Dict[str, Dict[str, Any]] = {}

        def bucket(w: str) -> Dict[str, Any]:
            return words.setdefault(
                w,
                {"public_weight": 0, "internal_weight": 0, "sources": []},
            )

        for r in self._records:
            for w, occ in r.occurrences.items():
                b = bucket(w)
                ref = {
                    "kind": r.kind,
                    "owner": r.owner,
                    "group": r.group,
                    "visibility": r.visibility,
                    "weight": occ,
                }
                b["sources"].append(ref)
                if r.visibility == VIS_PUBLIC:
                    b["public_weight"] += occ
                else:
                    b["internal_weight"] += occ
        return words

    def _classify(self) -> Tuple[List[Dict[str, Any]], List[str], Dict[str, Dict[str, Any]]]:
        """Return (ranked public candidates, protected internal words, info)."""
        info = self._word_sources()
        candidates: List[Dict[str, Any]] = []
        internal_only: List[str] = []
        for w, b in info.items():
            has_public = b["public_weight"] > 0
            if has_public:
                # Content-derived ranking: public usage weight desc, word asc.
                # Owner ids never enter the ordering.
                candidates.append(
                    {
                        "word": w,
                        "public": True,
                        "public_weight": b["public_weight"],
                        "internal_weight": b["internal_weight"],
                        "scope": GROUP_PUBLIC
                        if any(s["kind"] == GROUP_PUBLIC for s in b["sources"])
                        and not any(s["kind"] == PUBLIC_BASE for s in b["sources"])
                        else (
                            PUBLIC_BASE
                            if any(s["kind"] == PUBLIC_BASE for s in b["sources"])
                            and not any(s["kind"] == GROUP_PUBLIC for s in b["sources"])
                            else "mixed-public"
                        ),
                        "sources": sorted(
                            b["sources"],
                            key=lambda s: (s["kind"], s["owner"], s["sid"] if "sid" in s else ""),
                        ),
                    }
                )
            else:
                internal_only.append(w)
        candidates.sort(key=lambda c: (-c["public_weight"], c["word"]))
        for rank, c in enumerate(candidates):
            c["rank"] = rank
        internal_only.sort()
        return candidates, internal_only, info

    # ------------------------------------------------------------- manifests
    @property
    def latest(self) -> Optional[Dict[str, Any]]:
        return self._last

    def public_words(self) -> List[str]:
        if self._last is None:
            raise CatalogError("no manifest published yet")
        return list(self._last["visitor_words"])

    def internal_words(self) -> List[str]:
        if self._last is None:
            raise CatalogError("no manifest published yet")
        return list(self._last["internal_words"])

    def _diff(
        self,
        prev_public: Set[str],
        prev_internal: Set[str],
        prev_source_index: Dict[str, str],
        candidates: List[Dict[str, Any]],
        internal_only: List[str],
    ) -> List[Dict[str, Any]]:
        new_public = {c["word"] for c in candidates}
        new_internal = set(internal_only)
        changes: List[Dict[str, Any]] = []
        for w in sorted(new_public - prev_public):
            changes.append(
                {
                    "op": "added",
                    "word": w,
                    "from": "internal-only" if w in prev_internal else "absent",
                    "to": "public",
                }
            )
        for w in sorted(prev_public - new_public):
            changes.append(
                {
                    "op": "removed",
                    "word": w,
                    "from": "public",
                    "to": "group-internal" if w in new_internal else "absent",
                    "reason": "public source withdrawn",
                }
            )
        # Provenance/scope edits for words that stay public (e.g. a
        # contributor exit changing the source mix).
        new_index = {c["word"]: self._source_fingerprint(c) for c in candidates}
        for w in sorted(new_public & prev_public):
            if prev_source_index.get(w) != new_index.get(w):
                changes.append(
                    {
                        "op": "updated",
                        "word": w,
                        "from": prev_source_index.get(w),
                        "to": new_index.get(w),
                        "reason": "source mix changed",
                    }
                )
        for w in sorted(new_internal - prev_internal):
            if w not in prev_public:
                changes.append({"op": "protected-internal", "word": w, "to": "group-internal"})
        return changes

    @staticmethod
    def _source_fingerprint(candidate: Dict[str, Any]) -> str:
        return "|".join(
            "%s:%s:%s:%d" % (s["kind"], s["owner"], s["visibility"], s["weight"])
            for s in candidate["sources"]
        )

    def publish(self, reason: str = "catalog-update") -> Dict[str, Any]:
        """Build, sign and store the next revision manifest."""
        candidates, internal_only, _info = self._classify()
        prev = self._last
        prev_public = set(prev["visitor_words"]) if prev else set()
        prev_internal = set(prev["internal_words"]) if prev else set()
        prev_index = (
            {c["word"]: self._source_fingerprint(c) for c in prev["candidates"]} if prev else {}
        )
        changes = self._diff(prev_public, prev_internal, prev_index, candidates, internal_only)
        self._revision += 1
        manifest: Dict[str, Any] = {
            "v": 1,
            "shift_id": self.shift_id,
            "revision": self._revision,
            "prev_revision": self._revision - 1,
            "prev_sig": self._last_sig,
            "issued_at": self._clock(),
            "reason": reason,
            "candidates": candidates,
            "visitor_words": [c["word"] for c in candidates],
            "internal_words": internal_only,
            "changes": changes,
        }
        manifest["sig"] = sign_manifest(self.key, manifest)
        self._last_sig = manifest["sig"]
        self._last = manifest
        self.history.append(manifest)
        return manifest

    def verify(self, manifest: Dict[str, Any]) -> None:
        """Verify a manifest with this catalog's key."""
        verify_manifest(self.key, manifest)

    # ------------------------------------------------- per-user exclusions
    def add_user_exclusion(self, user: str, word: str) -> None:
        """Add a personal excluded word (post-filter; model untouched)."""
        self.device.set_current_user(user)
        self.device.local_disable(word)

    def remove_user_exclusion(self, user: str, word: str) -> None:
        self.device.set_current_user(user)
        self.device.local_enable(word)

    def user_exclusions(self, user: str) -> Set[str]:
        return self.device.local_disabled_for(user)

    def visitor_sheet(self, user: Optional[str] = None) -> List[str]:
        """The visitor-facing leaderboard: ranked public words minus the
        named user's own exclusion list.  The master manifest is never
        modified by exclusions."""
        words = list(self.public_words())
        if user:
            banned = self.user_exclusions(user)
            words = [w for w in words if w not in banned]
        return words

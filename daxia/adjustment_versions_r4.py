"""R4 P1 independent review prototype: immutable adjusted-series staging.

No production import, provider fetch, scanner, strategy or adjustment calculation.
Only creates a new named staging DB. Never opens a supplied existing DB.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z", re.ASCII)


class StagingError(ValueError):
    """Invalid, incomplete, conflicting or unavailable staging revision."""


def _text(value, field):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise StagingError(f"{field}: explicit nonempty text required")
    return value


def _day(value):
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise StagingError("date must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise StagingError("invalid calendar date") from exc


def _utc(value):
    if (not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value)
            or value.endswith("-00:00")):
        raise StagingError("explicit unambiguous timezone-aware timestamp with seconds required")
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except ValueError as exc:
        raise StagingError("explicit timezone-aware timestamp required") from exc


def _digest(payload):
    if not isinstance(payload, bytes) or not payload:
        raise StagingError("nonempty original payload bytes required")
    return hashlib.sha256(payload).hexdigest()


def _check_digest(payload, claimed):
    if not isinstance(claimed, str) or not _SHA256.fullmatch(claimed):
        raise StagingError("explicit lowercase SHA256 required")
    if _digest(payload) != claimed:
        raise StagingError("original payload SHA256 mismatch")


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class RevisionKey:
    market: str
    symbol: str
    source: str
    adjustment: str
    version: str

    def validate(self):
        for field, value in asdict(self).items():
            _text(value, field)
        if self.adjustment not in {"qfq", "hfq", "none"}:
            raise StagingError("explicit adjustment must be qfq, hfq or none")
        if self.market not in {"CN", "US"}:
            raise StagingError("unsupported market in review prototype")
        if self.market == "CN" and not re.fullmatch(r"[0-9]{6}", self.symbol):
            raise StagingError("CN six-digit code required; never guess/pad")
        # Reject aliasing, not validate external exchange identity: pending Data AI.
        return _json(asdict(self))


@dataclass(frozen=True)
class StagedBar:
    key: RevisionKey
    date: str
    open: str
    high: str
    low: str
    close: str
    source_payload: bytes
    source_sha256: str

    def validate(self):
        self.key.validate()
        _day(self.date)
        _check_digest(self.source_payload, self.source_sha256)
        prices = []
        for raw in (self.open, self.high, self.low, self.close):
            # Exact decimal strings, not binary-float or implicit conversion.
            if not isinstance(raw, str) or raw.strip() != raw:
                raise StagingError("OHLC must be explicit decimal text")
            try:
                number = Decimal(raw)
            except InvalidOperation as exc:
                raise StagingError("invalid decimal price") from exc
            if not number.is_finite():
                raise StagingError("nonfinite price")
            prices.append(number)
        o, h, l, c = prices
        # Do not infer valid adjusted numeric sign here: Data AI must decide
        # valid qfq domains (some historical adjustments may be negative).
        if h != max(prices) or l != min(prices):
            raise StagingError("inconsistent OHLC bounds")
        return dict(key=asdict(self.key), date=self.date, open=self.open, high=self.high, low=self.low,
                    close=self.close, source_sha256=self.source_sha256)


@dataclass(frozen=True)
class RevisionManifest:
    key: RevisionKey
    basis_date: str
    basis_description: str
    available_asof: str | None
    captured_at: str
    provenance: str
    evidence_kind: str  # SYNTHETIC_REVIEW or EXTERNAL_UNVERIFIED
    expected_dates: tuple[str, ...]  # externally declared scope, no inferred holidays
    expected_manifest_sha256: str
    source_payload: bytes
    source_sha256: str
    factor_payload: bytes | None  # only provider evidence, never calculated here
    factor_sha256: str | None
    # Publication evidence is distinct from effective date and corporate action
    # data. No assertion of provider timing is independently verified here.
    publication_evidence_kind: str
    source_first_published_at: str | None
    revision_published_at: str | None
    availability_evidence_payload: bytes | None
    availability_evidence_sha256: str | None

    def canonical_metadata(self):
        self.key.validate()
        basis = _day(self.basis_date)
        captured = _utc(self.captured_at)
        if basis > captured.date():
            raise StagingError("basis/capture timestamps inconsistent")
        publication_kind = self.publication_evidence_kind
        if publication_kind not in {
            "UNKNOWN_ARCHIVE_ONLY", "CORPORATE_ACTION_DATE_ONLY",
            "PROVIDER_TIMESTAMP_UNVERIFIED", "SYNTHETIC_TIMELINE_TEST",
        }:
            raise StagingError("unknown/unapproved publication evidence kind")
        first = revision = available = None
        if publication_kind in {"UNKNOWN_ARCHIVE_ONLY", "CORPORATE_ACTION_DATE_ONLY"}:
            if any(value is not None for value in (self.source_first_published_at,
                                                   self.revision_published_at,
                                                   self.available_asof)):
                raise StagingError("date-only or missing publication cannot claim availability")
            if publication_kind == "CORPORATE_ACTION_DATE_ONLY":
                _check_digest(self.availability_evidence_payload,
                              self.availability_evidence_sha256)
            elif (self.availability_evidence_payload is not None or
                  self.availability_evidence_sha256 is not None):
                raise StagingError("unknown publication cannot claim evidence")
        else:
            first = _utc(self.source_first_published_at)
            revision = _utc(self.revision_published_at)
            available = _utc(self.available_asof)
            if not (basis <= revision.date() and first <= revision <= available <= captured):
                raise StagingError("basis/publication/availability/capture timestamps inconsistent")
            _check_digest(self.availability_evidence_payload,
                          self.availability_evidence_sha256)
            if ((publication_kind == "SYNTHETIC_TIMELINE_TEST") !=
                    (self.evidence_kind == "SYNTHETIC_REVIEW")):
                raise StagingError("synthetic timeline must not masquerade as external evidence")
        _text(self.basis_description, "basis_description")
        _text(self.provenance, "provenance")
        if self.evidence_kind not in {"SYNTHETIC_REVIEW", "EXTERNAL_UNVERIFIED"}:
            raise StagingError("explicit evidence kind required; no verified marker")
        if (not isinstance(self.expected_dates, tuple) or not self.expected_dates or
                tuple(sorted(set(self.expected_dates))) != self.expected_dates):
            raise StagingError("complete expected_dates must be sorted and unique")
        if any(_day(day) > basis for day in self.expected_dates):
            raise StagingError("date exceeds declared basis date")
        _check_digest(self.source_payload, self.source_sha256)
        if self.key.adjustment in {"qfq", "hfq"}:
            _check_digest(self.factor_payload, self.factor_sha256)
        elif self.factor_payload is not None or self.factor_sha256 is not None:
            raise StagingError("none adjustment has no factor payload")
        return {
            "key": asdict(self.key), "basis_date": self.basis_date,
            "basis_description": self.basis_description,
            "available_asof": available.isoformat() if available is not None else None,
            "captured_at": captured.isoformat(),
            "publication_evidence_kind": publication_kind,
            "source_first_published_at": first.isoformat() if first is not None else None,
            "revision_published_at": revision.isoformat() if revision is not None else None,
            "availability_evidence_sha256": self.availability_evidence_sha256,
            "provenance": self.provenance, "evidence_kind": self.evidence_kind,
            "expected_dates": list(self.expected_dates), "source_sha256": self.source_sha256,
            "factor_sha256": self.factor_sha256,
        }


def candidate_manifest_sha256(manifest: RevisionManifest, bars: list[StagedBar]):
    """Compute deterministic digest to compare with a separately declared manifest.

    This detects byte/metadata changes; does not prove source/identity authenticity.
    """
    metadata = manifest.canonical_metadata()
    if any(bar.key != manifest.key for bar in bars):
        raise StagingError("mixed provider, security, adjustment or revision keys")
    rows = [bar.validate() for bar in bars]
    if sorted(row["date"] for row in rows) != list(manifest.expected_dates):
        raise StagingError("incomplete/extra/duplicate bar date against declared scope")
    canonical = _json({"metadata": metadata, "rows": sorted(rows, key=lambda r: r["date"])})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SCHEMA = """
CREATE TABLE r4_migration_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO r4_migration_metadata VALUES ('scope','AUDIT_ONLY'),
 ('external_identity_status','PENDING_DATA_AI_VALIDATION'),
 ('purpose','R4_ADJUSTMENT_VERSION_STAGING_ONLY');
CREATE TABLE staged_revisions (
 key_json TEXT PRIMARY KEY, manifest_sha256 TEXT NOT NULL,
 metadata_json TEXT NOT NULL, source_payload BLOB NOT NULL, factor_payload BLOB,
 availability_evidence_payload BLOB
);
CREATE TABLE staged_bars (
 key_json TEXT NOT NULL, bar_date TEXT NOT NULL, bar_json TEXT NOT NULL,
 source_payload BLOB NOT NULL, PRIMARY KEY(key_json,bar_date),
 FOREIGN KEY(key_json) REFERENCES staged_revisions(key_json) DEFERRABLE INITIALLY DEFERRED
);
CREATE TRIGGER sealed_series_no_append BEFORE INSERT ON staged_bars
 WHEN EXISTS(SELECT 1 FROM staged_revisions WHERE key_json=NEW.key_json)
 BEGIN SELECT RAISE(ABORT,'immutable sealed revision'); END;
CREATE TRIGGER immutable_revisions_replace BEFORE INSERT ON staged_revisions
 WHEN EXISTS(SELECT 1 FROM staged_revisions WHERE key_json=NEW.key_json)
 BEGIN SELECT RAISE(ABORT,'immutable sealed revision'); END;
CREATE TRIGGER immutable_revisions_update BEFORE UPDATE ON staged_revisions
 BEGIN SELECT RAISE(ABORT,'immutable sealed revision'); END;
CREATE TRIGGER immutable_revisions_delete BEFORE DELETE ON staged_revisions
 BEGIN SELECT RAISE(ABORT,'immutable sealed revision'); END;
CREATE TRIGGER immutable_bars_update BEFORE UPDATE ON staged_bars
 BEGIN SELECT RAISE(ABORT,'immutable sealed bar'); END;
CREATE TRIGGER immutable_bars_delete BEFORE DELETE ON staged_bars
 BEGIN SELECT RAISE(ABORT,'immutable sealed bar'); END;
CREATE TRIGGER immutable_stage_marker_insert BEFORE INSERT ON r4_migration_metadata
 BEGIN SELECT RAISE(ABORT,'immutable staging marker'); END;
CREATE TRIGGER immutable_stage_marker_update BEFORE UPDATE ON r4_migration_metadata
 BEGIN SELECT RAISE(ABORT,'immutable staging marker'); END;
CREATE TRIGGER immutable_stage_marker_delete BEFORE DELETE ON r4_migration_metadata
 BEGIN SELECT RAISE(ABORT,'immutable staging marker'); END;
"""


class AdjustmentStage:
    """Create a new, detached staging file. Exact revision reads, never latest.

    An existing file, even this prototype's file, is not opened. That deliberate
    safety boundary leaves approved read-only reopening to a later design.
    """

    def __init__(self, path: str | Path):
        path = Path(path)
        if not path.name.endswith(".adjustment-stage.sqlite3"):
            raise StagingError("explicit .adjustment-stage.sqlite3 staging filename required")
        # Refuse obvious legacy/migration/runtime directories, without opening
        # any sibling DB. The caller must still provide a fresh detached folder.
        for reserved_name in ("market_data.sqlite3", "observation_pool.sqlite3",
                              "alerts.sqlite3", "migration_ledger.sqlite3"):
            if os.path.lexists(path.parent / reserved_name):
                raise StagingError("legacy/audit/runtime sibling detected; detached folder required")
        # Exclusive create, including refusal of existing path/symlink.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        self._conn = sqlite3.connect(path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def add_revision(self, manifest: RevisionManifest, bars: list[StagedBar]):
        """Validate whole declared scope before one atomic insert.

        A repeated identical manifest is a no-op; same key with any changed
        manifest is rejected. To update prices/provider/basis create a new revision.
        """
        digest = candidate_manifest_sha256(manifest, bars)
        if digest != manifest.expected_manifest_sha256:
            raise StagingError("manifest SHA256 mismatch")
        key_json = manifest.key.validate()
        metadata = _json(manifest.canonical_metadata())
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self._conn.execute(
                "SELECT manifest_sha256 FROM staged_revisions WHERE key_json=?", (key_json,)
            ).fetchone()
            if existing is not None:
                if existing[0] == digest:
                    return "UNCHANGED"
                raise StagingError("same revision key conflict: preserve old and assign distinct version")
            # Deferred FK + seal trigger: append all bars, then seal parent.
            self._conn.executemany(
                "INSERT INTO staged_bars VALUES(?,?,?,?)",
                [(key_json, b.date, _json(b.validate()), b.source_payload) for b in bars]
            )
            self._conn.execute("INSERT INTO staged_revisions VALUES(?,?,?,?,?,?)",
                               (key_json, digest, metadata, manifest.source_payload,
                                manifest.factor_payload, manifest.availability_evidence_payload))
        return "INSERTED"

    def read_archive_revision(self, key: RevisionKey):
        """Read exactly one immutable staging archive for review, not signals."""
        key_json = key.validate()
        row = self._conn.execute(
            "SELECT manifest_sha256,metadata_json,source_payload,factor_payload,availability_evidence_payload "
            "FROM staged_revisions WHERE key_json=?", (key_json,)).fetchone()
        if row is None:
            raise StagingError("exact revision required; not found")
        digest, metadata_json, payload, factor, availability_evidence = row
        metadata = json.loads(metadata_json)
        entries = self._conn.execute(
            "SELECT bar_json,source_payload FROM staged_bars WHERE key_json=? ORDER BY bar_date",
            (key_json,)).fetchall()
        rows = []
        for bar_json, raw in entries:
            item = json.loads(bar_json)
            item["key"] = RevisionKey(**item["key"])
            rows.append(StagedBar(source_payload=raw, **item))
        manifest = RevisionManifest(
            key=key, **{k: metadata[k] for k in (
                "basis_date", "basis_description", "available_asof", "captured_at",
                "provenance", "evidence_kind", "source_sha256", "factor_sha256",
                "publication_evidence_kind", "source_first_published_at",
                "revision_published_at", "availability_evidence_sha256")},
            expected_dates=tuple(metadata["expected_dates"]),
            expected_manifest_sha256=digest, source_payload=payload, factor_payload=factor,
            availability_evidence_payload=availability_evidence
        )
        if candidate_manifest_sha256(manifest, rows) != digest:
            raise StagingError("stored revision manifest integrity failure")
        return manifest, tuple(rows)

    def read_revision(self, key: RevisionKey, *, decision_at: str,
                      allow_synthetic_timeline: bool = False):
        """Independent timing-gate simulation; no external PIT source is approved.

        Archive/date-only/provider-unverified evidence is never PIT eligible.
        Synthetic timing is opt-in, and can only be used in the review fixtures.
        """
        manifest, rows = self.read_archive_revision(key)
        decision = _utc(decision_at)
        if (manifest.publication_evidence_kind != "SYNTHETIC_TIMELINE_TEST"
                or allow_synthetic_timeline is not True):
            raise StagingError("NO_VERIFIED_PROVIDER_PUBLICATION; archive review only")
        if any(decision < _utc(t) for t in (
            manifest.source_first_published_at, manifest.revision_published_at,
            manifest.available_asof, manifest.captured_at,
        )):
            raise StagingError("revision unavailable at decision timestamp")
        return manifest, rows

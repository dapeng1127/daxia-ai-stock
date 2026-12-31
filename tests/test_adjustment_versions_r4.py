"""Standalone synthetic engineering tests; no external provider or runtime DB."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from daxia.adjustment_versions_r4 import (
    AdjustmentStage, RevisionKey, RevisionManifest, StagedBar, StagingError,
    candidate_manifest_sha256,
)
from daxia.symbol_identity import is_audit_only


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def fixture(source, adjustment, version, close_prices=("10", "11"), *,
            capture="2026-12-30T07:02:00+00:00", basis="2026-12-30"):
    key = RevisionKey("CN", "000001", source, adjustment, version)
    rows = []
    for day, price in zip(("2026-12-29", "2026-12-30"), close_prices):
        payload = json.dumps({"fixture": True, "date": day, "close": price,
                              "source": source, "adjustment": adjustment,
                              "version": version}).encode()
        rows.append(StagedBar(key, day, price, price, price, price, payload, sha(payload)))
    payload = b"SYNTHETIC SERIES\n" + b"\n".join(x.source_payload for x in rows)
    factor = None if adjustment == "none" else b"SYNTHETIC factor evidence only"
    m = RevisionManifest(key, basis, "SYNTHETIC declared source basis",
                         "2026-12-30T07:01:00+00:00", capture,
                         "SYNTHETIC; no actual quote or factor", "SYNTHETIC_REVIEW",
                         ("2026-12-29", "2026-12-30"), "", payload, sha(payload),
                         factor, sha(factor) if factor else None,
                         "SYNTHETIC_TIMELINE_TEST", "2026-12-30T06:45:00+00:00",
                         "2026-12-30T06:59:00+00:00" if version == "v1" else
                         "2026-12-30T07:00:00+00:00",
                         b"SYNTHETIC availability evidence, no real publication",
                         sha(b"SYNTHETIC availability evidence, no real publication"))
    return replace(m, expected_manifest_sha256=candidate_manifest_sha256(m, rows)), rows


def corporate_action_fixtures(facts_path=None):
    info = json.loads((facts_path or Path(__file__).with_name("fixtures") /
                       "r4_corporate_action_facts.json").read_text(encoding="utf-8"))
    assert info["fact_extract_sha_is_not_original_document_sha"]
    cases = info["events"]
    assert len(cases) == 3
    assert cases[0]["cash_cny_per_10_pre_tax"] == "6.5280"
    assert cases[1]["capitalization_transfer_per_10"] == "8"
    assert cases[1]["cash_cny_per_10_pre_tax"] == "25.20"
    assert cases[2]["split_ratio"] == "10:1"
    for event in cases:
        assert event["provider_first_published_at"] is None
        assert event["provider_revision_published_at"] is None
        date_1 = event["record_date"]
        date_2 = event.get("ex_date") or event["first_split_adjusted_trading_date"]
        assert event["announcement_date"] < date_1 < date_2
        news_extract = json.dumps(event, sort_keys=True, ensure_ascii=False).encode()
        for adjustment, values in (("qfq", ("10.1", "11.1")), ("hfq", ("20.2", "22.2")),
                                   ("none", ("30.3", "33.3"))):
            key = RevisionKey(event["market"], event["symbol"],
                              "SYNTHETIC_NOT_PROVIDER_QUOTES", adjustment, event["case"])
            bars = []
            for day, price in zip((date_1, date_2), values):
                raw = json.dumps({"synthetic": True, "event": event["case"], "date": day,
                                  "price": price, "adjustment": adjustment}).encode()
                bars.append(StagedBar(key, day, price, price, price, price, raw, sha(raw)))
            series = b"SYNTHETIC arbitrary fixture not actual OHLC or adjustment calculation " + b" ".join(b.source_payload for b in bars)
            factor = None if adjustment == "none" else b"SYNTHETIC arbitrary factor artifact; not a real factor"
            m = RevisionManifest(key, date_2, "Synthetic scope around actual corporate action",
                                 None, "2026-12-30T00:00:00Z",
                                 "Actual action fact extract with independent SYNTHETIC prices and capture clock",
                                 "SYNTHETIC_REVIEW", (date_1, date_2), "", series, sha(series),
                                 factor, sha(factor) if factor else None,
                                 "CORPORATE_ACTION_DATE_ONLY", None, None,
                                 news_extract, sha(news_extract))
            m = replace(m, expected_manifest_sha256=candidate_manifest_sha256(m, bars))
            yield event, m, bars


class TestAdjustmentStaging(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "independent.adjustment-stage.sqlite3"
        self.stage = AdjustmentStage(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.stage.close)
        self.m, self.rows = fixture("Eastmoney_fixture", "qfq", "v1")
        self.decision_at = "2026-12-31T00:00:00+00:00"

    def test_all_modes_sources_and_versions_separate(self):
        examples = [
            (self.m, self.rows),
            fixture("Eastmoney_fixture", "hfq", "v1", ("20", "22")),
            fixture("Eastmoney_fixture", "none", "v1", ("15", "16")),
            fixture("Sina_fixture", "qfq", "v1", ("10.1", "11.1")),
            fixture("Eastmoney_fixture", "qfq", "v2", ("10.2", "11.2"),
                    capture="2026-12-30T09:01:00+00:00"),
        ]
        for m, rows in examples:
            self.assertEqual(self.stage.add_revision(m, rows), "INSERTED")
        for m, rows in examples:
            stored, actual = self.stage.read_revision(m.key, decision_at=self.decision_at, allow_synthetic_timeline=True)
            self.assertEqual(actual, tuple(rows))
            self.assertEqual(stored.expected_manifest_sha256, m.expected_manifest_sha256)
            self.assertEqual(stored.source_payload, m.source_payload)
            self.assertEqual(stored.factor_payload, m.factor_payload)
        with self.assertRaises(StagingError):
            self.stage.read_revision(replace(self.m.key, version="latest"),
                                     decision_at=self.decision_at, allow_synthetic_timeline=True)

    def test_idempotent_same_hash_conflicting_version_rejected(self):
        self.assertEqual(self.stage.add_revision(self.m, self.rows), "INSERTED")
        self.assertEqual(self.stage.add_revision(self.m, list(reversed(self.rows))), "UNCHANGED")
        revised, revised_rows = fixture("Eastmoney_fixture", "qfq", "v1", ("9", "10"))
        with self.assertRaisesRegex(StagingError, "same revision key conflict"):
            self.stage.add_revision(revised, revised_rows)
        _, rows = self.stage.read_revision(self.m.key, decision_at=self.decision_at, allow_synthetic_timeline=True)
        self.assertEqual(rows, tuple(self.rows))

    def test_complete_scope_and_hash_mandatory(self):
        for bad in (self.rows[:1], self.rows + self.rows[:1], self.rows + [
            replace(self.rows[0], date="2026-12-28")]):
            with self.assertRaisesRegex(StagingError, "declared scope"):
                self.stage.add_revision(self.m, bad)
        with self.assertRaisesRegex(StagingError, "manifest SHA256"):
            self.stage.add_revision(replace(self.m, expected_manifest_sha256="0"*64), self.rows)
        with self.assertRaisesRegex(StagingError, "SHA256 mismatch"):
            self.stage.add_revision(self.m, [replace(self.rows[0], source_payload=b"tampered"), self.rows[1]])
        with self.assertRaises(StagingError):
            self.stage.read_revision(self.m.key, decision_at=self.decision_at, allow_synthetic_timeline=True)
        self.assertEqual(self.stage.add_revision(self.m, self.rows), "INSERTED")

    def test_mixed_provider_mode_or_version_rejected(self):
        for key in (replace(self.m.key, source="Sina_fixture"),
                    replace(self.m.key, adjustment="hfq"),
                    replace(self.m.key, version="v2"),
                    replace(self.m.key, symbol="000002")):
            with self.assertRaisesRegex(StagingError, "mixed"):
                self.stage.add_revision(self.m, [replace(self.rows[0], key=key), self.rows[1]])

    def test_invalid_basis_asof_evidence_rejected(self):
        cases = [
            replace(self.m, basis_date="2026-12-29"),
            replace(self.m, basis_date="2027-01-01"),
            replace(self.m, available_asof="2026-12-30T07:01:00"),
            replace(self.m, captured_at="2026-12-30T07:00:00+00:00"),
            replace(self.m, source_sha256="0"*64),
            replace(self.m, factor_payload=None),
            replace(self.m, evidence_kind="VERIFIED"),
            replace(self.m, basis_description=""),
        ]
        for m in cases:
            with self.assertRaises(StagingError):
                self.stage.add_revision(m, self.rows)
        none, none_rows = fixture("Sina_fixture", "none", "v1")
        with self.assertRaisesRegex(StagingError, "no factor"):
            self.stage.add_revision(replace(none, factor_payload=b"factor"), none_rows)

    def test_availability_prevents_late_capture(self):
        self.stage.add_revision(self.m, self.rows)
        for t in ("2026-12-30T07:00:59+00:00", "2026-12-30T07:01:30+00:00", "2026-12-30T07:02:00"):
            with self.assertRaises(StagingError):
                self.stage.read_revision(self.m.key, decision_at=t, allow_synthetic_timeline=True)
        self.stage.read_revision(self.m.key, decision_at="2026-12-30T15:02:00+08:00", allow_synthetic_timeline=True)

    def test_finite_bounds_and_exact_decimal_text(self):
        for bar in (replace(self.rows[0], close="NaN"), replace(self.rows[0], close="Infinity"),
                    replace(self.rows[0], close=10.0), replace(self.rows[0], high="9")):
            with self.assertRaises(StagingError):
                self.stage.add_revision(self.m, [bar, self.rows[1]])

    def test_failed_transaction_rolls_back(self):
        # Inject failure on the second bar after the first insert, using only isolated
        # test staging connection. No production or source database is opened.
        c = self.stage._conn
        c.execute("CREATE TRIGGER fail_midway BEFORE INSERT ON staged_bars "
                  "WHEN NEW.bar_date='2026-12-30' "
                  "BEGIN SELECT RAISE(ABORT,'injected atomicity failure'); END;")
        c.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.stage.add_revision(self.m, self.rows)
        self.assertEqual(c.execute("SELECT count(*) FROM staged_bars").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM staged_revisions").fetchone()[0], 0)
        c.execute("DROP TRIGGER fail_midway")
        self.assertEqual(self.stage.add_revision(self.m, self.rows), "INSERTED")

    def test_sealed_records_cannot_mutate_and_marker_fail_closed(self):
        self.stage.add_revision(self.m, self.rows)
        c = self.stage._conn
        self.assertTrue(is_audit_only(c))
        for statement in (
            "UPDATE staged_revisions SET manifest_sha256='new'",
            "DELETE FROM staged_revisions",
            "UPDATE staged_bars SET bar_json='new'",
            "DELETE FROM staged_bars",
            "INSERT OR REPLACE INTO staged_revisions SELECT * FROM staged_revisions",
            "INSERT OR REPLACE INTO staged_bars SELECT * FROM staged_bars",
            "INSERT INTO staged_bars SELECT key_json,'2026-12-28',bar_json,source_payload FROM staged_bars LIMIT 1",
            "INSERT OR REPLACE INTO r4_migration_metadata VALUES('scope','OPERATIONAL')",
        ):
            with self.assertRaises(sqlite3.IntegrityError), c:
                c.execute(statement)
        _, stored = self.stage.read_revision(self.m.key, decision_at=self.decision_at, allow_synthetic_timeline=True)
        self.assertEqual(stored, tuple(self.rows))

    def test_publication_missing_and_corporate_action_date_only_archive(self):
        for kind, evidence in [("UNKNOWN_ARCHIVE_ONLY", None),
                               ("CORPORATE_ACTION_DATE_ONLY", b"date-only action extract")]:
            m = replace(self.m, key=replace(self.m.key, version=kind),
                        publication_evidence_kind=kind, source_first_published_at=None,
                        revision_published_at=None, available_asof=None,
                        availability_evidence_payload=evidence,
                        availability_evidence_sha256=sha(evidence) if evidence else None)
            rows = [replace(row, key=m.key) for row in self.rows]
            m = replace(m, expected_manifest_sha256=candidate_manifest_sha256(m, rows))
            self.assertEqual(self.stage.add_revision(m, rows), "INSERTED")
            archive, _ = self.stage.read_archive_revision(m.key)
            self.assertIsNone(archive.revision_published_at)
            self.assertIsNone(archive.available_asof)
            with self.assertRaisesRegex(StagingError, "NO_VERIFIED_PROVIDER_PUBLICATION"):
                self.stage.read_revision(m.key, decision_at=self.decision_at,
                                         allow_synthetic_timeline=True)
            with self.assertRaisesRegex(StagingError, "date-only or missing"):
                candidate_manifest_sha256(replace(m, revision_published_at="2026-12-30T00:00Z"), rows)

    def test_provider_timestamp_claim_unverified_archive_only(self):
        # Deliberately synthetic metadata claim, not actual provider proof.
        m = replace(self.m, evidence_kind="EXTERNAL_UNVERIFIED",
                    publication_evidence_kind="PROVIDER_TIMESTAMP_UNVERIFIED")
        m = replace(m, expected_manifest_sha256=candidate_manifest_sha256(m, self.rows))
        self.assertEqual(self.stage.add_revision(m, self.rows), "INSERTED")
        self.stage.read_archive_revision(m.key)
        with self.assertRaisesRegex(StagingError, "NO_VERIFIED_PROVIDER_PUBLICATION"):
            self.stage.read_revision(m.key, decision_at=self.decision_at,
                                     allow_synthetic_timeline=True)

    def test_publication_order_precision_and_no_fake_verified_marker(self):
        cases = [
            replace(self.m, revision_published_at="2026-12-30"), # timezone/clock absent
            replace(self.m, revision_published_at=None),
            replace(self.m, revision_published_at="2026-12-30T06:59Z"),
            replace(self.m, revision_published_at="2026-12-30T06:59:00-00:00"),
            replace(self.m, source_first_published_at="2026-12-30T07:00:00Z"),
            replace(self.m, revision_published_at="2026-12-30T07:02:00Z"),
            replace(self.m, availability_evidence_payload=b"tampered"),
            replace(self.m, availability_evidence_sha256=None),
            replace(self.m, publication_evidence_kind="PROVIDER_PUBLICATION_VERIFIED"),
            replace(self.m, evidence_kind="EXTERNAL_UNVERIFIED"),
        ]
        for case in cases:
            with self.assertRaises(StagingError):
                candidate_manifest_sha256(case, self.rows)

    def test_synthetic_timeline_must_be_opt_in_and_late_revision_gated(self):
        self.stage.add_revision(self.m, self.rows)
        with self.assertRaisesRegex(StagingError, "archive review only"):
            self.stage.read_revision(self.m.key, decision_at=self.decision_at)
        for when in ("2026-12-30T06:00:00Z", "2026-12-30T06:58:59Z",
                     "2026-12-30T07:01:30Z"):
            with self.assertRaisesRegex(StagingError, "unavailable"):
                self.stage.read_revision(self.m.key, decision_at=when,
                                         allow_synthetic_timeline=True)
        self.stage.read_revision(self.m.key, decision_at="2026-12-30T07:02:00Z",
                                 allow_synthetic_timeline=True)
        revised, rows = fixture("Eastmoney_fixture", "qfq", "v2", ("8", "9"),
                                capture="2026-12-30T10:00:00Z")
        revised = replace(revised, revision_published_at="2026-12-30T09:00:00Z",
                          available_asof="2026-12-30T09:01:00Z")
        revised = replace(revised, expected_manifest_sha256=candidate_manifest_sha256(revised, rows))
        self.stage.add_revision(revised, rows)
        self.stage.read_revision(self.m.key, decision_at="2026-12-30T08:00:00Z",
                                 allow_synthetic_timeline=True)
        with self.assertRaises(StagingError):
            self.stage.read_revision(revised.key, decision_at="2026-12-30T08:00:00Z",
                                     allow_synthetic_timeline=True)

    def test_actual_action_metadata_never_confers_provider_publication(self):
        count = 0
        for event, m, rows in corporate_action_fixtures():
            self.stage.add_revision(m, rows)
            archive, stored = self.stage.read_archive_revision(m.key)
            self.assertEqual(stored, tuple(rows))
            self.assertEqual(json.loads(archive.availability_evidence_payload), event)
            self.assertIsNone(archive.revision_published_at)
            with self.assertRaisesRegex(StagingError, "NO_VERIFIED_PROVIDER_PUBLICATION"):
                self.stage.read_revision(m.key, decision_at=self.decision_at,
                                         allow_synthetic_timeline=True)
            count += 1
        self.assertEqual(count, 9)
        self.assertEqual(self.stage._conn.execute("SELECT count(*) FROM staged_bars").fetchone()[0], 18)

    def test_never_open_existing_path(self):
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            AdjustmentStage(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        marker = Path(self.tmp.name) / "legacy.sqlite3"
        marker.write_bytes(b"not a DB; do not open")
        with self.assertRaises(StagingError):
            AdjustmentStage(marker)
        self.assertEqual(marker.read_bytes(), b"not a DB; do not open")
        separate = Path(self.tmp.name) / "legacy-directory"
        separate.mkdir()
        sibling = separate / "market_data.sqlite3"
        sibling.write_bytes(b"synthetic runtime sibling marker")
        with self.assertRaisesRegex(StagingError, "detached folder required"):
            AdjustmentStage(separate / "new.adjustment-stage.sqlite3")
        self.assertEqual(sibling.read_bytes(), b"synthetic runtime sibling marker")
        self.assertFalse((separate / "new.adjustment-stage.sqlite3").exists())
        existing = Path(self.tmp.name) / "old.adjustment-stage.sqlite3"
        existing.write_bytes(b"existing file; must be refused before sqlite open")
        with self.assertRaises(FileExistsError):
            AdjustmentStage(existing)
        self.assertEqual(existing.read_bytes(), b"existing file; must be refused before sqlite open")


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Independent synthetic regression for the Stage-3 conversion candidate.

No live network, real security identity, actual historical database or scanner
is used. Run: python tests/test_volume_standard_r4.py
"""
from __future__ import annotations
from dataclasses import asdict, replace
from pathlib import Path
import csv
import hashlib
import io
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from daxia.volume_standard_r4 import (
    RawVolume, VolumeLedger, VolumeContractError, VolumeLedgerError,
    convert_volume, artifact_sha256, MAX_SHARES, CONTRACT_VERSION,
    ProviderContext, map_provider_row,
)

# Explicitly SYNTHETIC six-digit identifiers, never a claim of listed identity.
def raw(token="25.01", *, sina=False, locator="row:1", artifact=None, **kwargs):
    # V2 provenance is global to artifact+row: distinct providers must have distinct raw artifacts.
    if artifact is None:
        artifact = b"synthetic Sina specimen" if sina else b"synthetic Eastmoney specimen"
    defaults = {
        "market": "CN", "symbol": "000001", "date": "2026-12-30",
        "source": "Sina via AKShare fallback" if sina else "Eastmoney via AKShare",
        "source_endpoint": "stock_zh_a_hist_sina" if sina else "stock_zh_a_hist_em",
        "source_volume_unit": "share" if sina else "hand",
        "source_volume": token, "captured_at": "2026-12-30T18:30:00+08:00",
        "source_artifact_sha256": artifact_sha256(artifact),
        "source_row_locator": locator, "adjustment": "qfq",
        "adjustment_version": "SYNTHETIC-v1",
    }
    defaults.update(kwargs)
    return RawVolume(**defaults)


class VolumeContractTests(unittest.TestCase):
    def test_provider_equivalence_no_identity_merge(self):
        a = convert_volume(raw("25.01"))
        b = convert_volume(raw("2501", sina=True))
        self.assertEqual((a.volume_shares, b.volume_shares), (2501, 2501))
        self.assertEqual((a.source_volume, a.source_volume_unit, a.conversion_factor),
                         ("25.01", "hand", 100))
        self.assertEqual((b.source_volume, b.source_volume_unit, b.conversion_factor),
                         ("2501", "share", 1))
        self.assertNotEqual(a.provider, b.provider)
        self.assertNotEqual(a.record_sha256, b.record_sha256)
        self.assertNotEqual(a.source_identity_sha256, b.source_identity_sha256)
        self.assertEqual(a.captured_at_utc, "2026-12-30T10:30:00+00:00")
        self.assertEqual(a.conversion_version, CONTRACT_VERSION)

    def test_exact_boundaries_and_integer_semantics(self):
        cases = [
            ("0", False, 0), ("0.000000", True, 0), ("0.01", False, 1),
            (".01", False, 1), ("1e-2", False, 1), ("+001.00", False, 100),
            ("0.0000e-100", True, 0), ("9007199254740993", True, 9007199254740993),
            ("90071992547409.93", False, 9007199254740993),
            ("92233720368547758.07", False, MAX_SHARES),
            (str(MAX_SHARES), True, MAX_SHARES),
            ("1.0000000000000000000000000000000000", True, 1),
        ]
        for token, sina, expected in cases:
            with self.subTest(token=token, sina=sina):
                r = convert_volume(raw(token, sina=sina))
                self.assertIs(type(r.volume_shares), int)
                self.assertEqual(r.volume_shares, expected)
                self.assertEqual(r.source_volume, token)
        rejects = [("0.001", False), ("0.1", True), ("1e-100", False),
                   ("1.0000000000000000000000000000000001", True),
                   ("92233720368547758.08", False), (str(MAX_SHARES+1), True),
                   ("1e100", True), ("1e101", False), ("1e999", False), ("1"*129, False)]
        for token, sina in rejects:
            with self.subTest(token=token, sina=sina), self.assertRaises(VolumeContractError):
                convert_volume(raw(token, sina=sina))

    def test_unknown_units_and_bad_literals(self):
        rejects = ["-1", "-0", "NaN", "Infinity", "inf", "-inf", "1,000", "1_000",
                   "１２", "1.2.3", " 1", "", None, True, 123, 0.01]
        for x in rejects:
            with self.subTest(raw=x), self.assertRaises(VolumeContractError):
                convert_volume(raw(x))
        changes = [
            {"source": "unknown Eastmoney"}, {"source_volume_unit": "share"},
            {"source_volume_unit": "lot"}, {"source_endpoint": "stock_zh_a_hist_sina"},
            {"market": "US"}, {"symbol": "1"}, {"symbol": "０００００１"},
            {"date": "2026-02-30"}, {"date": "2026/12/30"},
            {"captured_at": "2026-12-30T18:30:00"}, {"captured_at": "yesterday"},
            {"captured_at": "2026-12-30T18:30:00+25:00"},
            {"source_artifact_sha256": "x"}, {"source_row_locator": ""},
            {"adjustment": ""}, {"adjustment_version": ""},
        ]
        for fields in changes:
            with self.subTest(fields=fields), self.assertRaises(VolumeContractError):
                convert_volume(raw(**fields))
        with self.assertRaises(VolumeContractError):
            convert_volume(convert_volume(raw()))
        with self.assertRaises(VolumeContractError):
            convert_volume({"volume_shares": 2501})
        # Explicit source without fallback wording is still tied to same endpoint/unit.
        self.assertEqual(convert_volume(raw("1", sina=True, source="Sina via AKShare")).volume_shares, 1)

    def test_deterministic_hashes_and_source_provenance(self):
        a = raw("25.0100")
        self.assertEqual(convert_volume(a), convert_volume(a))
        r = convert_volume(a)
        for digest in (r.source_record_sha256, r.source_identity_sha256, r.record_sha256):
            self.assertRegex(digest, r"^[a-f0-9]{64}$")
        b = convert_volume(replace(a, source_volume="25.01"))
        self.assertEqual(r.volume_shares, b.volume_shares)
        self.assertEqual(r.source_identity_sha256, b.source_identity_sha256)
        self.assertNotEqual(r.source_record_sha256, b.source_record_sha256)
        self.assertNotEqual(r.record_sha256, b.record_sha256)
        b = convert_volume(replace(a, source_row_locator="row:2"))
        self.assertNotEqual(r.source_identity_sha256, b.source_identity_sha256)
        b = convert_volume(replace(a, source_artifact_sha256=artifact_sha256(b"new")))
        self.assertNotEqual(r.source_identity_sha256, b.source_identity_sha256)

    def test_durable_idempotence_and_conflict_preservation(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"standalone.sqlite3"
            original = raw()
            b = raw("2501", sina=True)
            with VolumeLedger.create(p) as ledger:
                self.assertEqual(ledger.append(original)[0], "inserted")
                self.assertEqual(ledger.append(original)[0], "duplicate")
                self.assertEqual(ledger.append(b)[0], "inserted")
                snapshot = ledger.records()
                # Same artifact and source locator carrying any alteration must fail.
                with self.assertRaises(VolumeLedgerError):
                    ledger.append(replace(original, source_volume="25.02"))
                # Different artifact but same provider/date/adjustment version, different shares.
                with self.assertRaises(VolumeLedgerError):
                    ledger.append(raw("25.02", artifact=b"different observation"))
                # Unknown source and fractional share create no accepted record.
                with self.assertRaises(VolumeContractError):
                    ledger.append(raw("25.001"))
                self.assertEqual(ledger.records(), snapshot)
            with VolumeLedger.open(p) as ledger:
                self.assertEqual(ledger.append(original)[0], "duplicate")
                self.assertEqual(ledger.records(), snapshot)
                # Different artifact with matching shares is independent provenance, no overwrite.
                self.assertEqual(ledger.append(raw("25.010", artifact=b"second snapshot"))[0], "inserted")
                self.assertEqual(ledger.append(raw("26", artifact=b"revision", adjustment_version="SYNTHETIC-v2"))[0],
                                 "inserted")
                self.assertEqual(len(ledger.records()), 4)
            con = sqlite3.connect(p)
            try:
                a = con.execute("SELECT DISTINCT typeof(volume_shares),typeof(source_volume) "
                                "FROM volume_conversion_records").fetchall()
                self.assertEqual(a, [("integer", "text")])
                self.assertEqual(con.execute("PRAGMA quick_check").fetchone()[0], "ok")
                for sql in ("UPDATE volume_conversion_records SET volume_shares=0",
                            "DELETE FROM volume_conversion_records",
                            "UPDATE r4_migration_metadata SET value='OPEN'",
                            "DELETE FROM r4_volume_metadata"):
                    with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                        con.execute(sql)
                    con.rollback()
            finally:
                con.close()
            with VolumeLedger.open(p) as ledger:
                self.assertEqual(len(ledger.records()), 4)

    def test_existing_historical_audit_empty_and_mixed_files_not_touched(self):
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            old = tmp/"synthetic_old.sqlite3"
            audit = tmp/"synthetic_audit.sqlite3"
            unknown = tmp/"unknown"
            empty = tmp/"empty.sqlite3"
            for p in (old,audit):
                con = sqlite3.connect(p)
                try:
                    con.execute("CREATE TABLE daily_bars(market TEXT,symbol TEXT,date TEXT,volume REAL)")
                    con.execute("INSERT INTO daily_bars VALUES('CN','1','2026-12-30',25.01)")
                    if p == audit:
                        con.execute("CREATE TABLE r4_migration_metadata(key TEXT,value TEXT)")
                        con.execute("INSERT INTO r4_migration_metadata VALUES('scope','AUDIT_ONLY')")
                    con.commit()
                finally:
                    con.close()
            unknown.write_bytes(b"not sqlite")
            empty.touch()
            snapshot = {p: p.read_bytes() for p in (old, audit, unknown, empty)}
            for p in snapshot:
                with self.subTest(path=p.name):
                    with self.assertRaises(VolumeLedgerError): VolumeLedger.create(p)
                    with self.assertRaises(VolumeLedgerError): VolumeLedger.open(p)
                    self.assertEqual(p.read_bytes(), snapshot[p])
                    self.assertFalse(Path(str(p)+"-journal").exists())
                    self.assertFalse(Path(str(p)+"-wal").exists())
            p = tmp/"mixed.sqlite3"
            with VolumeLedger.create(p): pass
            con = sqlite3.connect(p)
            try:
                con.execute("CREATE TABLE daily_bars(volume REAL)"); con.commit()
            finally: con.close()
            before = p.read_bytes()
            with self.assertRaises(VolumeLedgerError): VolumeLedger.open(p)
            self.assertEqual(p.read_bytes(), before)

    def test_exact_integer_sqlite_roundtrip(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"standalone.sqlite3"
            with VolumeLedger.create(p) as ledger:
                a = raw(str(MAX_SHARES), sina=True)
                self.assertEqual(ledger.append(a)[1].volume_shares, MAX_SHARES)
            with VolumeLedger.open(p) as ledger:
                rec, = ledger.records()
                self.assertEqual(rec.volume_shares, MAX_SHARES)
                self.assertEqual(rec.source_volume, str(MAX_SHARES))
                self.assertEqual(rec, convert_volume(a))

    def test_persisted_tamper_detected(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"standalone.sqlite3"
            with VolumeLedger.create(p) as ledger:
                ledger.append(raw())
            # A privileged file administrator can alter metadata; detection is
            # required, not a claim SQLite triggers prevent malicious tampering.
            con = sqlite3.connect(p)
            try:
                statement = con.execute("SELECT sql FROM sqlite_master WHERE name='volume_records_no_updates'").fetchone()[0]
                con.executescript("DROP TRIGGER volume_records_no_updates; "
                                  "UPDATE volume_conversion_records SET volume_shares=777; "
                                  + statement + ";")
                con.commit()
            finally: con.close()
            with VolumeLedger.open(p) as ledger:
                with self.assertRaises(VolumeLedgerError): ledger.records()

    def test_current_r4_audit_gate_recognizes_dedicated_copy(self):
        # Gate-only check: no production database, connect(), or scanner invoked.
        from daxia.symbol_identity import is_audit_only
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"standalone.sqlite3"
            with VolumeLedger.create(p) as ledger:
                ledger.append(raw())
            con = sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1", uri=True)
            try:
                self.assertTrue(is_audit_only(con))
                self.assertIsNone(con.execute("SELECT name FROM sqlite_master WHERE name='daily_bars'").fetchone())
            finally: con.close()


def context(*, sina=False, artifact=None, **changes):
    obs = raw(sina=sina, artifact=artifact, **changes)
    allowed = ProviderContext.__dataclass_fields__
    return ProviderContext(**{k: getattr(obs, k) for k in allowed})


class VolumeV2Tests(unittest.TestCase):
    def source_fields(self, sina=False):
        if sina:
            return [("date", "2026-12-30"), ("volume", "2501"),
                    ("amount", "30000000"), ("turnover", "0.002")]
        return [("日期", "2026-12-30"), ("股票代码", "000001"),
                ("成交量", "25.01"), ("成交额", "30000000"), ("换手率", "0.2")]

    def test_order_independent_source_mapping_and_separate_amount_rate(self):
        for sina in (False, True):
            with self.subTest(sina=sina):
                ctx = context(sina=sina)
                fields = self.source_fields(sina)
                r1 = map_provider_row(ctx, fields)
                r2 = map_provider_row(ctx, tuple(reversed(fields)))
                self.assertEqual(r1, r2)
                a, b = convert_volume(r1), convert_volume(r2)
                self.assertEqual(a, b)
                self.assertEqual(a.volume_shares, 2501)
                self.assertEqual(a.amount_cny, "30000000")
                self.assertEqual(a.turnover_rate_ratio, "0.002")
                self.assertEqual(a.source_amount_unit, "CNY")
                self.assertEqual(a.source_turnover_rate_unit, "ratio" if sina else "percent")
                self.assertEqual(a.source_turnover_rate, "0.002" if sina else "0.2")
                self.assertEqual(a.turnover_rate_factor, "1" if sina else "0.01")
                self.assertRegex(a.source_schema_sha256, r"^[a-f0-9]{64}$")
                self.assertRegex(a.source_row_fields_sha256, r"^[a-f0-9]{64}$")

    def test_optional_null_and_label_fail_closed(self):
        for sina in (True, False):
            ctx = context(sina=sina)
            fields = self.source_fields(sina)
            optional = ("amount", "turnover") if sina else ("成交额", "换手率")
            required_volume = "volume" if sina else "成交量"
            no_optional = [pair for pair in fields if pair[0] not in optional]
            a = convert_volume(map_provider_row(ctx, no_optional))
            self.assertIsNone(a.amount_cny)
            self.assertIsNone(a.source_amount_unit)
            self.assertIsNone(a.turnover_rate_ratio)
            self.assertIsNone(a.source_turnover_rate_unit)
            self.assertIsNone(a.turnover_rate_factor)
            a = convert_volume(map_provider_row(ctx, no_optional + [(k, None) for k in optional]))
            self.assertIsNone(a.amount_cny)
            self.assertIsNone(a.turnover_rate_ratio)
            a = convert_volume(map_provider_row(ctx, no_optional + [(optional[0], "0"),
                                                                    (optional[1], "0")]))
            self.assertEqual(a.amount_cny, "0")
            self.assertEqual(a.turnover_rate_ratio, "0")
            # Both duplicate identical and contradictory labels fail before mapping.
            for bad_fields in [fields + [(optional[0], "30000000")],
                               fields + [(optional[0], "0.002")],
                               fields + [("other", "1")],
                               [(k, v) for k, v in fields if k != required_volume],
                               [(k, None if k == required_volume else v) for k, v in fields],
                               {"volume": "2501"},
                               [(k, 2501 if k == required_volume else v) for k, v in fields]]:
                with self.subTest(sina=sina, bad=bad_fields), self.assertRaises(VolumeContractError):
                    map_provider_row(ctx, bad_fields)
        # Provenance mismatch and provider drift are not guessed.
        for fields, ctx in [
            ([("日期","2026-12-29"),("股票代码","000001"),("成交量","25.01")], context()),
            ([("日期","2026-12-30"),("股票代码","1"),("成交量","25.01")], context()),
            ([("日期","2026-12-30"),("成交量","25.01")], context()),
            (self.source_fields(True), context()),
            (self.source_fields(False), context(source_endpoint="stock_zh_a_hist_sina")),
        ]:
            with self.assertRaises(VolumeContractError):
                map_provider_row(ctx, fields)

    def test_monetary_and_turnover_precision_units_no_double_conversion(self):
        fields = self.source_fields(True)
        fields = [(k, ("9007199254740993.000123456789" if k == "amount"
                       else "0.000000000000000000000000000123456789" if k == "turnover"
                       else v)) for k,v in fields]
        a = convert_volume(map_provider_row(context(sina=True), fields))
        self.assertEqual(a.amount_cny, "9007199254740993.000123456789")
        self.assertEqual(a.turnover_rate_ratio, "0.000000000000000000000000000123456789")
        em = [(k,"123.4567890123456789012345678901" if k=="换手率" else v)
              for k,v in self.source_fields(False)]
        a = convert_volume(map_provider_row(context(), em))
        self.assertEqual(a.turnover_rate_ratio, "1.234567890123456789012345678901")
        self.assertEqual(a.amount_cny, "30000000")
        # Decimal context changes cannot round a converted number.
        from decimal import localcontext, Inexact
        with localcontext() as ctx:
            ctx.prec = 2
            ctx.traps[Inexact] = True
            self.assertEqual(convert_volume(map_provider_row(context(), em)), a)
        for sina in (False, True):
            ctx = context(sina=sina)
            fields = self.source_fields(sina)
            labels = ("amount", "turnover") if sina else ("成交额", "换手率")
            for label in labels:
                for bad in ("-1", "-0", "NaN", "Inf", "Infinity", "", "1,000", "1e101", 0.002):
                    b=[(k,bad if k==label else v) for k,v in fields]
                    with self.subTest(label=label,bad=bad),self.assertRaises(VolumeContractError):
                        map_provider_row(ctx,b)
        for kwargs in [
            {"source_amount":"1","source_amount_unit":"hand"},
            {"source_amount_unit":"CNY"},
            {"source_turnover_rate":"0.2","source_turnover_rate_unit":"ratio"},
            {"source_turnover_rate_unit":"percent"},
            {"source_schema_sha256":"x","source_row_fields_sha256":"x"},
            {"source_row_fields_sha256":"0"*64},
            {"captured_at":"2026-12-30T12:00:00+01:99"},
        ]:
            with self.assertRaises(VolumeContractError):
                convert_volume(raw(**kwargs))
        with self.assertRaises(VolumeContractError):
            convert_volume(a)

    def test_replay_batch_conservation_and_explicit_duplicates(self):
        a=map_provider_row(context(), self.source_fields())
        b=map_provider_row(context(sina=True), self.source_fields(True))
        conflicting=replace(a, adjustment_version="SYNTHETIC-v2")
        bad=replace(a, source_volume="NaN")
        values=[a,a,conflicting,bad,b]
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"batch.sqlite3"
            with VolumeLedger.create(p) as ledger:
                r=ledger.append_batch(values)
                self.assertEqual((r.attempted,r.inserted,r.duplicate,r.rejected),(5,2,1,2))
                self.assertEqual(r.attempted,r.inserted+r.duplicate+r.rejected)
                self.assertEqual([x.status for x in r.outcomes],
                                 ["inserted","duplicate","rejected","rejected","inserted"])
                self.assertEqual(r.outcomes[2].raw,conflicting)
                self.assertTrue(r.outcomes[3].reason)
            with VolumeLedger.open(p) as ledger:
                r=ledger.append_batch(values)
                self.assertEqual((r.attempted,r.inserted,r.duplicate,r.rejected),(5,0,3,2))
                self.assertEqual(len(ledger.records()),2)

    def test_three_layer_identity_relabel_rejected_versions_separate(self):
        a = map_provider_row(context(), self.source_fields())
        ar = convert_volume(a)
        self.assertEqual(len({ar.provenance_locator_sha256, ar.source_identity_sha256,
                              ar.conversion_identity_sha256, ar.record_sha256}), 4)
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"v2.sqlite3"
            with VolumeLedger.create(p) as ledger:
                self.assertEqual(ledger.append(a)[0], "inserted")
                self.assertEqual(ledger.append(map_provider_row(context(), list(reversed(self.source_fields()))))[0],
                                 "duplicate")
                for changes in [
                    {"symbol":"000002"}, {"date":"2026-12-29"}, {"adjustment":"hfq"},
                    {"adjustment_version":"SYNTHETIC-v2"},
                    {"source":"Sina via AKShare fallback","source_endpoint":"stock_zh_a_hist_sina",
                     "source_volume_unit":"share","source_volume":"2501",
                     "source_turnover_rate_unit":"ratio","source_turnover_rate":"0.002"},
                    {"source_amount":"30000001"}, {"source_turnover_rate":"0.3"},
                ]:
                    b = convert_volume(replace(a, **changes))
                    self.assertEqual(b.provenance_locator_sha256, ar.provenance_locator_sha256)
                    if "symbol" in changes or "date" in changes or "source" in changes:
                        self.assertNotEqual(b.source_identity_sha256, ar.source_identity_sha256)
                    if "adjustment" in changes or "adjustment_version" in changes:
                        self.assertEqual(b.source_identity_sha256, ar.source_identity_sha256)
                        self.assertNotEqual(b.conversion_identity_sha256, ar.conversion_identity_sha256)
                    with self.assertRaises(VolumeLedgerError):
                        ledger.append(replace(a, **changes))
                self.assertEqual(ledger.records(), [ar])
                # Independent archived source/version stays separately immutable.
                b=map_provider_row(context(artifact=b"new revision archive",
                                          adjustment_version="SYNTHETIC-v2"),
                                   self.source_fields())
                self.assertEqual(ledger.append(b)[0],"inserted")
                self.assertEqual(len(ledger.records()),2)
                # Same provider/date/version but contradictory optional field in different archive.
                c=map_provider_row(context(artifact=b"conflicting new archive"),
                                   [(k,"30000001" if k=="成交额" else v) for k,v in self.source_fields()])
                with self.assertRaises(VolumeLedgerError):
                    ledger.append(c)
            with VolumeLedger.open(p) as ledger:
                results=ledger.records()
                self.assertEqual(len(results),2)
                self.assertIn(ar, results)
                self.assertEqual(ledger.append(a)[0],"duplicate")
                self.assertEqual(ledger.records(),results)
            con=sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)
            try:
                self.assertEqual(con.execute("SELECT DISTINCT typeof(volume_shares),typeof(amount_cny),typeof(turnover_rate_ratio) FROM volume_conversion_records").fetchall(),[("integer","text","text")])
            finally: con.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Independent Stage 3 synthetic date-review tests; no network or real DB."""
from __future__ import annotations

import csv
import base64
import io
from contextlib import closing
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from daxia import import_date_gate_r4 as G
from daxia import market_data as M
from daxia import market_fetch as F
from daxia import trading_calendar as C

UTC = timezone.utc
FIXED = datetime(2026, 12, 31, 6, 0, tzinfo=UTC)
FIELDS = ["market", "symbol", "date", "open", "high", "low", "close", "volume", "source", "adjustment"]


def row(market, symbol, day, price=10):
    return [market, symbol, day, price, price + 1, price - 1, price, 100, "SYNTHETIC_FIXTURE", "none"]


def write_rows(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)


def capture_fixture(path, policy, *, changes=None, omit=()):
    """All capture times and payloads are synthetic test fixtures, not market evidence."""
    path = Path(path)
    root = path.parent / (path.stem + "-evidence")
    (root / "captures").mkdir(parents=True, exist_ok=True)
    manifest = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for n, fields in enumerate(csv.DictReader(file), 1):
            decision = G.inspect_date(fields["market"], fields["date"], policy)
            if not decision.accepted or n in omit:
                continue
            close = datetime.fromisoformat(decision.close_local)
            moment = close + timedelta(minutes=1)
            stream = io.StringIO(newline="")
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerow(fields)
            snapshot = stream.getvalue().encode("utf-8")
            cap = {"snapshot_csv_base64": base64.b64encode(snapshot).decode("ascii"),
                   "snapshot_sha256": hashlib.sha256(snapshot).hexdigest(),
                   "status": "OBSERVED_CAPTURE_PENDING_DATA_AI",
                   "source": fields["source"], "adjustment": fields["adjustment"],
                   "edition": "SYNTHETIC_EDITION_1", "original_fields": fields,
                   "bar_available_at": moment.isoformat(),
                   "revision_available_at": moment.isoformat(),
                   "captured_at": moment.isoformat()}
            cap.update((changes or {}).get(n, {}))
            blob = json.dumps(cap, sort_keys=True).encode()
            digest = hashlib.sha256(blob).hexdigest()
            (root / "captures" / (digest+".json")).write_bytes(blob)
            manifest[str(n)] = {"sha256": digest}
    result = root / "manifest.json"
    result.write_text(json.dumps(manifest), encoding="utf-8")
    return result


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def read_result(path):
    report = json.loads((path / "summary.json").read_text(encoding="utf-8"))
    ledger = [json.loads(x) for x in (path / "date_decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    with closing(sqlite3.connect(path / "date_review.sqlite3")) as con:
        bars = con.execute("SELECT market,symbol,date FROM daily_bars ORDER BY 1,2,3").fetchall()
    return report, ledger, bars


class DateGateTests(unittest.TestCase):
    def reason(self, market, day, policy, expected, accepted=False):
        got = G.inspect_date(market, day, policy)
        self.assertEqual((got.accepted, got.reason), (accepted, expected))
        print(f"{market} {day} {policy.mode.value} {policy.cutoff.isoformat()} -> {got.reason} "
              f"local={got.cutoff_local} calendar={got.calendar_backend} close={got.close_local} "
              f"eligible={got.earliest_eligible_local}")
        return got

    def test_cn_market_date_and_close_buffer(self):
        for now, expect, ok in [
            (datetime(2026, 12, 31, 6, 59, 59, tzinfo=UTC), "SESSION_NOT_CLOSED", False),
            (datetime(2026, 12, 31, 7, 0, tzinfo=UTC), "CLOSE_BUFFER_PENDING", False),
            (datetime(2026, 12, 31, 7, 14, 59, tzinfo=UTC), "CLOSE_BUFFER_PENDING", False),
            (datetime(2026, 12, 31, 7, 15, tzinfo=UTC), "SESSION_CLOSED", True),
        ]:
            self.reason("CN", "2026-12-31", G.DatePolicy(G.ImportMode.LIVE, now), expect, ok)
        policy = G.DatePolicy(G.ImportMode.LIVE, FIXED)
        self.reason("CN", "2026-12-30", policy, "SESSION_CLOSED", True)
        self.reason("CN", "2027-01-04", policy, "FUTURE_SESSION_DATE")
        self.reason("CN", "2026-01-01", policy, "NON_TRADING_DAY")
        self.reason("CN", "2026-12-26", policy, "NON_TRADING_DAY")
        # UTC is still Dec30 when CN local day is Dec31.
        p = G.DatePolicy(G.ImportMode.LIVE, datetime(2026, 12, 30, 16, 5, tzinfo=UTC))
        self.reason("CN", "2026-12-31", p, "SESSION_NOT_CLOSED")

    def test_us_timezone_early_close_dst_and_date_boundary(self):
        # Official early close from the exact R4 calendar, 13:00 ET Dec24.
        for hour, minute, reason, ok in [
            (17, 59, "SESSION_NOT_CLOSED", False),
            (18, 0, "CLOSE_BUFFER_PENDING", False),
            (18, 15, "SESSION_CLOSED", True),
        ]:
            p = G.DatePolicy(G.ImportMode.LIVE, datetime(2026, 12, 24, hour, minute, tzinfo=UTC))
            got = self.reason("US", "2026-12-24", p, reason, ok)
            self.assertIn("13:00:00-05:00", got.close_local)
        # DST: a normal summer session closes 20:00 UTC rather than 21:00.
        p = G.DatePolicy(G.ImportMode.LIVE, datetime(2026, 7, 2, 20, 14, tzinfo=UTC))
        got = self.reason("US", "2026-07-02", p, "CLOSE_BUFFER_PENDING")
        self.assertIn("-04:00", got.close_local)
        p = G.DatePolicy(G.ImportMode.LIVE, datetime(2026, 7, 2, 20, 15, tzinfo=UTC))
        self.reason("US", "2026-07-02", p, "SESSION_CLOSED", True)
        # UTC Dec31 but in US market Dec30 before midnight.
        p = G.DatePolicy(G.ImportMode.LIVE, datetime(2026, 12, 31, 3, 0, tzinfo=UTC))
        self.reason("US", "2026-12-31", p, "FUTURE_SESSION_DATE")
        self.reason("US", "2026-12-25", p, "NON_TRADING_DAY")
        self.reason("US", "2026-12-30", p, "SESSION_CLOSED", True)

    def test_historical_replay_and_policy_validation(self):
        p = G.DatePolicy(G.ImportMode.HISTORICAL, FIXED,
                         replay_asof=datetime(2026, 12, 29, 6, tzinfo=UTC))
        self.reason("CN", "2026-12-28", p, "SESSION_CLOSED", True)
        self.reason("CN", "2026-12-29", p, "SESSION_NOT_CLOSED")
        self.reason("CN", "2026-12-30", p, "FUTURE_SESSION_DATE")
        self.reason("CN", "2026-01-01", p, "NON_TRADING_DAY")
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.HISTORICAL, FIXED)
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.HISTORICAL, FIXED, replay_asof=FIXED + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.LIVE, FIXED.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.HISTORICAL, FIXED, replay_asof=datetime(2026, 12, 29))
        with self.assertRaises(ValueError):
            G.DatePolicy("TEST", FIXED, synthetic_fixture=True)
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.LIVE, FIXED, synthetic_fixture=True)
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.TEST, FIXED)
        with self.assertRaises(ValueError):
            G.DatePolicy(G.ImportMode.LIVE, FIXED, replay_asof=FIXED)
        p = G.DatePolicy(G.ImportMode.LIVE, FIXED.astimezone(timezone(timedelta(hours=8))))
        self.assertEqual(p.cutoff, FIXED)
        print("PASS explicit mode/aware clocks/replay bound")

    def test_calendar_coverage_fail_closed(self):
        p = G.DatePolicy(G.ImportMode.LIVE, datetime(2035, 2, 1, tzinfo=UTC))
        with patch.object(C, "_load_exchange_calendar", return_value=None):
            self.reason("CN", "2035-01-29", p, "CALENDAR_UNVERIFIED")
            self.reason("US", "2026-12-30", p, "CALENDAR_UNVERIFIED")
            # Published CN 2026 holiday still recognized through notices.
            self.reason("CN", "2026-01-01", p, "NON_TRADING_DAY")
            self.reason("CN", "2026-12-30", p, "SESSION_CLOSED", True)
        with patch.object(G, "calendar_status", side_effect=RuntimeError("fixture unavailable")):
            self.reason("US", "2026-12-30", p, "CALENDAR_UNVERIFIED")

    def test_strict_date_and_market_semantics(self):
        p = G.DatePolicy(G.ImportMode.LIVE, FIXED)
        for bad in ["2026-2-01", "2026-02-30", "2026-12-30 00:00:00", "2026-12-30T00:00:00Z",
                    " 2026-12-30", "2026-12-30 ", "not-a-date", "", "20261230", "２０２６-１２-３０"]:
            self.reason("CN", bad, p, "INVALID_ISO_DATE")
        self.reason("HK", "2026-12-30", p, "UNSUPPORTED_MARKET")
        self.reason(" cn ", "2026-12-30", p, "SESSION_CLOSED", True)
        p = G.DatePolicy(G.ImportMode.TEST, FIXED, synthetic_fixture=True)
        self.reason("CN", "2026-01-01", p, "SYNTHETIC_ONLY", True)
        self.reason("CN", "2099-01-05", p, "SYNTHETIC_ONLY", True)
        self.reason("CN", "2026-02-30", p, "INVALID_ISO_DATE")

    def test_real_baseline_import_entry_point_and_audit_barrier(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            source = root / "fixture.csv"
            write_rows(source, [
                row("CN", "000001", "2026-12-30"),
                row("CN", "000001", "2026-12-31"),
                row("CN", "000001", "2026-01-01"),
                row("CN", "000001", "2099-01-05"),
                row("CN", "000002", "2026-12-26"),
                row("CN", "000002", "2026-12-30 00:00:00"),
                row("US", "AAPL", "2026-12-30"),
                row("US", "AAPL", "2026-12-31"),
                row("CN", "000003", "2026-12-30", price=-10),  # baseline OHLC gate
                row("CN", "59", "2026-12-30"),                 # baseline identity gate
                row("CN", "000059", "2026-12-30", price=30),   # conflict
            ])
            original_sha = sha(source)
            # Seed an existing *synthetic* database; wrapper must never write it.
            old = root / "legacy_fixture.sqlite3"
            con = M.connect(old)
            con.close()
            old_sha = sha(old)
            p = G.DatePolicy(G.ImportMode.LIVE, FIXED)
            with patch.object(F, "_fetch_cn", side_effect=AssertionError("no live network")), \
                 patch.object(F, "_fetch_yahoo", side_effect=AssertionError("no live network")):
                review = G.review_csv_dates(source, root, p, capture_manifest=capture_fixture(source,p))
                report, ledger, bars = read_result(review)
                self.assertEqual(report["received"], 11)
                self.assertEqual((report["date_pass"], report["date_rejected"]), (5, 6))
                self.assertEqual(report["baseline_import"], {"received": 5, "inserted": 2, "replaced": 0, "rejected": 3})
                self.assertEqual(bars, [("CN", "000001", "2026-12-30"), ("US", "AAPL", "2026-12-30")])
                self.assertEqual(report["stored_rows"], 2)
                self.assertEqual(sha(source), original_sha)
                self.assertEqual(sha(review / "original_input.csv"), original_sha)
                self.assertEqual(sha(old), old_sha)
                self.assertEqual([x["original_fields"]["symbol"] for x in ledger[:2]], ["000001", "000001"])
                self.assertEqual(report["scope"], "AUDIT_ONLY")
                db = review / "date_review.sqlite3"
                before_db = sha(db)
                self.assertTrue(M.load_daily(db).empty)
                self.assertTrue(M.coverage_report(db).empty)
                self.assertEqual(len(M.load_daily(db, include_quarantined=True)), 2)
                with self.assertRaises(ValueError):
                    M.import_csv(source, db)
                for market in ("CN", "US"):
                    stats = F.update_existing_symbols(str(db), market_filter=market)
                    self.assertEqual(stats["attempted_symbols"], 0)
                    with self.assertRaises(ValueError):
                        F.discover_and_register_symbols(str(db), market)
                self.assertEqual(sha(db), before_db)
            print("LIVE actual filtered CSV -> baseline import -> sealed AUDIT_ONLY")
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
            print("stored exact keys:", bars)
            # TEST permits synthetic holidays/future only in fresh sealed DB
            test_src = root / "holiday_synthetic.csv"
            write_rows(test_src, [row("CN", "000001", "2099-01-05"), row("CN", "000001", "2026-01-01")])
            p = G.DatePolicy(G.ImportMode.TEST, FIXED, synthetic_fixture=True)
            second = G.review_csv_dates(test_src, root, p)
            self.assertNotEqual(second, review)
            sec_report, _, sec_bars = read_result(second)
            self.assertEqual(sec_report["baseline_import"]["inserted"], 2)
            self.assertTrue(sec_report["synthetic_fixture"])
            self.assertEqual(len(sec_bars), 2)
            self.assertTrue(M.load_daily(second / "date_review.sqlite3").empty)
            with self.assertRaises(ValueError):
                M.import_csv(test_src, second / "date_review.sqlite3")
            self.assertEqual(sha(old), old_sha)
            self.assertEqual(sha(db), before_db)
            print("TEST isolated synthetic two rows archived; previous and seeded DB bytes unchanged")
            # All dates fail: valid empty schema, no baseline call.
            third = G.review_csv_dates(test_src, root, G.DatePolicy(G.ImportMode.LIVE, FIXED))
            all_bad, _, all_bad_bars = read_result(third)
            self.assertEqual(all_bad["date_rejected"], 2)
            self.assertEqual(all_bad["baseline_import"]["received"], 0)
            self.assertEqual(all_bad_bars, [])
            self.assertTrue(M.load_daily(third / "date_review.sqlite3").empty)
            # Historical replay also uses actual import path; data after replay
            # cutoff is not available even if it is now historically closed.
            replay_src = root / "historical_fixture.csv"
            write_rows(replay_src, [row("CN", "000001", "2026-12-28"),
                                    row("CN", "000001", "2026-12-29"),
                                    row("CN", "000001", "2026-12-30")])
            hp = G.DatePolicy(G.ImportMode.HISTORICAL, FIXED,
                replay_asof=datetime(2026, 12, 29, 6, tzinfo=UTC))
            hist = G.review_csv_dates(replay_src, root, hp, capture_manifest=capture_fixture(replay_src,hp))
            hist_report, hist_ledger, hist_bars = read_result(hist)
            self.assertEqual(hist_report["date_pass"], 1)
            self.assertEqual(hist_report["date_rejected"], 2)
            self.assertEqual(hist_bars, [("CN", "000001", "2026-12-28")])
            self.assertEqual([r["reason"] for r in hist_ledger],
                             ["CAPTURE_CONSISTENT_PENDING_DATA_AI", "SESSION_NOT_CLOSED", "FUTURE_SESSION_DATE"])
            self.assertTrue(M.load_daily(hist / "date_review.sqlite3").empty)
            self.assertTrue((hist / "AUDIT_ONLY.txt").exists())
            print("HISTORICAL actual import: one before cutoff, two excluded; sealed")

    def test_capture_availability_and_duplicates_full_accounting(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            src = root / "row_evidence.csv"
            days = "2026-12-28"
            write_rows(src, [
                row("CN","000001",days), row("CN","000001",days), # exact duplicate
                row("CN","000002",days), row("CN","000002",days,20), # conflict
                row("CN","000003",days), # no capture
                row("CN","000004",days), # late capture
                row("CN","000005",days), # naive timestamp
                row("CN","000006",days), # source mismatch
                row("CN","000007",days), # revision after bar, observed after cutoff
                row("CN","000008",days), # preclose impossible order
                row("CN","000009",days), row("CN","000009",days), # edition conflict
                row("CN","000010",days, -10), # baseline invalid numeric
                row("CN","000011",days), # bad hash
                row("CN","000012",days), row("CN","000012",days,-10), # invalid conflict
                row("CN","000013","2026-12-29"), # unclosed
            ])
            hp = G.DatePolicy(G.ImportMode.HISTORICAL, FIXED, replay_asof=datetime(2026,12,29,6,tzinfo=UTC))
            late = "2026-12-29T08:00:00Z"
            cap = capture_fixture(src,hp,omit=(5,),changes={
                6: {"captured_at": late},
                7: {"captured_at": "2026-12-28T16:00:00"},
                8: {"source":"OTHER"},
                9: {"revision_available_at":late,"captured_at":late},
                10:{"bar_available_at":"2026-12-28T06:59:59Z"},
                12:{"edition":"SYNTHETIC_EDITION_2"},
            })
            manifests = json.loads(cap.read_text())
            damaged = cap.parent / "captures" / (manifests["14"]["sha256"] + ".json")
            damaged.write_bytes(damaged.read_bytes() + b" ")
            result = G.review_csv_dates(src,root,hp,capture_manifest=cap)
            report, ledger, stored = read_result(result)
            expected = ["CAPTURE_CONSISTENT_PENDING_DATA_AI","EXACT_DUPLICATE",
                        "SAME_KEY_CONFLICT","SAME_KEY_CONFLICT","AVAILABILITY_EVIDENCE_MISSING",
                        "AVAILABILITY_AFTER_CUTOFF","AVAILABILITY_EVIDENCE_INVALID",
                        "AVAILABILITY_EVIDENCE_INVALID","AVAILABILITY_AFTER_CUTOFF",
                        "AVAILABILITY_TIME_ORDER_INVALID","SAME_KEY_CONFLICT","SAME_KEY_CONFLICT",
                        "CAPTURE_CONSISTENT_PENDING_DATA_AI","AVAILABILITY_EVIDENCE_INVALID",
                        "SAME_KEY_CONFLICT","SAME_KEY_CONFLICT","SESSION_NOT_CLOSED"]
            self.assertEqual([r["reason"] for r in ledger],expected)
            self.assertEqual(stored,[("CN","000001",days)])
            self.assertEqual(report["final_outcomes"],{"STORED_AUDIT_ONLY":1,"BASELINE_REJECTED":1,"GATE_REJECTED":15})
            self.assertEqual(report["baseline_unaccounted"],0)
            self.assertEqual(ledger[12]["final_status"],"BASELINE_REJECTED")
            self.assertTrue(M.load_daily(result / "date_review.sqlite3").empty)
            self.assertEqual(sha(src),sha(result/"original_input.csv"))
            print("HISTORICAL synthetic capture & duplicate actual import",json.dumps(report,sort_keys=True))
            # LIVE after close is insufficient without recorded availability.
            lp = G.DatePolicy(G.ImportMode.LIVE,FIXED)
            no_evidence = G.review_csv_dates(src,root,lp)
            nr, nl, nb = read_result(no_evidence)
            self.assertEqual(nb,[])
            self.assertEqual(nr["final_outcomes"]["GATE_REJECTED"],17)
            self.assertEqual(nl[0]["reason"],"AVAILABILITY_EVIDENCE_MISSING")
            # TEST may archive synthetic rows only; cannot attach faux provider evidence.
            tp = G.DatePolicy(G.ImportMode.TEST,FIXED,synthetic_fixture=True)
            with self.assertRaises(ValueError):
                G.review_csv_dates(src,root,tp,capture_manifest=cap)

    def test_snapshot_hash_binding_live_and_synthetic_strict_date(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            src=root/"live.csv"
            write_rows(src,[row("US","AAPL","2026-12-30"),row("US","MSFT","2026-12-30"),
                            row("US","NVDA","2026-12-30"),row("CN","000001","2026-02-30")])
            lp=G.DatePolicy(G.ImportMode.LIVE,FIXED)
            cap=capture_fixture(src,lp,changes={
                2:{"snapshot_sha256":"0"*64},
                3:{"captured_at":"2026-12-31T07:00:00Z"}})
            result=G.review_csv_dates(src,root,lp,capture_manifest=cap)
            report,ledger,stored=read_result(result)
            self.assertEqual(stored,[("US","AAPL","2026-12-30")])
            self.assertEqual([r["reason"] for r in ledger],[
                "CAPTURE_CONSISTENT_PENDING_DATA_AI","AVAILABILITY_EVIDENCE_INVALID",
                "AVAILABILITY_TIME_ORDER_INVALID","INVALID_ISO_DATE"])
            tp=G.DatePolicy(G.ImportMode.TEST,FIXED,synthetic_fixture=True)
            test=G.review_csv_dates(src,root,tp)
            _,test_ledger,_=read_result(test)
            self.assertEqual(test_ledger[3]["reason"],"INVALID_ISO_DATE")
            self.assertEqual(test_ledger[3]["final_status"],"GATE_REJECTED")
            cap.write_text('{"1":{},"1":{}}')
            with self.assertRaises(ValueError):
                G.review_csv_dates(src,root,lp,capture_manifest=cap)
            print("LIVE capture snapshot hash & future observed bound; TEST strict date; duplicate JSON rejected")

    def test_malformed_csv_never_publishes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            src = root / "bad.csv"
            p = G.DatePolicy(G.ImportMode.LIVE, FIXED)
            for fixture in [
                "market,market,symbol,date,open,high,low,close,volume\nCN,CN,000001,2026-12-30,10,11,9,10,100\n",
                ",".join(FIELDS) + "\nCN,000001,2026-12-30,10,11,9,10,100,SYNTHETIC,none,overflow\n",
                ",".join(FIELDS) + "\n",
            ]:
                src.write_text(fixture, encoding="utf-8")
                initial = sha(src)
                with self.assertRaises(ValueError):
                    G.review_csv_dates(src, root, p)
                self.assertEqual(sha(src), initial)
                self.assertEqual(set(root.iterdir()), {src})
            print("PASS malformed input fail-closed: no review DB created")


if __name__ == "__main__":
    unittest.main(verbosity=2)

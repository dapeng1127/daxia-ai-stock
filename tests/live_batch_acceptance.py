"""Live acceptance checks: exact first 100 discovered symbols per desktop market.

No dummy quotes, no substitutions for failed symbols. Outputs only metadata and
counts, not market-data files. Offline scan uses a temporary local database with
outbound Python network connections blocked. Run from repo root:
  python tests/live_batch_acceptance.py CN
  python tests/live_batch_acceptance.py US
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import traceback
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pandas as pd
from daxia.market_data import connect, import_csv
from daxia.market_fetch import (
    _symbols, discover_and_register_symbols, market_data_health,
    update_existing_symbols,
)
from daxia.scanner import scan_market
from daxia.alerts import run_alerts
from daxia.observer import classify, update_pool, get_pool, export_pool

SIZE = 100
MINIMUM = 100

def require(test, message):
    if not test:
        raise AssertionError(message)

def code_regression(directory):
    # This fixture verifies only symbol formatting, not live data availability.
    csv = directory / "identity.csv"
    db = directory / "identity.sqlite"
    csv.write_text(
        "date,symbol,market,open,high,low,close,volume\n"
        "2026-01-02,000001,CN,10,11,9,10.5,1000\n",
        encoding="utf-8",
    )
    result, _ = import_csv(csv, db)
    with connect(db) as con:
        symbols = con.execute("SELECT symbol FROM daily_bars").fetchall()
    require(result["inserted"] == 1 and symbols == [("000001",)],
            "Leading-zero stock identifier was corrupted")

def seed_cn_benchmark(db, report):
    # Independent diagnostic population, never treated as full-market discovery.
    # Source: CSI official index constituent listing via documented AKShare API.
    import akshare as ak
    try:
        frame = ak.index_stock_cons_csindex(symbol="000985")
        codes = frame["成分券代码"].astype(str).str.strip()
        names = frame["成分券名称"].astype(str)
        valid = {s: n for s, n in zip(codes, names)
                 if len(s) == 6 and s.isdigit() and s.startswith(("0","3","6","92"))}
        require(len(valid) >= 4000, "CSI All Share directory incomplete")
        sample = (sorted(s for s in valid if s.startswith("6"))[:45] +
                  sorted(s for s in valid if s.startswith(("0","3")))[:45] +
                  sorted(s for s in valid if s.startswith("92"))[:10])
        require(len(sample) == SIZE, "CSI All Share diagnostic needs 45 SH, 45 SZ, 10 BJ")
        report["benchmark_list_source"] = "CSI All Share (000985) constituents via AKShare, NOT full-market universe"
        report["benchmark_population"] = len(valid)
        report["benchmark_composition"] = "45 SH, 45 SZ, 10 BJ"
    except Exception as all_share_error:
        report["all_share_list_error"] = str(all_share_error)
        frame = ak.index_stock_cons_weight_csindex(symbol="000300")
        require(frame is not None and not frame.empty, "CSI 300 constituent list unavailable")
        codes = frame["成分券代码"].astype(str).str.strip()
        names = frame["成分券名称"].astype(str)
        valid = {s: n for s, n in zip(codes, names)
                 if len(s) == 6 and s.isdigit()}
        sample = (sorted(s for s in valid if s.startswith("6"))[:50] +
                  sorted(s for s in valid if s.startswith(("0","3")))[:50])
        require(len(sample) == SIZE, "Benchmark did not supply 50 Shanghai and 50 Shenzhen constituents")
        report["benchmark_list_source"] = "CSI 300 constituents via AKShare"
        report["benchmark_population"] = len(valid)
        report["benchmark_composition"] = "50 SH, 50 SZ"
    report["benchmark_list_date"] = str(frame["日期"].astype(str).max())
    con = connect(db)
    try:
        con.executemany("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES(?,?,?,?,1)",
                        [("CN", s, valid[s], "CNY") for s in sample])
        con.commit()
    finally:
        con.close()
    return len(sample)

def verify_offline(db, market, covered, directory, report):
    directory.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg["alerts"]["database"] = str(directory / "alerts.sqlite")
    cfg["alerts"]["email"]["enabled"] = False
    pool = str(directory / "pool.sqlite")
    cfg["observation_pool"]["database"] = pool
    report["offline"] = "not_run"
    if covered:
        def blocked(*args, **kwargs):
            raise RuntimeError("Network use is forbidden during offline acceptance")
        with patch.object(socket.socket, "connect", blocked), \
             patch.object(socket.socket, "connect_ex", blocked), \
             patch.object(socket, "getaddrinfo", blocked):
            scanner = scan_market(db, cfg, fundamentals_path=str(directory / "absent.csv"),
                                  market_filter=market)
            require(not scanner.empty, "No scanner rows for downloaded history")
            actual_scan = set(scanner["symbol"])
            require(actual_scan == covered,
                    f"Scanner mismatch: {len(actual_scan)} rows, {len(covered)} covered")
            candidates, events, email = run_alerts(scanner, cfg)
            require(email["status"] == "disabled", "Unexpected external notification")
            update_pool(candidates, pool, cfg)
            expected = {str(r.symbol) for _, r in candidates.iterrows()
                        if classify(r, cfg) != "REJECT"
                        or cfg["observation_pool"].get("track_rejected", False)}
            saved = get_pool(pool)
            exported, history = export_pool(pool, directory / "exports")
            require(set(saved["symbol"]) == expected == set(exported["symbol"]),
                    "Default observation-pool membership/export mismatch")
            require((directory / "exports" / "observation_pool.csv").is_file()
                    and (directory / "exports" / "observation_history.csv").is_file(),
                    "Missing pool export files")
            report["scanned"] = len(scanner)
            report["default_observation_pool"] = len(saved)
            # Persist every classified row in a separate diagnostic database.
            # This verifies persistence even if the actual strategy has zero signals.
            cfg["observation_pool"]["track_rejected"] = True
            diagnostic_pool = str(directory / "diagnostic.sqlite")
            update_pool(candidates, diagnostic_pool, cfg)
            check = get_pool(diagnostic_pool)
            require(set(check["symbol"]) == covered,
                    "Diagnostic observation persistence mismatch")
            report["diagnostic_persisted"] = len(check)
            report["offline"] = "pass"


def run(market, report, benchmark=False):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code_regression(directory)
        report["identifier_regression"] = "pass"
        db = str(directory / "market.sqlite")
        if benchmark:
            report["benchmark_only"] = True
            report["discovery"] = seed_cn_benchmark(db, report)
        else:
            discovery = discover_and_register_symbols(db, market)
            report["discovery"] = discovery["registered_total"]
            report["discovery_source"] = discovery["source"]
        selected = [symbol for m, symbol, _ in _symbols(db) if m == market][:SIZE]
        report["selected"] = selected
        require(len(selected) == SIZE, f"Expected {SIZE} discovered symbols; got {len(selected)}")

        def progress(p):
            if p["current"] % 10 == 0 or p["current"] == SIZE:
                print(f'{market} progress {p["current"]}/{p["total"]}, '
                      f'updated {p["updated_symbols"]}, rejected/errors {p["failed_symbols"]}',
                      flush=True)

        # Same discovery, updater, batch size and throttling used by desktop.
        result = update_existing_symbols(db, market_filter=market, max_symbols=SIZE,
                                         progress_callback=progress)
        report["update"] = {k: result[k] for k in (
            "symbols", "updated_symbols", "rows_inserted", "rows_replaced",
            "retried_symbols", "failed_symbols", "errors")}
        report["health"] = market_data_health(db, market, MINIMUM)
        con = connect(db)
        try:
            rows = con.execute(
                "SELECT symbol,COUNT(*),MAX(date),MIN(date) FROM daily_bars "
                "WHERE market=? GROUP BY symbol", (market,)
            ).fetchall()
        finally:
            con.close()
        actual = {symbol: (count, latest, first) for symbol, count, latest, first in rows}
        covered = {s for s in selected if actual.get(s, (0, None))[0] >= MINIMUM}
        report["covered"] = len(covered)
        report["missing_or_short"] = [
            {"symbol": s, "bars": actual.get(s, (0, None, None))[0],
             "latest_date": actual.get(s, (0, None, None))[1],
             "first_date": actual.get(s, (0, None, None))[2]}
            for s in selected if s not in covered
        ]
        report["unexpected_symbols"] = sorted(set(actual) - set(selected))
        print(f"{market} usable history: {len(covered)}/{SIZE}", flush=True)

        verify_offline(db, market, covered, directory, report)

        # The exact original 100-symbol batch remains a distinct strict gate.
        # Add ten next discovered stocks to show qualified coverage without
        # hiding genuinely short-history listings or the original failure.
        if market == "US" and len(covered) < SIZE and result["updated_symbols"] == SIZE:
            supplemental = {"status": "fail", "purpose": "additional coverage, not substitution",
                            "first_batch_covered": len(covered)}
            report["supplemental"] = supplemental
            try:
                extra = [s for m, s, _ in _symbols(db) if m == market][SIZE:SIZE+10]
                supplemental["extra_selected"] = extra
                require(len(extra) == 10, "Need 10 additional discovered symbols")
                extra_result = update_existing_symbols(db, market_filter=market, max_symbols=10,
                                                       symbol_offset=SIZE, progress_callback=progress)
                supplemental["extra_update"] = {k: extra_result[k] for k in ("symbols","updated_symbols",
                                                        "rows_inserted","rows_replaced","errors")}
                con = connect(db)
                try:
                    combined = dict(con.execute("SELECT symbol,COUNT(*) FROM daily_bars WHERE market=? GROUP BY symbol",
                                                (market,)).fetchall())
                finally:
                    con.close()
                expected_all = set(selected + extra)
                qualified = {s for s in expected_all if combined.get(s,0) >= MINIMUM}
                supplemental["total_requested"] = len(expected_all)
                supplemental["total_updated"] = len(set(combined) & expected_all)
                supplemental["total_covered"] = len(qualified)
                supplemental["missing_or_short"] = [{"symbol":s,"bars":combined.get(s,0)} for s in sorted(expected_all-qualified)]
                require(not (set(combined)-expected_all), "Unexpected identifiers in extended sample")
                verify_offline(db, market, qualified, directory / "supplemental", supplemental)
                require(supplemental["total_updated"] == len(expected_all), "Supplemental quote failure")
                require(len(qualified) >= SIZE, "Fewer than 100 qualified symbols in combined sample")
                require(not result["errors"] and not extra_result["errors"], "Rejected rows remain")
                supplemental["status"] = "pass"
            except Exception as extra_error:
                supplemental["failure"] = f"{type(extra_error).__name__}: {extra_error}"
            print(f'US supplemental: {supplemental["status"]}; coverage {supplemental.get("total_covered",0)}/110; original gate unchanged', flush=True)

        require(result["symbols"] == SIZE and result["updated_symbols"] == SIZE,
                "Not all requested symbols were updated")
        require(not report["unexpected_symbols"], "Unexpected identifiers in database")
        require(len(covered) == SIZE, "Not all requested symbols have 100 valid daily bars")
        require(not result["errors"], "Updater recorded errors or rejected rows")
        require(report["offline"] == "pass", "Offline scan/pool not verified")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("market", choices=["CN", "US"])
    market = parser.parse_args().market
    report = {"market": market, "required_symbols": SIZE, "minimum_bars": MINIMUM,
              "status": "fail"}
    try:
        run(market, report)
        report["status"] = "pass"
    except Exception as exc:
        report["failure"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        if market == "CN" and report.get("identifier_regression") == "pass" and "discovery" not in report:
            print("Full-market list failed; running separately labeled broad index benchmark diagnostic.", flush=True)
            benchmark = {"market": "CN", "required_symbols": SIZE, "minimum_bars": MINIMUM,
                         "status": "fail", "benchmark_only": True}
            try:
                run("CN", benchmark, benchmark=True)
                benchmark["status"] = "pass"
            except Exception as diagnostic_error:
                benchmark["failure"] = f"{type(diagnostic_error).__name__}: {diagnostic_error}"
                traceback.print_exc()
            report["benchmark"] = benchmark
            print(f"CN benchmark: {benchmark['status']}; coverage {benchmark.get('covered', 0)}/100; "
                  f"offline {benchmark.get('offline', 'not_run')}. Full-market discovery still failed.", flush=True)
    finally:
        path = Path(f"acceptance-{market}.json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        update = report.get("update", {})
        print(f"{market}: {report['status']}; updated {update.get('updated_symbols', 0)}/100; "
              f"coverage {report.get('covered', 0)}/100; offline {report.get('offline', 'not_run')}")
        summary = os.getenv("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as out:
                out.write(f"## {market} batch acceptance: {report['status']}\n\n")
                out.write(f"- Updated: {update.get('updated_symbols', 0)}/100\n")
                out.write(f"- Coverage (100+ daily bars): {report.get('covered', 0)}/100\n")
                out.write(f"- Offline scan / pool: {report.get('offline', 'not_run')}\n")
                out.write(f"- Scan rows: {report.get('scanned', 0)}\n")
                out.write(f"- Actual strategy pool: {report.get('default_observation_pool', 0)}\n")
                if "failure" in report:
                    out.write(f"- Failure: {report['failure']}\n")
    return 0 if report["status"] == "pass" else 1

if __name__ == "__main__":
    raise SystemExit(main())

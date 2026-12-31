"""R4 Stage 3 opt-in date-review prototype. NOT a production importer.

Never changes the existing import_csv API or a caller's database. Every review
uses an exclusive new directory and a fresh isolated SQLite database; the
returned database is marked AUDIT_ONLY. No approval/unlock/publish path.
"""
from __future__ import annotations

import csv
import base64
import binascii
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
import hashlib
import io
from collections import defaultdict
import json
from pathlib import Path
import re
import shutil
import tempfile
from zoneinfo import ZoneInfo

from daxia.market_data import REQUIRED, connect, import_csv
from daxia.trading_calendar import (
    MARKET_SPECS,
    CalendarCoverageError,
    calendar_status,
    is_trading_day,
    session_close_time,
)

# Matches the conservative delay used by the baseline online fetch. For
# official early closes, the review measures from that session's close, not
# an assumed regular closing hour. Data AI must approve before any integration.
CLOSE_BUFFER_MINUTES = 15
SUPPORTED_MARKETS = frozenset({"CN", "US"})
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


class ImportMode(str, Enum):
    LIVE = "LIVE"
    HISTORICAL = "HISTORICAL"
    TEST = "TEST"


def _aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} requires a timezone-aware datetime")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class DatePolicy:
    mode: ImportMode
    observed_at: datetime
    replay_asof: datetime | None = None
    synthetic_fixture: bool = False

    def __post_init__(self):
        if not isinstance(self.mode, ImportMode):
            raise ValueError("explicit ImportMode enum required")
        observed = _aware_utc(self.observed_at, "observed_at")
        object.__setattr__(self, "observed_at", observed)
        if type(self.synthetic_fixture) is not bool:
            raise ValueError("synthetic_fixture must be a bool")
        if self.mode is ImportMode.HISTORICAL:
            if self.replay_asof is None:
                raise ValueError("HISTORICAL requires explicit replay_asof")
            replay = _aware_utc(self.replay_asof, "replay_asof")
            if replay > observed:
                raise ValueError("replay_asof cannot be later than observed_at")
            object.__setattr__(self, "replay_asof", replay)
        elif self.replay_asof is not None:
            raise ValueError("replay_asof is only valid for HISTORICAL")
        if self.synthetic_fixture != (self.mode is ImportMode.TEST):
            raise ValueError("TEST requires an explicit synthetic_fixture=True; other modes forbid it")

    @property
    def cutoff(self) -> datetime:
        return self.replay_asof if self.mode is ImportMode.HISTORICAL else self.observed_at


@dataclass(frozen=True)
class DateDecision:
    accepted: bool
    reason: str
    market: str
    session_date: str | None = None
    cutoff_local: str | None = None
    calendar_backend: str | None = None
    close_local: str | None = None
    earliest_eligible_local: str | None = None
    note: str | None = None

    def public_record(self) -> dict:
        return self.__dict__.copy()


def inspect_date(market_raw: str, date_raw: str, policy: DatePolicy) -> DateDecision:
    """Classify scheduled session eligibility only, not actual publication.
    Never use this helper alone as an import acceptance decision.
    Classify a date without altering it. Date means market-local session day,
    not a timestamp. All time comparisons use an explicit aware cutoff clock.

    TEST bypasses calendar/close checks only in this sealed review interface.
    It still enforces supported markets and a real ISO calendar date.
    """
    if not isinstance(policy, DatePolicy):
        raise TypeError("explicit DatePolicy required")
    market = market_raw.strip().upper() if isinstance(market_raw, str) else ""
    if market not in SUPPORTED_MARKETS:
        return DateDecision(False, "UNSUPPORTED_MARKET", market)
    if not isinstance(date_raw, str) or DATE_PATTERN.fullmatch(date_raw) is None:
        return DateDecision(False, "INVALID_ISO_DATE", market)
    try:
        day = date.fromisoformat(date_raw)
        zone = ZoneInfo(MARKET_SPECS[market]["timezone"])
        local = policy.cutoff.astimezone(zone)
    except (ValueError, OverflowError):
        return DateDecision(False, "INVALID_ISO_DATE", market)
    base = dict(market=market, session_date=day.isoformat(), cutoff_local=local.isoformat())
    if policy.mode is ImportMode.TEST:
        return DateDecision(True, "SYNTHETIC_ONLY", **base,
                            note="Calendar/close bypass for explicitly marked TEST; output AUDIT_ONLY")
    if day > local.date():
        return DateDecision(False, "FUTURE_SESSION_DATE", **base)
    if day.weekday() >= 5:
        return DateDecision(False, "NON_TRADING_DAY", **base, note="Weekend")
    try:
        # No permissive custom overrides or machine-date defaults. Require
        # the baseline's recognized official coverage; NYSE rules-only
        # fallback cannot verify extraordinary closures, so fail closed.
        status = calendar_status(market, as_of=day)
        base["calendar_backend"] = status.get("backend")
        if not status.get("official_calendar_loaded"):
            return DateDecision(False, "CALENDAR_UNVERIFIED", **base, note=status.get("warning"))
        if not is_trading_day(market, day):
            return DateDecision(False, "NON_TRADING_DAY", **base)
        close = datetime.combine(day, session_close_time(market, day), tzinfo=zone)
        eligible = close + timedelta(minutes=CLOSE_BUFFER_MINUTES)
        base.update(close_local=close.isoformat(), earliest_eligible_local=eligible.isoformat())
        if local < close:
            return DateDecision(False, "SESSION_NOT_CLOSED", **base)
        if local < eligible:
            return DateDecision(False, "CLOSE_BUFFER_PENDING", **base)
        return DateDecision(True, "SESSION_CLOSED", **base)
    except (CalendarCoverageError, OverflowError, ValueError, TypeError, OSError, KeyError) as exc:
        return DateDecision(False, "CALENDAR_UNVERIFIED", **base, note=f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        # Unexpected provider/calendar failures are not a basis to admit a row.
        return DateDecision(False, "CALENDAR_UNVERIFIED", **base, note=f"{type(exc).__name__}: {exc}")


def _parse_csv(data: bytes) -> tuple[list[str], list[list[str]], dict[str, int]]:
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader)
        keys = [c.strip().lower() for c in header]
        if any(not k for k in keys) or len(set(keys)) != len(keys):
            raise ValueError("empty or duplicate normalized CSV header")
        missing = set(REQUIRED) - set(keys)
        if missing:
            raise ValueError(f"missing required fields: {sorted(missing)}")
        rows = []
        for row in reader:
            if len(row) != len(header):
                raise ValueError(f"CSV record field count mismatch: {len(rows) + 1}")
            rows.append(row)
        if not rows:
            raise ValueError("empty CSV data")
    except (UnicodeDecodeError, StopIteration, csv.Error) as exc:
        raise ValueError(f"invalid CSV: {exc}") from exc
    return header, rows, {k: i for i, k in enumerate(keys)}


def _write_csv(path: Path, header, rows) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _instant(value: str) -> datetime:
    # Never interpret a bare date or timezone-less text as publication evidence.
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("explicit timestamp required")
    return _aware_utc(datetime.fromisoformat(value.replace("Z", "+00:00")), "evidence time")


def _strict_json(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate JSON key")
            result[k] = v
        return result
    return json.loads(raw, object_pairs_hook=unique)


def _capture_for(number, row, header, index, decision, policy, manifest, archive):
    """Validate a supplied capture envelope and its SHA, not a vendor SLA.

    Capture timestamps/source-version authenticity still need independent Data AI
    verification. This candidate never claims verified provider availability.
    """
    if not decision.accepted:
        return False, decision.reason, None
    if policy.mode is ImportMode.TEST:
        return True, "SYNTHETIC_ONLY", None
    ref = manifest.get(str(number))
    if not ref:
        return False, "AVAILABILITY_EVIDENCE_MISSING", None
    try:
        if not isinstance(ref, dict):
            raise ValueError("invalid reference")
        digest = ref["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid SHA")
        raw = archive[digest]
        if _sha(raw) != digest:
            raise ValueError("capture SHA mismatch")
        capture = _strict_json(raw)
        if capture["status"] != "OBSERVED_CAPTURE_PENDING_DATA_AI":
            raise ValueError("unrecognized capture status")
        if capture["original_fields"] != dict(zip(header, row)):
            raise ValueError("capture payload differs from exact input row")
        # Preserve an immutable captured source extract (CSV). This bounds
        # availability by the supplied capture, not by an inferred vendor SLA.
        captured = base64.b64decode(capture["snapshot_csv_base64"], validate=True)
        if _sha(captured) != capture["snapshot_sha256"]:
            raise ValueError("snapshot CSV hash mismatch")
        snap_header, snap_rows, _ = _parse_csv(captured)
        if snap_header != header or row not in snap_rows:
            raise ValueError("snapshot CSV does not contain exact row")
        source = row[index["source"]] if "source" in index else ""
        adjustment = row[index["adjustment"]] if "adjustment" in index else ""
        if not source.strip() or capture["source"] != source or adjustment not in {"qfq", "hfq", "none"} or capture["adjustment"] != adjustment:
            raise ValueError("source/adjustment edition missing or mismatched")
        edition = capture["edition"]
        if not isinstance(edition, str) or not edition.strip():
            raise ValueError("source release edition missing")
        bar = _instant(capture["bar_available_at"])
        revision = _instant(capture["revision_available_at"])
        seen = _instant(capture["captured_at"])
        close = _instant(decision.close_local)
        if not close <= bar <= revision <= seen <= policy.observed_at:
            return False, "AVAILABILITY_TIME_ORDER_INVALID", {"sha256": digest, **capture}
        if bar > policy.cutoff or revision > policy.cutoff or seen > policy.cutoff:
            return False, "AVAILABILITY_AFTER_CUTOFF", {"sha256": digest, **capture}
        # A provider-announced timestamp may predate a preserved capture, but
        # never use it to establish eligibility before we actually observed it.
        return True, "CAPTURE_CONSISTENT_PENDING_DATA_AI", {"sha256": digest, **capture}
    except (KeyError, TypeError, ValueError, OverflowError, binascii.Error) as exc:
        return False, "AVAILABILITY_EVIDENCE_INVALID", {"error": str(exc)}


def _load_capture_manifest(manifest_path):
    if manifest_path is None:
        return b"", {}, {}
    path = Path(manifest_path)
    raw = path.read_bytes()
    manifest = _strict_json(raw)
    if not isinstance(manifest, dict):
        raise ValueError("capture manifest must map 1-based record numbers to hashes")
    archive = {}
    for ref in manifest.values():
        if isinstance(ref, dict):
            digest = ref.get("sha256")
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                blob = path.parent / "captures" / (digest + ".json")
                if blob.is_file():
                    archive[digest] = blob.read_bytes()
    return raw, manifest, archive


def _seal_candidate(db: Path, summary: dict, stored_csv: Path) -> int:
    """Archive raw candidate rows then set existing R4 AUDIT_ONLY marker.
    The source gate rejects normal scanning and import/update on returned DB.
    """
    con = connect(db)
    try:
        rows = con.execute(
            "SELECT market,symbol,date,open,high,low,close,volume,turnover,currency,adjustment,source "
            "FROM daily_bars ORDER BY market,symbol,date"
        )
        header = [col[0] for col in rows.description]
        raw = rows.fetchall()
        _write_csv(stored_csv, header, raw)
        con.execute("BEGIN IMMEDIATE")
        con.execute("CREATE TABLE r4_migration_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        con.executemany("INSERT INTO r4_migration_metadata VALUES(?,?)", [
            ("scope", "AUDIT_ONLY"),
            ("external_identity_status", "PENDING_DATA_AI_VALIDATION"),
            ("candidate_type", "R4_STAGE3_DATE_REVIEW"),
            ("import_mode", summary["mode"]),
            ("source_sha256", summary["source_sha256"]),
            ("synthetic_fixture", str(summary["synthetic_fixture"]).lower()),
        ])
        con.commit()
        return len(raw)
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def review_csv_dates(csv_path, review_root, policy: DatePolicy, *, capture_manifest=None) -> Path:
    """Run date gate then baseline import_csv on a fresh, exclusive review DB.

    No db_path argument; all outputs are uniquely generated under review_root.
    Original bytes, exact source-capture envelopes and per-row final outcomes are retained;
    LIVE/HISTORICAL require actual supplied capture evidence, never estimate from close.
    Capture evidence remains unauthenticated pending independent Data AI validation;
    downstream baseline validation remains separate and is not a replacement
    for the approved-but-unmerged Stage 2 numeric/duplicate candidate.
    Returns an AUDIT_ONLY review directory, never a production database.
    Exceptions leave no published candidate.
    """
    if not isinstance(policy, DatePolicy):
        raise TypeError("explicit DatePolicy required")
    source = Path(csv_path)
    data = source.read_bytes()
    header, rows, index = _parse_csv(data)
    manifest_bytes, manifest, archive = _load_capture_manifest(capture_manifest)
    if policy.mode is ImportMode.TEST and capture_manifest is not None:
        raise ValueError("TEST cannot impersonate capture evidence")
    valid_records = {str(n) for n in range(1, len(rows)+1)}
    if any(k not in valid_records for k in manifest):
        raise ValueError("capture manifest contains unknown input row")
    root = Path(review_root)
    if not root.is_dir():
        raise ValueError("review_root must be an existing explicit directory")
    summary = {
        "schema": "R4_STAGE3_DATE_REVIEW_V2",
        "scope": "AUDIT_ONLY",
        "mode": policy.mode.value,
        "synthetic_fixture": policy.synthetic_fixture,
        "observed_at_utc": policy.observed_at.isoformat(),
        "cutoff_utc": policy.cutoff.isoformat(),
        "close_buffer_minutes": CLOSE_BUFFER_MINUTES,
        "source_sha256": _sha(data),
        "source_name": source.name,
        "received": len(rows),
        "date_pass": 0,
        "date_rejected": 0,
        "reason_counts": {},
        "availability_evidence_status": "PENDING_DATA_AI" if policy.mode is not ImportMode.TEST else "SYNTHETIC_ONLY",
        "capture_manifest_sha256": _sha(manifest_bytes) if manifest_bytes else None,
    }
    with tempfile.TemporaryDirectory(prefix=".stage3-date-staging-", dir=root) as temp:
        staging = Path(temp)
        (staging / "original_input.csv").write_bytes(data)
        if manifest_bytes:
            (staging / "capture_manifest.json").write_bytes(manifest_bytes)
            (staging / "captures").mkdir()
            for digest, blob in archive.items():
                (staging / "captures" / (digest + ".json")).write_bytes(blob)
        ledger = []
        passed = []
        groups = defaultdict(list)
        for number, row in enumerate(rows, 1):
            key = tuple(row[index[c]].strip().upper() for c in ("market", "symbol", "date"))
            groups[key].append(number)
        conflicts = set()
        for group in groups.values():
            # Compare exact original row bytes/cells and source-release identity.
            # Conservative: differing formatting also quarantines the key.
            payloads = {tuple(rows[n-1]) for n in group}
            editions = set()
            for n in group:
                try:
                    cap = _strict_json(archive[manifest[str(n)]["sha256"]])
                    editions.add((cap["source"], cap["adjustment"], cap["edition"]))
                except (KeyError, ValueError, TypeError):
                    pass
            if len(payloads) > 1 or len(editions) > 1:
                conflicts.update(group)
        kept = set()
        # Cache repeated market/date decisions (e.g. large cross-section).
        decisions = {}
        for number, row in enumerate(rows, 1):
            key = (row[index["market"]], row[index["date"]])
            if key not in decisions:
                decisions[key] = inspect_date(*key, policy)
            decision = decisions[key]
            record = {
                "input_data_record": number, "original_fields": dict(zip(header, row)),
                **decision.public_record(),
            }
            record["date_reason"] = decision.reason
            record["date_accepted"] = decision.accepted
            eligible, reason, evidence = _capture_for(number, row, header, index, decision, policy, manifest, archive)
            record["capture"] = evidence
            record["availability_reason"] = reason
            key = tuple(row[index[c]].strip().upper() for c in ("market", "symbol", "date"))
            if number in conflicts:
                eligible, reason = False, "SAME_KEY_CONFLICT"
            elif eligible and key in kept:
                eligible, reason = False, "EXACT_DUPLICATE"
            record["accepted"] = eligible
            record["reason"] = reason
            ledger.append(record)
            summary["reason_counts"][reason] = summary["reason_counts"].get(reason, 0) + 1
            if eligible:
                kept.add(key)
                summary["date_pass"] += 1
                passed.append(row)
            else:
                summary["date_rejected"] += 1
        _write_csv(staging / "date_pass.csv", header, passed)
        db = staging / "date_review.sqlite3"
        if passed:
            stats, downstream_rejected = import_csv(staging / "date_pass.csv", db)
            downstream_rejected.to_csv(staging / "baseline_rejected.csv", index=False, encoding="utf-8-sig")
        else:
            # Baseline importer does not accept header-only CSV; no gate-passed
            # rows implies no baseline import, but create its empty schema.
            con = connect(db)
            con.close()
            stats = {"received": 0, "inserted": 0, "replaced": 0, "rejected": 0}
            _write_csv(staging / "baseline_rejected.csv", ["reject_reason"], [])
        summary["baseline_import"] = stats
        summary["baseline_unaccounted"] = (
            stats["received"] - stats["inserted"] - stats["replaced"] - stats["rejected"]
        )
        if summary["baseline_unaccounted"] or stats["replaced"]:
            raise RuntimeError("unexpected baseline duplicate/replacement accounting")
        summary["stored_rows"] = _seal_candidate(db, summary, staging / "stored_bars.csv")
        stored = set()
        with (staging / "stored_bars.csv").open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                stored.add(tuple(row[c] for c in ("market", "symbol", "date")))
        summary["stored_rows"] = len(stored)
        baseline_reasons = {}
        if passed:
            for item in downstream_rejected.to_dict("records"):
                key = tuple(str(item.get(c, "")).strip().upper() for c in ("market", "symbol", "date"))
                baseline_reasons[key] = str(item.get("reject_reason", "baseline validation rejected"))
        for record in ledger:
            fields = {k.strip().lower(): v for k, v in record["original_fields"].items()}
            key = tuple(fields[c].strip().upper() for c in ("market", "symbol", "date"))
            record["final_status"] = ("STORED_AUDIT_ONLY" if key in stored else "BASELINE_REJECTED") if record["accepted"] else "GATE_REJECTED"
            if record["final_status"] == "BASELINE_REJECTED":
                record["baseline_reason"] = baseline_reasons.get(key, "baseline rejected; see baseline_rejected.csv")
        outcomes = {status: sum(r["final_status"] == status for r in ledger)
                    for status in ("STORED_AUDIT_ONLY", "BASELINE_REJECTED", "GATE_REJECTED")}
        summary["final_outcomes"] = outcomes
        if outcomes != {"STORED_AUDIT_ONLY": stats["inserted"], "BASELINE_REJECTED": stats["rejected"], "GATE_REJECTED": summary["date_rejected"]}:
            raise RuntimeError("per-row final accounting mismatch")
        with (staging / "date_decisions.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            for record in ledger:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        if summary["received"] != summary["date_pass"] + summary["date_rejected"]:
            raise RuntimeError("date gate record accounting mismatch")
        if stats["received"] != summary["date_pass"]:
            raise RuntimeError("baseline import record accounting mismatch")
        if source.read_bytes() != data:
            raise ValueError("source CSV changed during review; no candidate published")
        summary["original_source_unchanged"] = True
        summary["database_sha256"] = _sha(db.read_bytes())
        (staging / "AUDIT_ONLY.txt").write_text(
            "R4 Stage 3 independent review only; no production import, scanner, update, migration or publication.\n"
            f"mode={summary['mode']} synthetic_fixture={str(summary['synthetic_fixture']).lower()}\n",
            encoding="utf-8",
        )
        (staging / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        # Publish only sealed artifacts. Never copy into or overwrite an
        # existing destination. mkdtemp creates a unique empty directory.
        result = Path(tempfile.mkdtemp(prefix="AUDIT_ONLY-date-review-", dir=root))
        try:
            for path in staging.iterdir():
                if path.is_dir():
                    shutil.copytree(path, result / path.name)
                else:
                    shutil.copy2(path, result / path.name)
        except Exception:
            shutil.rmtree(result)
            raise
    return result

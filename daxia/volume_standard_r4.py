"""Independent R4 *candidate*: audited CN daily volume conversion, not production.

The standalone ledger contains conversion evidence only. It is not a market
database, never migrates an existing file, and never grants security identity.
Raw volume strings and a source artifact digest/row locator must be captured
before float coercion. Caller must retain the original artifact separately.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, Context, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

CONTRACT_VERSION = "r4-cn-volume-v2"
APPLICATION_ID = 0x44565833
SCHEMA_VERSION = 2
MAX_SHARES = 2**63 - 1  # SQLite signed INTEGER, exact; never use REAL
SOURCE_DOCUMENTATION = "https://akshare.akfamily.xyz/data/stock/stock_quote.html"
# Exact adapter/endpoint labels at the audited baseline; never infer by substring.
_SOURCE_RULES = {
    "Eastmoney via AKShare": ("eastmoney", "stock_zh_a_hist_em", "hand", 100),
    "Sina via AKShare fallback": ("sina", "stock_zh_a_hist_sina", "share", 1),
    "Sina via AKShare": ("sina", "stock_zh_a_hist_sina", "share", 1),
}
_NUMBER = re.compile(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE]([+-]?[0-9]{1,3}))?\Z")
_CODE = re.compile(r"[0-9]{6}\Z")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)


class VolumeContractError(ValueError):
    """Rejected input; raw evidence must remain outside the accepted ledger."""


class VolumeLedgerError(ValueError):
    """Wrong database or unresolved conflict; no overwrite is permitted."""


class VolumeRecordConflict(VolumeLedgerError):
    """Explicit row conflict; batch may account for it without hiding DB errors."""


def artifact_sha256(payload: bytes) -> str:
    """Hash the exact independently archived source bytes, before parsing."""
    if not isinstance(payload, bytes):
        raise VolumeContractError("source artifact must be exact bytes")
    return hashlib.sha256(payload).hexdigest()


def _digest(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                   allow_nan=False).encode("utf-8")
    ).hexdigest()


def _label(value, name, limit=256):
    if (not isinstance(value, str) or not value or len(value) > limit
            or value != value.strip() or not value.isprintable()):
        raise VolumeContractError(f"{name} must be explicit bounded printable text")
    return value


@dataclass(frozen=True)
class RawVolume:
    """One new, explicitly identified provider observation, not a converted bar."""
    market: str
    symbol: str
    date: str
    source: str
    source_endpoint: str
    source_volume: str
    source_volume_unit: str
    captured_at: str
    source_artifact_sha256: str
    source_row_locator: str
    adjustment: str
    adjustment_version: str
    # Optional fields are distinct; null is explicit, never an implicit zero.
    source_amount: str | None = None
    source_amount_unit: str | None = None
    source_turnover_rate: str | None = None
    source_turnover_rate_unit: str | None = None
    source_schema_sha256: str | None = None
    source_row_fields_sha256: str | None = None


@dataclass(frozen=True)
class ProviderContext:
    """Explicit metadata from request/archive; provider row labels remain distinct."""
    market: str
    symbol: str
    date: str
    source: str
    source_endpoint: str
    captured_at: str
    source_artifact_sha256: str
    source_row_locator: str
    adjustment: str
    adjustment_version: str


_PROVIDER_FIELDS = {
    "eastmoney": {
        "allowed": frozenset(("日期", "股票代码", "开盘", "收盘", "最高", "最低",
                              "成交量", "成交额", "振幅", "涨跌幅", "涨跌额", "换手率")),
        "required": frozenset(("日期", "股票代码", "成交量")),
        "date": "日期", "symbol": "股票代码", "volume": "成交量", "amount": "成交额",
        "turnover_rate": "换手率", "turnover_unit": "percent",
    },
    "sina": {
        "allowed": frozenset(("date", "open", "high", "low", "close", "volume",
                              "amount", "outstanding_share", "turnover")),
        "required": frozenset(("date", "volume")),
        "date": "date", "symbol": None, "volume": "volume", "amount": "amount",
        "turnover_rate": "turnover", "turnover_unit": "ratio",
    },
}


def map_provider_row(context: ProviderContext, fields) -> RawVolume:
    """Map exact source labels, not positional columns or pandas rename collisions.

    Supply an iterable of (label, original token-or-None) pairs from a lossless
    decoder. Dict/Mapping input is rejected because duplicate labels may have
    already been discarded. Unknown label/schema drift and any duplicate label
    (even identical) are intentionally fail-closed. Amount and turnover rate may
    be absent/null, never silently substituted for one another.
    """
    if type(context) is not ProviderContext:
        raise VolumeContractError("explicit ProviderContext required")
    for name in context.__dataclass_fields__:
        _label(getattr(context, name), name)
    if not isinstance(fields, (list, tuple)):
        raise VolumeContractError("lossless list/tuple of provider field pairs required")
    rule = _SOURCE_RULES.get(context.source)
    if rule is None or context.source_endpoint != rule[1]:
        raise VolumeContractError("unknown or mismatched provider endpoint")
    provider, _, unit, _ = rule
    schema = _PROVIDER_FIELDS[provider]
    row = {}
    for pair in fields:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise VolumeContractError("invalid provider field pair")
        label, token = pair
        _label(label, "provider field label")
        if label in row:
            raise VolumeContractError(f"duplicate provider label: {label}")
        if label not in schema["allowed"]:
            raise VolumeContractError(f"unknown provider label: {label}")
        if token is not None:
            _label(token, label, 128)
        row[label] = token
    missing = schema["required"] - set(row)
    if missing or any(row[k] is None for k in schema["required"]):
        raise VolumeContractError("required provider fields missing/null")
    if row[schema["date"]] != context.date:
        raise VolumeContractError("provider date differs from request provenance")
    symbol_label = schema["symbol"]
    if symbol_label is not None and row[symbol_label] != context.symbol:
        raise VolumeContractError("provider symbol differs from request provenance")
    amount = row.get(schema["amount"])
    rate = row.get(schema["turnover_rate"])
    raw = RawVolume(
        **asdict(context), source_volume=row[schema["volume"]], source_volume_unit=unit,
        source_amount=amount, source_amount_unit="CNY" if amount is not None else None,
        source_turnover_rate=rate,
        source_turnover_rate_unit=schema["turnover_unit"] if rate is not None else None,
        source_schema_sha256=_digest({"provider": provider, "labels": sorted(row)}),
        source_row_fields_sha256=_digest(row),
    )
    # Validate before returning, including nonfinite or malformed optional numerics.
    convert_volume(raw)
    return raw


@dataclass(frozen=True)
class VolumeConversion:
    """One full accepted conversion record. Int volume_shares is exact."""
    market: str
    symbol: str
    date: str
    source: str
    source_endpoint: str
    source_volume: str
    source_volume_unit: str
    captured_at: str
    source_artifact_sha256: str
    source_row_locator: str
    adjustment: str
    adjustment_version: str
    source_amount: str | None
    source_amount_unit: str | None
    source_turnover_rate: str | None
    source_turnover_rate_unit: str | None
    source_schema_sha256: str | None
    source_row_fields_sha256: str | None
    provider: str
    captured_at_utc: str
    volume_shares: int
    conversion_factor: int
    conversion_rule: str
    conversion_version: str
    amount_cny: str | None
    turnover_rate_ratio: str | None
    turnover_rate_factor: str | None
    provenance_locator_sha256: str
    source_identity_sha256: str
    conversion_identity_sha256: str
    source_record_sha256: str
    record_sha256: str


def _exact_nonnegative(token, name):
    _label(token, name, 128)
    match = _NUMBER.fullmatch(token)
    if not match or (match.group(1) is not None and abs(int(match.group(1))) > 100):
        raise VolumeContractError(f"{name} must be a bounded nonnegative finite decimal token")
    value = Decimal(token)
    if not value.is_finite() or value < 0:
        raise VolumeContractError(f"{name} must be finite and nonnegative")
    return value


def _canonical_decimal(value):
    """Canonical exact base-10 TEXT, not float/SQLite REAL or rounded cents."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if value == 0 else text


def _optional_decimal(token, unit, required_unit, factor, name):
    if token is None:
        if unit is not None:
            raise VolumeContractError(f"{name} unit supplied without source value")
        return None
    if unit != required_unit:
        raise VolumeContractError(f"{name} source unit mismatch")
    value = _exact_nonnegative(token, name)
    with localcontext(Context(prec=256, Emin=-999, Emax=999)):
        return _canonical_decimal(value * factor)


def convert_volume(raw: RawVolume) -> VolumeConversion:
    """Convert exactly once from an explicit source token/unit to shares.

    Unknown source, wrong endpoint/unit, unrealistically large numeric inputs,
    negative/non-finite/fractional-share values or ambiguous provenance fail
    closed. A previously converted record is not a valid input.
    """
    if type(raw) is not RawVolume:
        raise VolumeContractError("only RawVolume accepted; do not re-convert a converted record")
    optional = {"source_amount", "source_amount_unit", "source_turnover_rate",
                "source_turnover_rate_unit", "source_schema_sha256", "source_row_fields_sha256"}
    for name in RawVolume.__dataclass_fields__:
        if name not in optional:
            _label(getattr(raw, name), name, 128 if name == "source_volume" else 256)
    if (raw.source_schema_sha256 is None) != (raw.source_row_fields_sha256 is None):
        raise VolumeContractError("provider schema/row digests must both be present or both absent")
    for digest in (raw.source_schema_sha256, raw.source_row_fields_sha256):
        if digest is not None and (not isinstance(digest, str) or not _SHA.fullmatch(digest)):
            raise VolumeContractError("provider schema/row digest must be lowercase SHA256 hex")
    if raw.market != "CN" or not _CODE.fullmatch(raw.symbol):
        raise VolumeContractError("CN six-digit syntax required; no padding/identity inference")
    if not _DATE.fullmatch(raw.date):
        raise VolumeContractError("date must be YYYY-MM-DD; calendar gate is separate")
    try:
        date.fromisoformat(raw.date)
    except ValueError as exc:
        raise VolumeContractError("invalid date") from exc
    rule = _SOURCE_RULES.get(raw.source)
    if rule is None:
        raise VolumeContractError("unknown source; no guessed conversion")
    provider, endpoint, unit, factor = rule
    if raw.source_endpoint != endpoint or raw.source_volume_unit != unit:
        raise VolumeContractError("source endpoint/unit mismatch; no guessed conversion")
    if raw.adjustment not in {"qfq", "hfq", "none"}:
        raise VolumeContractError("adjustment provenance must be explicit; no adjustment inferred")
    if not _SHA.fullmatch(raw.source_artifact_sha256):
        raise VolumeContractError("source_artifact_sha256 must be lowercase SHA256 hex")
    if not _TIME.fullmatch(raw.captured_at):
        raise VolumeContractError("captured_at must be timezone-aware ISO8601 seconds")
    try:
        capture = datetime.fromisoformat(raw.captured_at.replace("Z", "+00:00"))
        capture_utc = capture.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError) as exc:
        raise VolumeContractError("invalid captured_at") from exc
    # Bounded exact ASCII number token. Refuse floats or implicit type coercion.
    source_volume = _exact_nonnegative(raw.source_volume, "source volume")
    with localcontext(Context(prec=256, Emin=-999, Emax=999)):
        # Separate explicit Decimal context avoids inherited precision/traps.
        value = source_volume * factor
        if not value.is_finite() or value < 0 or value > MAX_SHARES:
            raise VolumeContractError("volume outside exact signed INTEGER range")
        if value != value.to_integral_value():
            raise VolumeContractError("fractional shares not accepted; no rounding")
        shares = int(value)
    amount = _optional_decimal(raw.source_amount, raw.source_amount_unit, "CNY",
                               Decimal("1"), "source amount")
    rate_unit = _PROVIDER_FIELDS[provider]["turnover_unit"]
    rate_factor = Decimal("0.01") if rate_unit == "percent" else Decimal("1")
    rate = _optional_decimal(raw.source_turnover_rate, raw.source_turnover_rate_unit,
                             rate_unit, rate_factor, "source turnover rate")
    raw_payload = asdict(raw)
    # Raw artifact digest+row locator is stable even if a requester relabels
    # provider, market, symbol, date, or adjustment. Never reuse it to alter facts.
    stable = {"source_artifact_sha256": raw.source_artifact_sha256,
              "source_row_locator": raw.source_row_locator}
    locator = _digest(stable)
    identity = _digest({
        **stable, "market": raw.market, "symbol": raw.symbol, "date": raw.date,
        "provider": provider, "source": raw.source, "source_endpoint": endpoint,
    })
    conversion_identity = _digest({
        "source_identity_sha256": identity, "adjustment": raw.adjustment,
        "adjustment_version": raw.adjustment_version, "conversion_version": CONTRACT_VERSION,
    })
    payload = {
        **raw_payload, "provider": provider, "captured_at_utc": capture_utc,
        "volume_shares": shares, "conversion_factor": factor,
        "conversion_rule": f"{unit}*{factor}->share",
        "conversion_version": CONTRACT_VERSION, "amount_cny": amount,
        "turnover_rate_ratio": rate,
        "turnover_rate_factor": _canonical_decimal(rate_factor) if rate is not None else None,
        "provenance_locator_sha256": locator, "source_identity_sha256": identity,
        "conversion_identity_sha256": conversion_identity,
        "source_record_sha256": _digest(raw_payload),
    }
    return VolumeConversion(**payload, record_sha256=_digest(payload))


@dataclass(frozen=True)
class BatchOutcome:
    index: int
    status: str
    record: VolumeConversion | None
    reason: str | None
    raw: RawVolume | None


@dataclass(frozen=True)
class VolumeBatchResult:
    attempted: int
    inserted: int
    duplicate: int
    rejected: int
    outcomes: tuple[BatchOutcome, ...]


# Distinct schema. Existing R4 guard also recognizes the pending audit marker;
# never point the application at this file (current connect() creates tables).
_SCHEMA = """
CREATE TABLE r4_volume_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE r4_migration_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE volume_conversion_records(
    record_sha256 TEXT PRIMARY KEY,
    provenance_locator_sha256 TEXT NOT NULL UNIQUE,
    source_identity_sha256 TEXT NOT NULL UNIQUE,
    conversion_identity_sha256 TEXT NOT NULL UNIQUE,
    source_record_sha256 TEXT NOT NULL,
    market TEXT NOT NULL CHECK(market='CN'),
    symbol TEXT NOT NULL CHECK(length(symbol)=6 AND symbol NOT GLOB '*[^0-9]*'),
    date TEXT NOT NULL,
    provider TEXT NOT NULL,
    source TEXT NOT NULL,
    source_endpoint TEXT NOT NULL,
    source_volume TEXT NOT NULL CHECK(typeof(source_volume)='text'),
    source_volume_unit TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    source_artifact_sha256 TEXT NOT NULL,
    source_row_locator TEXT NOT NULL,
    adjustment TEXT NOT NULL CHECK(adjustment IN ('qfq','hfq','none')),
    adjustment_version TEXT NOT NULL,
    source_amount TEXT,
    source_amount_unit TEXT,
    source_turnover_rate TEXT,
    source_turnover_rate_unit TEXT,
    source_schema_sha256 TEXT,
    source_row_fields_sha256 TEXT,
    amount_cny TEXT CHECK(amount_cny IS NULL OR typeof(amount_cny)='text'),
    turnover_rate_ratio TEXT CHECK(turnover_rate_ratio IS NULL OR typeof(turnover_rate_ratio)='text'),
    turnover_rate_factor TEXT,
    volume_shares INTEGER NOT NULL CHECK(typeof(volume_shares)='integer' AND volume_shares>=0),
    conversion_factor INTEGER NOT NULL,
    conversion_rule TEXT NOT NULL,
    conversion_version TEXT NOT NULL CHECK(conversion_version='r4-cn-volume-v2'),
    CHECK((source_amount IS NULL AND source_amount_unit IS NULL AND amount_cny IS NULL)
       OR (source_amount IS NOT NULL AND source_amount_unit IS NOT NULL AND source_amount_unit='CNY' AND amount_cny IS NOT NULL)),
    CHECK((source_turnover_rate IS NULL AND source_turnover_rate_unit IS NULL AND turnover_rate_ratio IS NULL AND turnover_rate_factor IS NULL)
       OR (source_turnover_rate IS NOT NULL AND source_turnover_rate_unit IS NOT NULL AND turnover_rate_ratio IS NOT NULL AND turnover_rate_factor IS NOT NULL
           AND ((provider='eastmoney' AND source_turnover_rate_unit='percent' AND turnover_rate_factor='0.01')
             OR (provider='sina' AND source_turnover_rate_unit='ratio' AND turnover_rate_factor='1')))),
    CHECK((source_schema_sha256 IS NULL AND source_row_fields_sha256 IS NULL)
       OR (source_schema_sha256 IS NOT NULL AND source_row_fields_sha256 IS NOT NULL)),
    CHECK((provider='eastmoney' AND source='Eastmoney via AKShare'
           AND source_endpoint='stock_zh_a_hist_em' AND source_volume_unit='hand'
           AND conversion_factor=100 AND conversion_rule='hand*100->share')
       OR (provider='sina' AND source IN ('Sina via AKShare fallback','Sina via AKShare')
           AND source_endpoint='stock_zh_a_hist_sina' AND source_volume_unit='share'
           AND conversion_factor=1 AND conversion_rule='share*1->share'))
);
CREATE INDEX volume_review_key ON volume_conversion_records
    (market,symbol,date,provider,source_endpoint,adjustment,adjustment_version);
CREATE TRIGGER volume_records_no_updates BEFORE UPDATE ON volume_conversion_records
BEGIN SELECT RAISE(ABORT,'conversion ledger is append-only'); END;
CREATE TRIGGER volume_records_no_deletes BEFORE DELETE ON volume_conversion_records
BEGIN SELECT RAISE(ABORT,'conversion ledger is append-only'); END;
CREATE TRIGGER volume_metadata_no_updates BEFORE UPDATE ON r4_volume_metadata
BEGIN SELECT RAISE(ABORT,'conversion ledger metadata is immutable'); END;
CREATE TRIGGER volume_metadata_no_deletes BEFORE DELETE ON r4_volume_metadata
BEGIN SELECT RAISE(ABORT,'conversion ledger metadata is immutable'); END;
CREATE TRIGGER migration_metadata_no_updates BEFORE UPDATE ON r4_migration_metadata
BEGIN SELECT RAISE(ABORT,'conversion ledger metadata is immutable'); END;
CREATE TRIGGER migration_metadata_no_deletes BEFORE DELETE ON r4_migration_metadata
BEGIN SELECT RAISE(ABORT,'conversion ledger metadata is immutable'); END;
"""
_META = {"kind": "STANDALONE_VOLUME_CONVERSION_CANDIDATE", "contract_version": CONTRACT_VERSION}
_GUARD = {"scope": "AUDIT_ONLY", "external_identity_status": "PENDING_DATA_AI_VALIDATION",
          "audit_kind": "VOLUME_CONVERSION_ONLY"}
_COLUMNS = tuple(VolumeConversion.__dataclass_fields__)
_REVIEW_KEY = ("market", "symbol", "date", "provider", "source_endpoint", "adjustment", "adjustment_version")


def _initialize(conn):
    conn.executescript(_SCHEMA)
    conn.executemany("INSERT INTO r4_volume_metadata VALUES(?,?)", _META.items())
    conn.executemany("INSERT INTO r4_migration_metadata VALUES(?,?)", _GUARD.items())
    conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    conn.commit()


def _objects(conn):
    return conn.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    ).fetchall()


def _guard(conn):
    if (conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise VolumeLedgerError("not a dedicated volume candidate ledger")
    ref = sqlite3.connect(":memory:")
    try:
        _initialize(ref)
        if [tuple(r) for r in _objects(conn)] != [tuple(r) for r in _objects(ref)]:
            raise VolumeLedgerError("standalone ledger schema mismatch; refusing mixed or modified database")
    finally:
        ref.close()
    if (dict(conn.execute("SELECT key,value FROM r4_volume_metadata")) != _META
            or dict(conn.execute("SELECT key,value FROM r4_migration_metadata")) != _GUARD):
        raise VolumeLedgerError("standalone ledger marker mismatch")


def _existing_regular_path(path):
    p = Path(path).absolute()
    try:
        info = p.lstat()
    except FileNotFoundError as exc:
        raise VolumeLedgerError("ledger must already exist; call create explicitly") from exc
    if not stat.S_ISREG(info.st_mode):
        raise VolumeLedgerError("ledger path must be a regular file, not a link")
    return p


class VolumeLedger:
    """Dedicated standalone evidence database; never opens a historical/audit DB RW.

    Existing ledger identity and exact schema are checked read-only before RW.
    Every accepted record is append-only. Cross-provider observations remain
    distinct evidence; multiple sources never create a merged security record.
    Physical file administrators are outside the trust boundary; preserve SHA
    manifests for tamper evidence. No scanner/production wiring is included.
    """
    def __init__(self, path, conn):
        self.path = path
        self._conn = conn
        self._conn.row_factory = sqlite3.Row

    @classmethod
    def create(cls, path):
        p = Path(path).absolute()
        # Exclusive creation, including refusal of zero-length existing files.
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise VolumeLedgerError("refusing any existing file; no migration") from exc
        os.close(fd)
        conn = sqlite3.connect(p.as_uri() + "?mode=rw", uri=True)
        try:
            _initialize(conn)
            _guard(conn)
        except Exception:
            conn.close()
            raise
        return cls(p, conn)

    @classmethod
    def open(cls, path):
        p = _existing_regular_path(path)
        # Reject historical or AUDIT_ONLY schema without creating any tables.
        try:
            # No concurrent recovery/write against an unrecognized file.
            if any(Path(str(p) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")):
                raise VolumeLedgerError("sidecar exists; explicit standalone review required")
            con = sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)
            try:
                _guard(con)
            finally:
                con.close()
        except sqlite3.Error as exc:
            raise VolumeLedgerError("not a recognized standalone ledger") from exc
        conn = sqlite3.connect(p.as_uri() + "?mode=rw", uri=True)
        try:
            _guard(conn)
        except Exception:
            conn.close()
            raise
        return cls(p, conn)

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _validate_persisted(self, row):
        # Re-derive full record from exact stored raw evidence to detect drift.
        record = VolumeConversion(**{col: row[col] for col in _COLUMNS})
        raw = RawVolume(**{col: row[col] for col in RawVolume.__dataclass_fields__})
        try:
            expected = convert_volume(raw)
        except VolumeContractError as exc:
            raise VolumeLedgerError("stored source evidence fails validation; stop review") from exc
        if record != expected:
            raise VolumeLedgerError("stored conversion record fails re-derivation")
        return record

    def append(self, raw: RawVolume) -> tuple[str, VolumeConversion]:
        """Return (inserted|duplicate, record); any unresolved conflict fails.

        Stable locator = archived artifact SHA + row locator (unique even under
        relabeling). Source identity adds market/symbol/date/source/endpoint;
        conversion identity adds adjustment/version/rule version. Replaying an
        identical canonical record returns duplicate; a changed label on the
        same artifact row fails. Independent source artifacts with conflicting
        quantity/amount/turnover under the same provider/date/version fail,
        while a distinct revision version is separate evidence, not approval.
        """
        converted = convert_volume(raw)
        fields = asdict(converted)
        con = self._conn
        try:
            con.execute("BEGIN IMMEDIATE")
            _guard(con)
            old = con.execute(
                "SELECT * FROM volume_conversion_records WHERE provenance_locator_sha256=?",
                (converted.provenance_locator_sha256,)
            ).fetchone()
            if old is not None:
                if self._validate_persisted(old) != converted:
                    raise VolumeRecordConflict("source artifact/row identity conflict; prior record retained")
                con.commit()
                return "duplicate", converted
            query = " AND ".join(key + "=?" for key in _REVIEW_KEY)
            for old in con.execute("SELECT * FROM volume_conversion_records WHERE " + query,
                                   tuple(fields[key] for key in _REVIEW_KEY)):
                prior = self._validate_persisted(old)
                values = ("volume_shares", "amount_cny", "turnover_rate_ratio")
                if any(getattr(prior, k) != getattr(converted, k) for k in values):
                    raise VolumeRecordConflict("same-provider/date/version normalized-field conflict; review a new version")
            con.execute(
                "INSERT INTO volume_conversion_records (" + ",".join(_COLUMNS) + ") VALUES ("
                + ",".join("?" for _ in _COLUMNS) + ")",
                tuple(fields[key] for key in _COLUMNS)
            )
            con.commit()
            return "inserted", converted
        except Exception:
            con.rollback()
            raise

    def append_batch(self, raws: list[RawVolume] | tuple[RawVolume, ...]) -> VolumeBatchResult:
        """Explicit per-record accounting; accepted rows are individually committed.

        Validation or proven conflict returns rejected with raw evidence and reason.
        Unexpected SQLite/IO errors propagate; this API does not guarantee all-or-
        nothing over a batch. A failed caller should reconcile/replay by stable
        locator; already committed rows remain deterministic duplicates.
        """
        if not isinstance(raws, (list, tuple)):
            raise VolumeContractError("explicit finite sequence required for batch")
        counts = {"inserted": 0, "duplicate": 0, "rejected": 0}
        outcomes = []
        for i, raw in enumerate(raws):
            try:
                status, record = self.append(raw)
                outcomes.append(BatchOutcome(i, status, record, None, raw))
            except (VolumeContractError, VolumeRecordConflict) as exc:
                status = "rejected"
                outcomes.append(BatchOutcome(i, status, None, str(exc),
                                             raw if type(raw) is RawVolume else None))
            counts[status] += 1
        return VolumeBatchResult(len(raws), **counts, outcomes=tuple(outcomes))

    def records(self) -> list[VolumeConversion]:
        _guard(self._conn)
        return [self._validate_persisted(r) for r in self._conn.execute(
            "SELECT * FROM volume_conversion_records ORDER BY record_sha256")]

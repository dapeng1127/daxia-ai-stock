from __future__ import annotations

from pathlib import Path
from urllib.request import Request, urlopen
import json
import re
import time

import pandas as pd

SEC_UA = "DaxiaAI research application"
FACT_TAGS = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "total_debt": ["LongTermDebtAndFinanceLeaseObligations", "LongTermDebt"],
    "total_assets": ["Assets"],
}


def _quarter_label(end: str) -> str:
    d = pd.Timestamp(end)
    q = (d.month - 1) // 3 + 1
    return f"{d.year}Q{q}"


def _select_fact_records(facts: dict, tag_names: list[str], unit_hint: str = "USD") -> dict[str, dict]:
    gaap = facts.get("facts", {}).get("us-gaap", {})
    for tag in tag_names:
        item = gaap.get(tag)
        if not item:
            continue
        units = item.get("units", {})
        records = units.get(unit_hint) or next(iter(units.values()), [])
        selected = {}
        for record in records:
            form = record.get("form")
            if form != "10-Q":
                continue
            end = record.get("end")
            filed = record.get("filed")
            if not end or not filed or "val" not in record:
                continue
            start = record.get("start")
            if start:
                days = (pd.Timestamp(end) - pd.Timestamp(start)).days
                # Only discrete quarter or fiscal-year durations; exclude YTD periods.
                if not (70 <= days <= 110):
                    continue
            else:
                # Instant facts (assets/debt) are retained for the same report end.
                if tag not in FACT_TAGS["total_debt"] + FACT_TAGS["total_assets"]:
                    continue
            key = (end, _quarter_label(end))
            current = selected.get(key)
            candidate = {
                "value": float(record["val"]),
                "filing_date": filed,
                "form": form,
                "start": start,
                "end": end,
            }
            # Keep the latest filed version for each period.
            if current is None or filed > current["filing_date"]:
                selected[key] = candidate
        if selected:
            return selected
    return {}


def parse_companyfacts(cik: str, symbol: str, payload: dict) -> list[dict]:
    cik = str(cik).zfill(10)
    values = {
        key: _select_fact_records(payload, tags)
        for key, tags in FACT_TAGS.items()
    }
    periods = set()
    for series in values.values():
        periods.update(series.keys())
    rows = []
    for end, period in sorted(periods):
        row = {
            "market": "US",
            "symbol": symbol.upper(),
            "report_period": period,
            "filing_date": "",
            "revenue": None,
            "operating_income": None,
            "net_income": None,
            "operating_cash_flow": None,
            "total_debt": None,
            "total_assets": None,
            "currency": "USD",
            "source": "SEC CompanyFacts (US-GAAP)",
            "source_url": f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
        }
        dates = []
        for field, series in values.items():
            record = series.get((end, period))
            if record:
                row[field] = record["value"]
                dates.append(record["filing_date"])
        if dates:
            row["filing_date"] = max(dates)
            rows.append(row)
    return rows


def _get_json(url: str, user_agent: str) -> dict:
    request = Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_us_fundamentals(db_path: str, output_csv: str, contact_email: str, pause_seconds: float = 0.15) -> dict:
    """Fetch reported US-GAAP fundamentals from SEC CompanyFacts for registered US tickers."""
    from daxia.market_data import connect

    con = connect(db_path)
    try:
        symbols = [str(row[0]).upper() for row in con.execute(
            "SELECT symbol FROM symbol_master WHERE market='US' AND active=1 ORDER BY symbol"
        ).fetchall()]
    finally:
        con.close()
    if not symbols:
        return {"symbols": 0, "rows": 0, "errors": [], "message": "美股名单为空，请先点击“发现美股股票”。"}

    contact_email = str(contact_email).strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact_email):
        raise ValueError("请填写有效的公司/项目联系邮箱，以符合SEC公开数据访问要求。")
    user_agent = f"DaxiaAI research application contact: {contact_email}"
    ticker_map = _get_json("https://www.sec.gov/files/company_tickers.json", user_agent)
    cik_by_ticker = {
        str(item.get("ticker", "")).upper(): str(item.get("cik_str", "")).zfill(10)
        for item in ticker_map.values()
    }
    rows, errors = [], []
    for symbol in symbols:
        cik = cik_by_ticker.get(symbol)
        if not cik:
            errors.append(f"{symbol}: SEC未提供对应CIK（可能为ETF、ADR或代码格式不同）")
            continue
        try:
            payload = _get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", user_agent)
            rows.extend(parse_companyfacts(cik, symbol, payload))
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        time.sleep(pause_seconds)

    out = Path(output_csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    columns = ["market", "symbol", "report_period", "filing_date", "revenue",
               "operating_income", "net_income", "operating_cash_flow",
               "total_debt", "total_assets", "currency", "source", "source_url"]
    new = pd.DataFrame(rows, columns=columns)
    if out.exists():
        old = pd.read_csv(out, encoding="utf-8-sig")
        combined = pd.concat([old, new], ignore_index=True)
        combined["filing_date"] = pd.to_datetime(combined["filing_date"], errors="coerce")
        combined = combined.sort_values("filing_date").drop_duplicates(
            ["market", "symbol", "report_period"], keep="last"
        )
    else:
        combined = new
    combined.to_csv(out, index=False, encoding="utf-8-sig")
    return {
        "symbols": len(symbols), "rows": len(new), "errors": errors,
        "message": f"SEC基本面采集完成：扫描 {len(symbols)} 只美股，获取 {len(new)} 条报告期数据，异常 {len(errors)} 项。数据来自SEC公开申报；不同公司会计口径及缺失字段仍需人工复核。"
    }

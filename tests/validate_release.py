import sys
import tempfile
from pathlib import Path
import py_compile
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
modules = [
    ROOT / "main.py",
    ROOT / "daxia" / "market_data.py",
    ROOT / "daxia" / "scanner.py",
    ROOT / "daxia" / "alerts.py",
    ROOT / "daxia" / "observer.py",
    ROOT / "daxia" / "desktop.py",
    ROOT / "daxia" / "market_fetch.py",
]
for module in modules:
    py_compile.compile(str(module), doraise=True)

required = [
    ROOT / "config.json",
    ROOT / "VERSION",
    ROOT / "installer" / "daxia_ai.spec",
    ROOT / "installer" / "daxia_ai.iss",
    ROOT / ".github" / "workflows" / "windows-installer.yml",
    ROOT / "行情数据模板.csv",
    ROOT / "基本面数据模板.csv",
]
missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
if missing:
    raise SystemExit("缺少发布文件: " + ", ".join(missing))

# Regression test: a valid standard CSV must import rows, while an empty template must fail clearly.
sys.path.insert(0, str(ROOT))
from daxia.market_data import import_csv

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = Path(tmp)
    db_path = tmp_path / "market.sqlite3"
    sample = tmp_path / "sample.csv"
    pd.DataFrame([{
        "date": "2026-01-02", "symbol": "AAPL", "market": "US",
        "open": 250, "high": 252, "low": 248, "close": 251,
        "volume": 1000000, "turnover": 251000000, "currency": "USD"
    }]).to_csv(sample, index=False, encoding="utf-8-sig")
    stats, rejected = import_csv(sample, str(db_path))
    assert stats["received"] == 1 and stats["inserted"] == 1 and stats["rejected"] == 0
    assert rejected.empty

    empty_csv = tmp_path / "empty.csv"
    pd.DataFrame(columns=[
        "date", "symbol", "market", "open", "high", "low", "close", "volume"
    ]).to_csv(empty_csv, index=False, encoding="utf-8-sig")
    try:
        import_csv(empty_csv, str(db_path))
    except ValueError as exc:
        assert "没有数据行" in str(exc)
    else:
        raise AssertionError("空CSV应当被拒绝并给出明确错误")

print("Release source and CSV import validation passed.")

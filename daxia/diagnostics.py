from __future__ import annotations

import importlib
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path


def run_self_test() -> int:
    """Import native providers from the actual frozen executable and persist a report."""
    checks = [
        "numpy", "pandas", "curl_cffi", "curl_cffi.requests", "curl_cffi.curl",
        "yfinance", "akshare", "daxia.market_data", "daxia.market_fetch",
        "daxia.scanner", "daxia.alerts", "daxia.observer",
    ]
    results = []
    for name in checks:
        try:
            importlib.import_module(name)
            results.append({"module": name, "ok": True})
        except Exception as exc:
            results.append({
                "module": name, "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
            })
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "python": sys.version,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "meipass": getattr(sys, "_MEIPASS", None),
        "checks": results,
        "ok": all(item["ok"] for item in results),
    }
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "DaxiaAI"
    base.mkdir(parents=True, exist_ok=True)
    (base / "self_test_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if report["ok"] else 2

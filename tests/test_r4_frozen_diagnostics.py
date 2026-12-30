"""R4 build diagnostics exercise. Source run is not a frozen Windows test."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.diagnostics import run_self_test


def main():
    original = os.environ.get("LOCALAPPDATA")
    try:
        with tempfile.TemporaryDirectory() as d:
            os.environ["LOCALAPPDATA"] = d
            code = run_self_test()
            report = json.loads((Path(d) / "DaxiaAI/self_test_report.json").read_text("utf-8"))
            checks = {x["module"]: x for x in report["checks"]}
            for k in ("runtime.tzdata", "runtime.mini_racer", "runtime.trading_calendar"):
                assert k in checks, f"Missing runtime check: {k}"
                assert checks[k]["ok"], checks[k].get("error")
            assert checks["runtime.tzdata"]["details"]["forced_package_tzdata"]
            assert checks["runtime.mini_racer"]["details"]["local_arithmetic_result"] == 2
            assert checks["runtime.trading_calendar"]["details"]["dates"]["CN 2027-01-01"] is False
            assert code == 0 and report["ok"] is True
            assert report["frozen"] is bool(getattr(sys, "frozen", False))
            print("PASS: build diagnostics tzdata, actual native evaluator, calendar sessions")
            print("frozen =", report["frozen"])
    finally:
        if original is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = original


if __name__ == "__main__":
    main()

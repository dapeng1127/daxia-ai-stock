import sys
from pathlib import Path
import py_compile

ROOT = Path(__file__).resolve().parents[1]
modules = [
    ROOT / "main.py",
    ROOT / "daxia" / "market_data.py",
    ROOT / "daxia" / "scanner.py",
    ROOT / "daxia" / "alerts.py",
    ROOT / "daxia" / "observer.py",
    ROOT / "daxia" / "desktop.py",
]
for module in modules:
    py_compile.compile(str(module), doraise=True)

required = [
    ROOT / "config.json",
    ROOT / "installer" / "daxia_ai.spec",
    ROOT / "installer" / "daxia_ai.iss",
    ROOT / ".github" / "workflows" / "windows-installer.yml",
    ROOT / "行情数据模板.csv",
    ROOT / "基本面数据模板.csv",
]
missing = [str(p.relative_to(ROOT)) for p in required if not p.exists()]
if missing:
    raise SystemExit("缺少发布文件: " + ", ".join(missing))
print("Release source validation passed.")

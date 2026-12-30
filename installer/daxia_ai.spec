# PyInstaller one-file Windows GUI application.
from PyInstaller.utils.hooks import collect_all
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

datas = []
binaries = []
hiddenimports = []
for package in ["pandas", "numpy", "yfinance", "akshare", "exchange_calendars", "curl_cffi", "py_mini_racer"]:
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + ["yfinance", "akshare", "curl_cffi", "curl_cffi.requests", "curl_cffi.curl"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(ROOT / "installer" / "rthook_dll_paths.py")],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="DaxiaAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

"""Make bundled native DLLs discoverable under Python 3.8+ on Windows."""
import os
import sys

_DLL_DIRECTORY_HANDLES = []
if sys.platform == "win32":
    root = getattr(sys, "_MEIPASS", "")
    if root and os.path.isdir(root):
        # PyInstaller may preserve package-relative paths for vendor DLLs.
        # Register every extracted directory so dependent .pyd files can
        # resolve sibling and nested native libraries during import.
        for current, _dirs, files in os.walk(root):
            if current == root or any(name.lower().endswith((".dll", ".pyd")) for name in files):
                try:
                    _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(current))
                except (AttributeError, OSError):
                    pass
        os.environ["PATH"] = root + os.pathsep + os.environ.get("PATH", "")

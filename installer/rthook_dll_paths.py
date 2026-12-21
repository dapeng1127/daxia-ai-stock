"""Make bundled native DLLs discoverable under Python 3.8+ on Windows."""
import os
import sys

_DLL_DIRECTORY_HANDLES = []
if sys.platform == "win32":
    root = getattr(sys, "_MEIPASS", "")
    if root and os.path.isdir(root):
        try:
            _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(root))
        except (AttributeError, OSError):
            pass
        os.environ["PATH"] = root + os.pathsep + os.environ.get("PATH", "")

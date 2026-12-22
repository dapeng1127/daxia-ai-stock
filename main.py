import os
import sys


def _ensure_console_streams():
    """Provide writable stdout/stderr for GUI-frozen Windows builds."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass


if __name__ == "__main__":
    _ensure_console_streams()
    if "--self-test" in sys.argv:
        from daxia.diagnostics import run_self_test
        raise SystemExit(run_self_test())
    from daxia.desktop import main
    main()

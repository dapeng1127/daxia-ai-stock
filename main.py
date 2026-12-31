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
    from daxia.portable_qa import configure_portable_qa_data
    try:
        configure_portable_qa_data()
    except (OSError, ValueError) as exc:
        # An invalid QA package must not silently fall back to a real legacy DB.
        message = f"QA便携数据隔离失败，已拒绝启动。请完整解压并核对文件：{exc}"
        print(message, file=sys.stderr)
        if "--self-test" not in sys.argv:
            try:
                from tkinter import messagebox
                messagebox.showerror("大侠AI QA便携版", message)
            except Exception:
                pass
        raise SystemExit(3)
    if "--self-test" in sys.argv:
        from daxia.diagnostics import run_self_test
        raise SystemExit(run_self_test())
    from daxia.desktop import main
    main()

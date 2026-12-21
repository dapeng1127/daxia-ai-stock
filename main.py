import sys

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        from daxia.diagnostics import run_self_test
        raise SystemExit(run_self_test())
    from daxia.desktop import main
    main()

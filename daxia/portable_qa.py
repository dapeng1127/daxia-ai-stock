"""Explicit QA portable marker isolates this build's writable data.

Installed/legacy builds without BUILD_SHA keep their existing data location.
A complete QA portable package contains the marker and its SHA256 manifest.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import MutableMapping

_SHA = re.compile(r"[a-fA-F0-9]{40}(?:\r?\n)?\Z")


def configure_portable_qa_data(*, executable: str | Path | None = None,
                               frozen: bool | None = None,
                               env: MutableMapping[str, str] | None = None) -> Path | None:
    """Set LOCALAPPDATA to the portable sibling directory, never fall back on error.

    Only a frozen binary with an adjacent build marker opts in.  In a marked
    archive, direct launch and the existing isolated launch script now agree.
    This marker is packaging metadata, not cryptographic attestation of an EXE;
    the archive's SHA256SUMS must still be independently checked.
    """
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return None
    base = Path(executable or sys.executable).resolve().parent
    marker = base / "BUILD_SHA"
    # A broken symlink/reparse marker must never silently choose legacy mode.
    if not marker.exists() and not marker.is_symlink():
        return None
    if marker.is_symlink() or not marker.is_file() or marker.resolve() != marker:
        raise ValueError("Unsafe portable QA build marker")
    if marker.stat().st_size > 42:
        raise ValueError("Invalid portable QA build marker size")
    raw = marker.read_text(encoding="ascii")
    if not _SHA.fullmatch(raw):
        raise ValueError("Invalid portable QA build marker; expected exact 40-hex SHA")
    target = base / "R4-Test-Data"
    app_data = target / "DaxiaAI"
    # Resolve both levels before writing: avoid following unexpected links or
    # Windows junctions into a real account database.
    if target.resolve() != target or app_data.resolve() != app_data:
        raise ValueError("Unsafe portable QA data path; refusing to open legacy data")
    target.mkdir(exist_ok=True)
    if target.resolve() != target or app_data.resolve() != app_data:
        raise ValueError("Portable QA data path changed unexpectedly")
    if env is None:
        env = os.environ
    env["LOCALAPPDATA"] = str(target)
    return target

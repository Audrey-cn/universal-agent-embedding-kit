"""Bounded filesystem failures found during delivery review."""

import json
import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO control")
@pytest.mark.parametrize("operation", ["backup", "verify"])
def test_sqlite_fifo_is_rejected_before_connect_or_digest(tmp_path, operation):
    pipe = tmp_path / "pipe.db"
    os.mkfifo(pipe, 0o600)
    manifest = {
        "schema": "uaek.sqlite-backup/v1",
        "method": "sqlite3.Connection.backup",
        "destination": str(pipe),
        "sha256": "a" * 64,
        "size": 1,
        "integrity_check": ["ok"],
    }
    call = (
        f"archive_sqlite(Path({str(pipe)!r}), Path({str(tmp_path / 'out.db')!r}), "
        "timeout_seconds=.01)"
        if operation == "backup"
        else f"verify_sqlite_archive({manifest!r})"
    )
    probe = (
        "import json; from pathlib import Path; "
        "from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive\n"
        "try:\n"
        f" {call}\n"
        "except ValueError as error:\n"
        " print(json.dumps({'rejected': True, 'error': str(error)}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=2
    )
    assert json.loads(result.stdout)["rejected"]

"""Publish and verify a standalone SQLite backup without discarding committed WAL.

The caller must retain the live database and journals until the snapshot and its
business rows have been checked. A backup cannot recover an already lost WAL.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from src.evidence.common import JsonObjectSource, load_json_object

SCHEMA = "uaek.sqlite-backup/v1"


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def archive_sqlite(
    source: Path,
    destination: Path,
    *,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """Atomically publish a WAL-aware consistent backup; never overwrite a path."""
    if (
        type(timeout_seconds) not in (int, float)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be finite and positive")
    source, destination = Path(source).resolve(strict=True), Path(destination).absolute()
    if not stat.S_ISREG(source.stat().st_mode):
        raise ValueError("SQLite backup source must be a regular file")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"snapshot already exists: {destination}")
    observed = {}
    for name, suffix in (("main", ""), ("wal", "-wal"), ("shm", "-shm")):
        member = Path(str(source) + suffix)
        observed[name] = {
            "exists": member.exists(),
            "size": member.stat().st_size if member.exists() else None,
        }
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".uaek-sqlite-backup-",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    deadline = time.monotonic() + timeout_seconds

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite backup exceeded timeout_seconds")

    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as upstream:
            with closing(sqlite3.connect(temporary)) as snapshot:
                upstream.backup(snapshot, pages=128, progress=progress, sleep=0.01)
                snapshot.execute("PRAGMA journal_mode=DELETE")
                integrity = [row[0] for row in snapshot.execute("PRAGMA integrity_check")]
                if integrity != ["ok"]:
                    raise ValueError("snapshot integrity check failed")
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        manifest = {
            "schema": SCHEMA,
            "method": "sqlite3.Connection.backup",
            "source": str(source),
            "source_members_observed": observed,
            "destination": str(destination),
            "sha256": _digest(temporary),
            "size": temporary.stat().st_size,
            "integrity_check": integrity,
        }
        # Hard-link publication is exclusive, even if a destination races us.
        os.link(temporary, destination)
        directory_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return manifest
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(temporary) + suffix).unlink(missing_ok=True)


def verify_sqlite_archive(
    manifest: JsonObjectSource,
    *,
    snapshot: Path | None = None,
) -> dict[str, Any]:
    """Check a cold snapshot against its trusted manifest; do not restore or execute it.

    ``snapshot`` permits copying the standalone database into a new directory.
    The manifest must come from the trusted publisher; it is not a signature.
    Business-level run IDs and artifact digests still need independent checking.
    """
    record = load_json_object(manifest)
    if (
        record.get("schema") != SCHEMA
        or record.get("method") != "sqlite3.Connection.backup"
        or type(record.get("sha256")) is not str
        or not re.fullmatch("[0-9a-f]{64}", record["sha256"])
        or type(record.get("size")) is not int
        or record["size"] <= 0
        or record.get("integrity_check") != ["ok"]
        or type(record.get("destination")) is not str
        or not record["destination"]
    ):
        raise ValueError("invalid SQLite backup manifest")
    path = Path(snapshot if snapshot is not None else record["destination"]).resolve(strict=True)
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("expected a standalone SQLite snapshot without sidecars")
    before = path.stat()
    if before.st_size != record["size"] or _digest(path) != record["sha256"]:
        raise ValueError("SQLite snapshot bytes differ from the trusted manifest")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        integrity = [row[0] for row in db.execute("PRAGMA integrity_check")]
    after = path.stat()
    if (
        integrity != ["ok"]
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_ctime_ns != after.st_ctime_ns
        or any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    ):
        raise ValueError("SQLite snapshot changed or failed integrity verification")
    return {
        "schema": "uaek.sqlite-backup-verification/v1",
        "passed": True,
        "snapshot": str(path),
        "sha256": record["sha256"],
        "size": record["size"],
        "integrity_check": integrity,
    }

"""A WAL-aware durable publication survives an actual writer crash and cold move."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

WRITER = """
import json, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("CREATE TABLE evidence (operation_id TEXT, status TEXT)")
db.commit()
db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
db.execute("INSERT INTO evidence VALUES ('op-verified', 'succeeded')")
db.commit()
print(json.dumps({"committed": True}), flush=True)
sys.stdin.read()
"""


@pytest.mark.parametrize("crash_before_backup", [False, True])
def test_committed_wal_is_backed_up_across_real_writer_crash_and_cold_directory(
    tmp_path,
    crash_before_backup,
):
    from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive

    source, destination = tmp_path / "live.sqlite", tmp_path / "snapshot.sqlite"
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", WRITER, str(source)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert json.loads(process.stdout.readline()) == {"committed": True}
        assert Path(str(source) + "-wal").stat().st_size > 32
        main_only = tmp_path / "main-only.sqlite"
        shutil.copyfile(source, main_only)
        if crash_before_backup:
            process.kill()
            process.wait(timeout=5)
        manifest = archive_sqlite(source, destination)
        assert manifest["source_members_observed"]["wal"]["exists"]
        assert manifest["integrity_check"] == ["ok"]
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        cold = tmp_path / "cold"
        cold.mkdir()
        relocated = cold / "snapshot.sqlite"
        shutil.copyfile(destination, relocated)
        verified = verify_sqlite_archive(manifest, snapshot=relocated)
        assert verified["sha256"] == hashlib.sha256(relocated.read_bytes()).hexdigest()
        with sqlite3.connect(relocated) as db:
            assert db.execute("SELECT * FROM evidence").fetchall() == [("op-verified", "succeeded")]
        with sqlite3.connect(main_only) as db:
            assert db.execute("SELECT * FROM evidence").fetchall() == []
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)


def test_does_not_publish_missing_corrupt_or_existing_destination(tmp_path):
    from src.workflow.sqlite_archive import archive_sqlite

    source, destination = tmp_path / "source.sqlite", tmp_path / "snapshot.sqlite"
    with pytest.raises(FileNotFoundError):
        archive_sqlite(source, destination)
    assert not source.exists() and not destination.exists()
    source.write_text("not a database")
    with pytest.raises(sqlite3.DatabaseError):
        archive_sqlite(source, destination)
    assert not destination.exists()
    source.unlink()
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE example (value TEXT)")
    destination.write_text("do not replace")
    with pytest.raises(FileExistsError):
        archive_sqlite(source, destination)
    assert destination.read_text() == "do not replace"
    assert not list(tmp_path.glob(".uaek-sqlite-backup-*"))


@pytest.mark.parametrize("change", ["bytes", "wal", "manifest", "timeout"])
def test_verification_rejects_changed_bytes_sidecars_or_invalid_contract(tmp_path, change):
    from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive

    source, destination = tmp_path / "live.sqlite", tmp_path / "snapshot.sqlite"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE evidence (value TEXT)")
    if change == "timeout":
        with pytest.raises(ValueError, match="timeout_seconds"):
            archive_sqlite(source, destination, timeout_seconds=0)
        return
    manifest = archive_sqlite(source, destination)
    if change == "bytes":
        with sqlite3.connect(destination) as db:
            db.execute("INSERT INTO evidence VALUES ('substituted')")
    elif change == "wal":
        Path(str(destination) + "-wal").write_bytes(b"unpublished state")
    elif change == "manifest":
        manifest["method"] = "main_file_copy"
    with pytest.raises(ValueError):
        verify_sqlite_archive(manifest)


def test_backup_timeout_does_not_publish_partial_snapshot(tmp_path, monkeypatch):
    from src.workflow import sqlite_archive

    source, destination = tmp_path / "live.sqlite", tmp_path / "snapshot.sqlite"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE evidence (value TEXT)")
    clock = iter([1.0, 10.0])
    monkeypatch.setattr(sqlite_archive.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        sqlite_archive.archive_sqlite(source, destination, timeout_seconds=1.0)
    assert not destination.exists()
    assert not list(tmp_path.glob(".uaek-sqlite-backup-*"))

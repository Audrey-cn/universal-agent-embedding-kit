"""Private, bounded portable-handoff ledger; all Host approval stays with callers.

The second SQLite database holds a transaction lock across durable ledger commits.
This lets an import intent survive process death without releasing serialization
between the intent and publication. Neither database is a Host database.
"""

from __future__ import annotations

import contextlib
import csv
import os
import re
import sqlite3
import tempfile
from itertools import islice
from pathlib import Path

from src.evidence.rpe_csv import DEDUP, FILTER, _table, verify_rpe_step
from src.workflow import portable_handoff as portable

STATUSES = ("pending", "ready", "needs_reconciliation", "completed", "blocked")
MAX_LEDGER_BYTES = 32 * 1024 * 1024
_ITEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_ERRORS = (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RecursionError, csv.Error)


def _absolute(path: Path) -> Path:
    if not isinstance(path, Path):
        raise TypeError("paths must be pathlib.Path values")
    return Path(os.path.abspath(path))


def _entry(entry: dict) -> dict:
    if (
        type(entry) is not dict
        or not {"item_id", "bundle", "trusted_sha256"} <= set(entry)
        or set(entry) - {"item_id", "bundle", "trusted_sha256", "output_name"}
    ):
        raise ValueError(
            "entries must contain item_id, bundle, trusted_sha256 and optional output_name"
        )
    item_id = entry["item_id"]
    if type(item_id) is not str or not _ITEM_ID.fullmatch(item_id):
        raise ValueError("item_id must be a safe ASCII identifier of at most 64 characters")
    digest = entry["trusted_sha256"]
    if type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("trusted_sha256 must be a lowercase SHA-256 digest")
    name = entry.get("output_name", "continued.csv")
    portable._output_name(name)
    return {
        "item_id": item_id,
        "bundle": str(_absolute(entry["bundle"])),
        "trusted_sha256": digest,
        "output_name": name,
    }


def _connect(path: Path) -> sqlite3.Connection:
    portable._plain_path(path)
    if path.stat().st_size > MAX_LEDGER_BYTES:
        raise ValueError("batch database exceeds size limit")
    # Validate sidecars without interpreting or opening any caller/Host database.
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            portable._plain_path(sidecar)
            if sidecar.stat().st_size > MAX_LEDGER_BYTES:
                raise ValueError("batch database sidecar exceeds size limit")
    connection = sqlite3.connect(str(path), timeout=60)
    connection.execute("PRAGMA synchronous=FULL")
    return connection


@contextlib.contextmanager
def _locked(batch: Path):
    root = portable._plain_path(batch, directory=True)
    portable._plain_path(root / "items", directory=True)
    portable._plain_path(root / "completions", directory=True)
    lock = _connect(root / "lock.sqlite")
    connection = None
    try:
        lock.execute("BEGIN IMMEDIATE")
        connection = _connect(root / "ledger.sqlite")
        connection.row_factory = sqlite3.Row
        metadata = connection.execute("SELECT version, root FROM metadata").fetchall()
        if len(metadata) != 1 or tuple(metadata[0]) != (1, str(root)):
            raise ValueError("invalid batch ledger version or canonical root")
        count = connection.execute("SELECT count(*) FROM items").fetchone()[0]
        if not 1 <= count <= 100:
            raise ValueError("invalid batch item count")
        yield root, connection
    finally:
        if connection is not None:
            connection.close()
        lock.rollback()
        lock.close()


def _rows(connection) -> list[dict]:
    return [_decode(row) for row in connection.execute("SELECT * FROM items ORDER BY ordinal")]


def _decode(record) -> dict:
    row = dict(record)
    for key in ("prepared", "completion"):
        row[key] = portable._object(row[key].encode()) if row[key] else None
    row["reused"] = False
    if row["status"] not in STATUSES or type(row["attempts"]) is not int or row["attempts"] < 0:
        raise ValueError("invalid batch item state")
    checked = _entry(
        {key: row[key] for key in ("item_id", "trusted_sha256", "output_name")}
        | {"bundle": Path(row["bundle"])}
    )
    if checked["bundle"] != row["bundle"]:
        raise ValueError("bundle path must be absolute")
    return row


def _get(connection, item_id: str) -> dict:
    record = connection.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
    if record is None:
        raise ValueError(f"unknown batch item_id: {item_id}")
    return _decode(record)


def _save(connection, row: dict) -> None:
    def encoded(key):
        return portable._json_bytes(row[key]).decode() if row[key] is not None else None

    with connection:
        connection.execute(
            """UPDATE items SET status=?, prepared=?, completion=?, error=?,
            attempts=?, completion_sha256=? WHERE item_id=?""",
            (
                row["status"],
                encoded("prepared"),
                encoded("completion"),
                row["error"],
                row["attempts"],
                row["completion_sha256"],
                row["item_id"],
            ),
        )


def _result(row: dict) -> dict:
    return {
        "item_id": row["item_id"],
        "status": row["status"],
        "prepared": row["prepared"],
        "completion": row["completion"] if row["status"] == "completed" else None,
        "error": row["error"],
        "reused": row["reused"],
        "attempts": row["attempts"],
    }


def _state(row: dict, status: str, error: str | None = None) -> dict:
    row.update(status=status, error=error)
    return row


def create_rpe_handoff_batch(batch: Path, entries: list[dict]) -> dict:
    """Register all entries atomically with respect to structural validation."""
    destination = _absolute(batch)
    if type(entries) is not list or not 1 <= len(entries) <= 100:
        raise ValueError("batch entries must be a list containing 1..100 items")
    checked = [_entry(entry) for entry in entries]
    if len({entry["item_id"].casefold() for entry in checked}) != len(checked):
        raise ValueError("batch item_id values must be unique")
    parent = portable._plain_path(destination.parent, directory=True)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"batch already exists: {destination}")
    destination.mkdir(mode=0o700)
    (destination / "items").mkdir(mode=0o700)
    (destination / "completions").mkdir(mode=0o700)
    for entry in checked:
        (destination / "items" / entry["item_id"]).mkdir(mode=0o700)
    for filename in ("lock.sqlite", "ledger.sqlite"):
        descriptor = os.open(destination / filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
    with _connect(destination / "lock.sqlite") as connection:
        connection.execute("CREATE TABLE serialization (singleton INTEGER)")
    with _connect(destination / "ledger.sqlite") as connection:
        connection.execute("CREATE TABLE metadata (version INTEGER, root TEXT)")
        connection.execute("INSERT INTO metadata VALUES (1, ?)", (str(destination),))
        connection.execute("""CREATE TABLE items (ordinal INTEGER UNIQUE, item_id TEXT PRIMARY KEY,
            bundle TEXT, trusted_sha256 TEXT, output_name TEXT, status TEXT, prepared TEXT,
            completion TEXT, error TEXT, attempts INTEGER, completion_sha256 TEXT)""")
        for ordinal, entry in enumerate(checked):
            connection.execute(
                "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, 0, NULL)",
                (
                    ordinal,
                    entry["item_id"],
                    entry["bundle"],
                    entry["trusted_sha256"],
                    entry["output_name"],
                    "pending",
                ),
            )
    portable._fsync_directory(destination / "items")
    portable._fsync_directory(destination)
    portable._fsync_directory(parent)
    # Registration does not validate or read bundles; prepare isolates broken input.
    with _locked(destination) as (_, connection):
        return _inspection(_rows(connection))


def _inspection(rows: list[dict]) -> dict:
    items = [_result(row) for row in rows]
    return {
        "items": items,
        "counts": {status: sum(row["status"] == status for row in rows) for status in STATUSES},
        "total": len(items),
        "all_completed": all(row["status"] == "completed" for row in rows),
    }


def _workspace(root: Path, row: dict, workspace: Path) -> tuple[dict, dict]:
    workspace = portable._plain_path(workspace, directory=True)
    parent = root / "items" / row["item_id"]
    if workspace.parent != parent or not workspace.name.startswith("uaek-rpe-"):
        raise ValueError("workspace is outside the fixed item staging parent")
    payload, checked = portable._verified(Path(row["bundle"]), row["trusted_sha256"])
    actual = {name: portable._read(workspace / name, portable._LIMITS[name]) for name in payload}
    if actual != payload:
        raise ValueError("materialized evidence differs from the pinned original bundle")
    snapshot = workspace / "snapshot.sqlite"
    if "snapshot.sqlite" in payload and snapshot.stat().st_mode & 0o222:
        raise ValueError("snapshot must remain read-only evidence")
    portable._validate_payload(actual, workspace, materialize=False)
    request = portable._request(
        checked["packet"], checked["checked_response"], payload["artifact.csv"], row["output_name"]
    )
    expected = {
        "status": "ready_for_fresh_host",
        "workspace": str(workspace),
        "fresh_db": str(workspace / "fresh-host.sqlite"),
        "request_path": str(workspace / "next-request.json"),
        "request": request,
        "upstream": {
            "bundle_sha256": row["trusted_sha256"],
            "operation_id": checked["step"]["operation_id"],
            "run_id": checked["step"]["run_id"],
            "artifact_sha256": checked["step"]["output_sha256"],
        },
        "confirmation_required": True,
        "approval_inherited": False,
    }
    if (
        portable._object(portable._read(workspace / "next-request.json", portable.MAX_JSON_BYTES))
        != request
    ):
        raise ValueError("materialized request differs from the derived checked request")
    if (
        portable._object(portable._read(workspace / "preflight.json", portable.MAX_JSON_BYTES))
        != expected
    ):
        raise ValueError("preflight differs from canonical workspace and checked evidence")
    if row["prepared"] is not None and row["prepared"] != expected:
        raise ValueError("workspace differs from the recorded prepared result")
    return expected, checked


def _has_host_state(prepared: dict, output_name: str) -> bool:
    workspace = Path(prepared["workspace"])
    paths = [
        workspace / output_name,
        *(Path(prepared["fresh_db"] + suffix) for suffix in ("", "-journal", "-wal", "-shm")),
    ]
    found = False
    for path in paths:
        if path.exists() or path.is_symlink():
            portable._plain_path(path)  # Inspect type and path only; never open Host DBs.
            found = True
    return found


def _completion_path(root: Path, row: dict) -> Path:
    return root.joinpath("completions", row["item_id"] + ".json")


def _verify_completion(row: dict, raw: bytes, checked: dict) -> dict:
    prepared = row["prepared"]
    workspace = Path(prepared["workspace"])
    source, artifact = workspace / "artifact.csv", workspace / row["output_name"]
    original = portable._read(source, portable._LIMITS["artifact.csv"])
    published = portable._read(artifact, portable._LIMITS["artifact.csv"])
    view = portable._object(raw)
    host = view.get("structuredContent", view)
    if (
        type(host) is not dict
        or type(host.get("host_context")) is not dict
        or host["host_context"].get("workspace") != str(workspace)
    ):
        raise ValueError("completion Host workspace differs from the prepared workspace")
    if (
        type(host.get("proposal")) is not dict
        or host["proposal"].get("draft") != prepared["request"]["draft"]
        or host.get("draft") != prepared["request"]["draft"]
    ):
        raise ValueError("completion proposal differs from the exact prepared draft")
    step = verify_rpe_step(view, source=source, artifact=artifact)
    if step["input_path"] != str(source) or step["output_path"] != str(artifact):
        raise ValueError("completion input/output paths differ from canonical prepared paths")
    upstream = checked["step"]
    if any(step[key] == upstream[key] for key in ("operation_id", "run_id", "confirmation_id")):
        raise ValueError("completion requires a fresh operation, run and confirmation")
    if step["input_sha256"] != prepared["upstream"]["artifact_sha256"]:
        raise ValueError("completion input differs from pinned upstream artifact")
    draft = prepared["request"]["draft"]
    if step["capability"] != draft["capability"]:
        raise ValueError("completion capability differs from checked next step")
    options = draft["execution"]
    for key, value in options.items():
        if key not in ("input_path", "output_path") and step["options"].get(key) != value:
            raise ValueError("completion options differ from checked next step")
    # Receipt hashes alone do not establish the requested CSV outcome.
    header, rows = _table(original)
    output_header, output_rows = _table(published)
    if draft["capability"] == FILTER:
        index = header.index(options["column"])
        wanted = [row for row in rows if row[index] == options["value"]]
    elif draft["capability"] == DEDUP:
        indices = [header.index(column) for column in options["key_columns"]]
        seen, wanted = set(), []
        for data_row in rows:
            key = tuple(data_row[index] for index in indices)
            if key not in seen:
                seen.add(key)
                wanted.append(data_row)
    else:
        raise ValueError("unsupported completion CSV capability")
    if output_header != header or output_rows != wanted:
        raise ValueError("CSV output differs from independently checked FILTER/DEDUP result")
    if (
        portable._read(source, portable._LIMITS["artifact.csv"]) != original
        or portable._read(artifact, portable._LIMITS["artifact.csv"]) != published
    ):
        raise ValueError("completion files changed during verification")
    return step


def _refresh(root: Path, row: dict) -> dict:
    """Revalidate/adopt existing evidence, without importing or executing anything."""
    row["reused"] = False
    try:
        parent = portable._plain_path(root / "items" / row["item_id"], directory=True)
        candidates = list(islice(parent.iterdir(), 102))
        if not candidates:
            if row["prepared"] is not None or row["completion_sha256"] is not None:
                raise ValueError("recorded prepared workspace is missing")
            return row if row["status"] == "blocked" else _state(row, "pending")
        for candidate in candidates:
            portable._plain_path(candidate, directory=True)
        if len(candidates) != 1:
            return _state(row, "needs_reconciliation", "multiple or ambiguous workspace candidates")
        workspace = candidates[0]
        preflight = workspace / "preflight.json"
        if not preflight.exists() and not preflight.is_symlink():
            return _state(
                row, "needs_reconciliation", "partial workspace without durable preflight"
            )
        prepared, checked = _workspace(root, row, workspace)
        row["prepared"], row["reused"] = prepared, True
        durable = _completion_path(root, row)
        if durable.exists() or durable.is_symlink():
            raw = portable._read(durable, portable._LIMITS["receipt.json"])
            if (
                row["completion_sha256"] is not None
                and portable._sha(raw) != row["completion_sha256"]
            ):
                raise ValueError("persisted completion receipt changed")
            completion = _verify_completion(row, raw, checked)
            if row["completion"] is not None and row["completion"] != completion:
                raise ValueError("persisted completion result changed")
            row.update(completion=completion, completion_sha256=portable._sha(raw))
            return _state(row, "completed")
        if row["completion_sha256"] is not None or row["completion"] is not None:
            raise ValueError("persisted completion receipt is missing")
        if _has_host_state(prepared, row["output_name"]):
            return _state(
                row, "needs_reconciliation", "Host database or output exists; receipt required"
            )
        return _state(row, "ready")
    except _ERRORS as exc:
        return _state(row, "blocked", str(exc))


def inspect_rpe_handoff_batch(batch: Path) -> dict:
    """Revalidate every item in input order; preserve all uncertain artifacts."""
    with _locked(batch) as (root, connection):
        rows = []
        for row in _rows(connection):
            _refresh(root, row)
            _save(connection, row)
            rows.append(row)
        return _inspection(rows)


def prepare_rpe_handoff_batch_item(batch: Path, item_id: str) -> dict:
    """Import once or reuse fully verified evidence; never start a Host operation."""
    with _locked(batch) as (root, connection):
        row = _refresh(root, _get(connection, item_id))
        if (
            row["status"] == "blocked"
            and row["prepared"] is None
            and row["completion_sha256"] is None
            and not any((root / "items" / row["item_id"]).iterdir())
        ):
            _state(row, "pending")
        if row["status"] != "pending":
            _save(connection, row)
            return _result(row)
        row["attempts"] += 1
        _save(connection, row)  # Durable intent, with the independent SQLite lock still held.
        try:
            imported = portable.import_rpe_handoff_bundle(
                Path(row["bundle"]),
                trusted_sha256=row["trusted_sha256"],
                workspace_parent=root / "items" / row["item_id"],
                output_name=row["output_name"],
            )
            row["prepared"] = imported
            _refresh(root, row)
            row["reused"] = False
        except Exception as exc:
            # An importer may have durably published before its return was lost.
            _refresh(root, row)
            if row["status"] == "pending":
                _state(row, "blocked", str(exc))
        _save(connection, row)
        return _result(row)


def _publish_receipt(path: Path, raw: bytes) -> None:
    """Atomically publish durable raw receipt bytes; never overwrite prior evidence."""
    descriptor, filename = tempfile.mkstemp(prefix=".receipt-", dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
        portable._fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def complete_rpe_handoff_batch_item(batch: Path, item_id: str, *, receipt: Path) -> dict:
    """Verify a trusted successful fresh Host receipt and persist its original bytes."""
    with _locked(batch) as (root, connection):
        row = _refresh(root, _get(connection, item_id))
        try:
            raw = portable._read(receipt, portable._LIMITS["receipt.json"])
            if row["prepared"] is None or row["status"] == "blocked":
                raise ValueError(row["error"] or "item has no verified prepared workspace")
            if row["completion_sha256"] is not None:
                if portable._sha(raw) != row["completion_sha256"]:
                    raise ValueError("conflicting completion receipt")
                row["reused"] = True
            else:
                _, checked = _workspace(root, row, Path(row["prepared"]["workspace"]))
                completion = _verify_completion(row, raw, checked)
                durable = _completion_path(root, row)
                if durable.exists() or durable.is_symlink():
                    if portable._read(durable, portable._LIMITS["receipt.json"]) != raw:
                        raise ValueError("conflicting persisted completion receipt")
                else:
                    _publish_receipt(durable, raw)
                row.update(
                    completion=completion, completion_sha256=portable._sha(raw), reused=False
                )
                _state(row, "completed")
        except _ERRORS as exc:
            _state(row, "blocked", str(exc))
        _save(connection, row)
        return _result(row)

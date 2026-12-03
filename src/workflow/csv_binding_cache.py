"""Private full-request parameter reuse; source readiness is checked on every hit.

This module does not call a model, approve an operation or prove natural-language
business semantics. The private cache owner and original request are trusted.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from src.evidence.common import stable_digest
from src.evidence.rpe_csv import MAX_CSV_BYTES, _table
from src.workflow import csv_intent, csv_template

_SCHEMA = "uaek.csv-binding-cache/v1"
_MAX_ENTRY_BYTES = 65_536
_TTL_SECONDS = 86400
_RENDERER_REVISION = hashlib.sha256(Path(csv_template.__file__).read_bytes()).hexdigest()
_INTENT_REVISION = hashlib.sha256(Path(csv_intent.__file__).read_bytes()).hexdigest()
_CACHE_REVISION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _read_regular(path: Path, limit: int, *, private: bool = False) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("expected a bounded regular CSV or cache file")
        if private and (
            before.st_mode & 0o077 or hasattr(os, "getuid") and before.st_uid != os.getuid()
        ):
            raise ValueError("cache entry must be private and user-owned")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (
            len(data) != before.st_size
            or len(data) > limit
            or (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            )
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        ):
            raise ValueError("CSV or cache file changed while reading")
    return data


def _directory(value: Path | str) -> Path:
    if not isinstance(value, (Path, str)) or not str(value).strip():
        raise ValueError("cache must name a private directory")
    path = Path(value).expanduser().absolute()
    if any(p.is_symlink() for p in (*path.parents, path)):
        raise ValueError("cache path must not contain symlinks")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_mode & 0o077
        or hasattr(os, "getuid")
        and info.st_uid != os.getuid()
    ):
        raise ValueError("cache must be a private user-owned directory")
    return path


def _context(request, columns, model_key) -> tuple[str, list[str]]:
    checked = csv_intent._columns(columns)
    identity = csv_intent._request_identity(request, checked, "full")
    if (
        type(model_key) is not dict
        or set(model_key) != {"provider", "model", "version"}
        or any(
            type(v) is not str or not v.strip() or len(v.encode("utf-8")) > 4096
            for v in model_key.values()
        )
    ):
        raise ValueError("model_key requires explicit provider, model and version strings")
    key = stable_digest(
        {
            "schema": _SCHEMA,
            "request_sha256": identity,
            "columns": checked,
            "model_key": model_key,
            "intent_revision": _INTENT_REVISION,
            "renderer_revision": _RENDERER_REVISION,
            "cache_revision": _CACHE_REVISION,
        }
    )
    return key, checked


def _canonical_binding(binding, request, columns) -> dict[str, Any]:
    if (
        type(binding) is not dict
        or binding.get("status") != "ready"
        or binding.get("request_bound") is not True
        or type(binding.get("parameters")) is not dict
    ):
        raise ValueError("ready binding associated with the original request is required")
    expected = csv_intent.bind_csv_intent_reply(
        json.dumps(binding["parameters"], ensure_ascii=False, allow_nan=False),
        columns,
        request=request,
    )
    if binding != expected:
        raise ValueError("binding plan or request identity changed")
    return expected


def _source_table(
    columns: list[str], source: Path | str
) -> tuple[list[str], list[tuple[str, ...]], dict[str, Any]]:
    checked = csv_intent._columns(columns)
    if not isinstance(source, (str, Path)) or not str(source).strip():
        raise ValueError("CSV source must name a bounded regular file")
    path = Path(source).expanduser().absolute()
    if any(p.is_symlink() for p in (*path.parents, path)):
        raise ValueError("CSV source path must not contain symlinks")
    try:
        raw = _read_regular(path, MAX_CSV_BYTES)
        header, rows = _table(raw)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise ValueError("invalid regular UTF-8 CSV source") from exc
    if header != checked:
        raise ValueError("source header order differs from the original request columns")
    summary = {
        "schema": "uaek.csv-source-preflight/v1",
        "passed": True,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "source_bytes": len(raw),
        "columns_sha256": stable_digest(checked),
        "row_count": len(rows),
    }
    return checked, rows, summary


def preflight_csv_intent_source(columns, source) -> dict[str, Any]:
    """Check bounded CSV structure before model parameters are available."""
    return _source_table(columns, source)[2]


def preflight_csv_intent_binding(binding, request, columns, source) -> dict[str, Any]:
    """Check source schema and the keys of rows that actually reach deduplication."""
    checked = csv_intent._columns(columns)
    expected = _canonical_binding(binding, request, checked)
    checked, rows, summary = _source_table(checked, source)
    parameters = expected["parameters"]
    key_index = checked.index(parameters["key"])
    filter_index = checked.index(parameters["region_column"])
    eligible = 0
    for row_number, row in enumerate(rows, 2):
        if parameters["order"] == "filter_first" and row[filter_index] != parameters["region"]:
            continue
        eligible += 1
        if not row[key_index].strip():
            raise ValueError(f"dedup key is blank in source row {row_number}")
    return {
        **summary,
        "schema": "uaek.csv-binding-preflight/v1",
        "request_sha256": expected["request_sha256"],
        "eligible_key_rows": eligible,
        "scope": "structural readiness only; Host must rebind source and obtain fresh approval",
    }


def _read_entry(directory: Path, key: str):
    try:
        raw = _read_regular(directory / (key + ".json"), _MAX_ENTRY_BYTES, private=True)
        record = csv_intent._json_value(raw.decode("utf-8"))
        if type(record) is not dict or set(record) != {
            "schema",
            "key",
            "created_at",
            "parameters",
            "sha256",
        }:
            return None, "invalid_entry"
        checksum = record.pop("sha256")
        if (
            record["schema"] != _SCHEMA
            or record["key"] != key
            or checksum != stable_digest(record)
            or type(record["parameters"]) is not dict
        ):
            return None, "invalid_entry"
        timestamp = record["created_at"]
        if (
            type(timestamp) not in (int, float)
            or not math.isfinite(timestamp)
            or not 0 <= time.time() - timestamp <= _TTL_SECONDS
        ):
            return None, "expired"
        return record["parameters"], None
    except FileNotFoundError:
        return None, "not_found"
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return None, "invalid_entry"


def store_csv_binding(
    cache_dir,
    binding,
    *,
    request,
    columns,
    model_key,
    source,
    expected_source_sha256=None,
):
    """Store only normalized parameters after request and current-source checks."""
    key, checked = _context(request, columns, model_key)
    expected = _canonical_binding(binding, request, checked)
    preflight = preflight_csv_intent_binding(expected, request, checked, source)
    if expected_source_sha256 is not None and preflight["source_sha256"] != expected_source_sha256:
        raise ValueError("CSV source changed since prepare; prepare again")
    record = {
        "schema": _SCHEMA,
        "key": key,
        "created_at": time.time(),
        "parameters": expected["parameters"],
    }
    record["sha256"] = stable_digest(record)
    raw = json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
    result = {
        "status": "not_stored",
        "key": key,
        "binding": expected,
        "preflight": preflight,
        "model_invoked": False,
        "usage": None,
    }
    if len(raw) > _MAX_ENTRY_BYTES:
        return dict(result, reason="entry_too_large")
    temporary = None
    try:
        directory = _directory(cache_dir)
        descriptor, temporary = tempfile.mkstemp(prefix=".binding-", dir=directory)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / (key + ".json"))
        return dict(result, status="stored")
    except OSError:
        return dict(result, reason="write_error")
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass


def lookup_csv_binding(cache_dir, *, request, columns, model_key, source):
    """Return hit, miss or rejected, without any automatic model or Host action."""
    key, checked = _context(request, columns, model_key)
    parameters, reason = _read_entry(_directory(cache_dir), key)
    result = {"status": "miss", "key": key, "reason": reason, "model_invoked": False, "usage": None}
    if parameters is None:
        return result
    try:
        binding = csv_intent.bind_csv_intent_reply(
            json.dumps(parameters, ensure_ascii=False, allow_nan=False),
            checked,
            request=request,
        )
        if binding["status"] != "ready":
            return dict(result, reason="invalid_entry")
    except (ValueError, TypeError, RecursionError):
        return dict(result, reason="invalid_entry")
    try:
        preflight = preflight_csv_intent_binding(binding, request, checked, source)
    except (ValueError, OSError) as exc:
        return dict(result, status="rejected", reason="source_preflight_failed", error=str(exc))
    return dict(result, status="hit", reason=None, binding=binding, preflight=preflight)

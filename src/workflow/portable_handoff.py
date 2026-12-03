"""Bounded portable CSV evidence; import prepares a fresh, unapproved Host draft.

The caller must obtain the outer SHA-256 through a trusted channel. A manifest
identifies bytes; neither it nor an optional SQLite snapshot authenticates rows.
Receipt paths are inert evidence and are never used to locate input files.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import struct
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from src.evidence.rpe_csv import DEDUP, FILTER, verify_rpe_step
from src.workflow.handoff import create_rpe_handoff
from src.workflow.planner_response import validate_planner_response
from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive

SCHEMA = "uaek.rpe-handoff-bundle/v1"
MAX_JSON_BYTES = 64 * 1024
MAX_SQLITE_BYTES = 64 * 1024 * 1024
MAX_PAYLOAD_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_BYTES = 129 * 1024 * 1024
_BASE = {
    "manifest.json",
    "receipt.json",
    "source.csv",
    "artifact.csv",
    "packet.json",
    "expected-step.json",
    "response.json",
}
_SNAPSHOT = {"snapshot.sqlite", "snapshot-manifest.json"}
_LIMITS = {name: MAX_JSON_BYTES for name in _BASE | _SNAPSHOT}
_LIMITS.update(
    {
        "receipt.json": 8 * 1024 * 1024,
        "source.csv": 16 * 1024 * 1024,
        "artifact.csv": 16 * 1024 * 1024,
        "snapshot.sqlite": MAX_SQLITE_BYTES,
    }
)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _object(raw: bytes) -> dict[str, Any]:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON field")
        return result

    def invalid(value):
        raise ValueError(f"invalid JSON constant: {value}")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid JSON metadata") from exc
    if type(value) is not dict:
        raise ValueError("JSON metadata must be an object")
    return value


def _plain_path(value: Path, *, directory: bool = False) -> Path:
    if not isinstance(value, Path):
        raise TypeError("file inputs must be pathlib.Path values")
    path = Path(os.path.abspath(value))
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("symlink paths are not allowed")
        if current != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("path parent must be a real directory")
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode):
        raise ValueError("expected a real directory" if directory else "expected a regular file")
    return path


def _identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(path: Path, limit: int) -> bytes:
    path = _plain_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError(f"expected a regular file of at most {limit} bytes")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        final = _plain_path(path).lstat()
        if (
            len(raw) != before.st_size
            or _identity(before) != _identity(after)
            or (_identity(before) != _identity(final))
        ):
            raise ValueError("file changed while reading")
    return raw


def _write(path: Path, raw: bytes) -> None:
    path.write_bytes(raw)
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def _fsync_directory(path: Path) -> None:
    # Directory fsync is available on the supported POSIX transfer targets.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _validate_payload(
    payload: dict[str, bytes],
    stage: Path,
    *,
    materialize: bool = True,
) -> dict[str, Any]:
    """Re-use the evidence and response gates on frozen, caller-supplied bytes."""
    for name, raw in payload.items():
        if name.endswith(".json"):
            _object(raw)
        if materialize:
            _write(stage / name, raw)
    receipt, source, artifact = (
        stage / name for name in ("receipt.json", "source.csv", "artifact.csv")
    )
    step = verify_rpe_step(receipt, source=source, artifact=artifact)
    if step["capability"] not in (DEDUP, FILTER):
        raise ValueError("portable handoff supports CSV FILTER or DEDUP only")
    packet = _object(payload["packet.json"])
    contract = packet.get("planning_contract")
    if type(contract) is not dict:
        raise ValueError("explicit planning_contract is required")
    remaining = packet.get("remaining")
    constraints = packet.get("constraints")
    if not isinstance(remaining, str):
        raise ValueError("remaining must give the next session a nonempty goal")
    if not isinstance(constraints, list):
        raise ValueError("constraints must be an ordered list of nonempty strings")
    rebuilt = create_rpe_handoff(
        receipt,
        source=source,
        artifact=artifact,
        remaining=remaining,
        constraints=constraints,
        remaining_after_next=contract.get("remaining_after_next"),
    )
    if rebuilt != packet:
        raise ValueError("stored packet differs from reconstructed evidence")
    checked = validate_planner_response(
        stage / "packet.json", stage / "response.json", expected_step=stage / "expected-step.json"
    )
    if checked["capability"] not in (DEDUP, FILTER):
        raise ValueError("portable next step must be CSV FILTER or DEDUP")
    snapshot = None
    if "snapshot.sqlite" in payload:
        snapshot = verify_sqlite_archive(
            stage / "snapshot-manifest.json", snapshot=stage / "snapshot.sqlite"
        )
        snapshot.pop("snapshot", None)
    return {
        "packet": packet,
        "checked_response": checked,
        "step": step,
        "snapshot_verification": snapshot,
    }


def _check_sizes(payload: dict[str, bytes]) -> None:
    if set(payload) not in (_BASE, _BASE | _SNAPSHOT):
        raise ValueError("bundle must contain exactly the fixed 7 or 9 roles")
    if sum(map(len, payload.values())) > MAX_PAYLOAD_BYTES:
        raise ValueError("bundle payload exceeds 128 MiB")
    for name, raw in payload.items():
        if len(raw) > _LIMITS[name]:
            raise ValueError(f"{name} exceeds {_LIMITS[name]} bytes")


def _zip_envelope(raw: bytes) -> None:
    """Bound ZIP metadata allocation before zipfile parses its central directory.

    This fixed 7/9-role format has no comments, prefixes, ZIP64 or multiple disks.
    A small central-directory ceiling also bounds allocation if counts are forged.
    """
    if len(raw) < 22 or not raw.startswith(b"PK\x03\x04"):
        raise ValueError("expected a fixed ZIP archive without a prefix")
    signature, disk, central_disk, disk_count, count, size, offset, comment = struct.unpack(
        "<4s4H2LH",
        raw[-22:],
    )
    if (
        signature != b"PK\x05\x06"
        or disk != 0
        or central_disk != 0
        or count not in (7, 9)
        or disk_count != count
        or comment != 0
        or size == 0xFFFFFFFF
        or offset == 0xFFFFFFFF
        or not 46 * count <= size <= 16 * 1024
        or offset < 30
        or offset + size != len(raw) - 22
        or raw[offset : offset + 4] != b"PK\x01\x02"
    ):
        raise ValueError("unsupported ZIP envelope or central metadata bounds")


def _zip_member_header(raw: bytes, info: zipfile.ZipInfo) -> None:
    """Enforce the fixed exporter's non-ZIP64, zero-extra local member format."""
    offset = info.header_offset
    if offset < 0 or offset + 30 > len(raw):
        raise ValueError("ZIP local header is outside archive bounds")
    header = struct.unpack_from("<4s5H3L2H", raw, offset)
    if (
        header[0] != b"PK\x03\x04"
        or header[1] >= 45
        or header[7] == 0xFFFFFFFF
        or header[8] == 0xFFFFFFFF
        or header[10] != 0
        or offset + 30 + header[9] > len(raw)
        or header[3] != zipfile.ZIP_STORED
        or header[2] & (1 | 0x40 | 0x2000)
    ):
        raise ValueError("unsupported ZIP local member header, ZIP64 or extra fields")


def _unpack(raw: bytes) -> dict[str, bytes]:
    _zip_envelope(raw)
    payload = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = [info.filename for info in entries]
            if len(entries) not in (7, 9) or len({name.casefold() for name in names}) != len(names):
                raise ValueError("invalid or duplicate bundle role names")
            if set(names) not in (_BASE, _BASE | _SNAPSHOT):
                raise ValueError("unexpected or missing bundle role")
            if sum(info.file_size for info in entries) > MAX_PAYLOAD_BYTES:
                raise ValueError("bundle payload exceeds 128 MiB")
            for info in entries:
                mode = info.external_attr >> 16
                if (
                    info.orig_filename != info.filename
                    or info.filename not in _LIMITS
                    or info.is_dir()
                    or info.flag_bits & (1 | 0x40 | 0x2000)
                    or info.compress_type != zipfile.ZIP_STORED
                    or info.extract_version >= 45
                    or info.extra
                    or info.compress_size != info.file_size
                    or info.file_size > _LIMITS[info.filename]
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                    or info.external_attr & 0x10
                ):
                    raise ValueError("unsupported ZIP member type, compression, encryption or size")
                _zip_member_header(raw, info)
                payload[info.filename] = archive.read(info)
        _check_sizes(payload)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as exc:
        raise ValueError("invalid ZIP archive, bounds or CRC") from exc
    manifest = _object(payload["manifest.json"])
    if set(manifest) != {"schema", "members"} or manifest["schema"] != SCHEMA:
        raise ValueError("invalid portable handoff manifest")
    wanted = {
        name: {"sha256": _sha(data), "size": len(data)}
        for name, data in payload.items()
        if name != "manifest.json"
    }
    if type(manifest["members"]) is not dict or manifest["members"] != wanted:
        raise ValueError("bundle manifest SHA-256 or size mismatch")
    return payload


def _verified(bundle: Path, trusted_sha256: str) -> tuple[dict[str, bytes], dict[str, Any]]:
    if type(trusted_sha256) is not str or not re.fullmatch("[0-9a-f]{64}", trusted_sha256):
        raise ValueError("trusted_sha256 must be a lowercase SHA-256 digest")
    raw = _read(bundle, MAX_ARCHIVE_BYTES)
    if _sha(raw) != trusted_sha256:
        raise ValueError("bundle SHA-256 differs from trusted_sha256")
    payload = _unpack(raw)
    with tempfile.TemporaryDirectory(prefix="uaek-bundle-verify-") as temporary:
        checked = _validate_payload(payload, Path(temporary))
    return payload, checked


def export_rpe_handoff_bundle(
    destination: Path,
    *,
    receipt: Path,
    source: Path,
    artifact: Path,
    remaining: str,
    constraints: list[str],
    remaining_after_next: str,
    expected_step: Path,
    response: Path,
    database: Path | None = None,
) -> dict[str, Any]:
    """Exclusively publish frozen evidence; JSON arguments are original-byte Paths."""
    if not isinstance(destination, Path):
        raise TypeError("destination must be a pathlib.Path")
    parent = _plain_path(destination.parent, directory=True)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"bundle already exists: {destination}")
    payload = {
        name: _read(path, _LIMITS[name])
        for name, path in (
            ("receipt.json", receipt),
            ("source.csv", source),
            ("artifact.csv", artifact),
            ("expected-step.json", expected_step),
            ("response.json", response),
        )
    }
    temporary_archive = None
    with tempfile.TemporaryDirectory(prefix=".uaek-bundle-stage-", dir=parent) as temporary:
        stage = Path(temporary)
        for name, raw in payload.items():
            if name.endswith(".json"):
                _object(raw)
            _write(stage / name, raw)
        packet = create_rpe_handoff(
            stage / "receipt.json",
            source=stage / "source.csv",
            artifact=stage / "artifact.csv",
            remaining=remaining,
            constraints=constraints,
            remaining_after_next=remaining_after_next,
        )
        payload["packet.json"] = _json_bytes(packet)
        if database is not None:
            database = _plain_path(database)
            _read(database, MAX_SQLITE_BYTES)
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = Path(str(database) + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    _plain_path(sidecar)
                    if sidecar.stat().st_size > MAX_SQLITE_BYTES:
                        raise ValueError("SQLite sidecar exceeds size limit")
            manifest = archive_sqlite(database, stage / "snapshot.sqlite")
            payload["snapshot.sqlite"] = _read(stage / "snapshot.sqlite", MAX_SQLITE_BYTES)
            payload["snapshot-manifest.json"] = _json_bytes(manifest)
        payload["manifest.json"] = _json_bytes(
            {
                "schema": SCHEMA,
                "members": {
                    name: {"sha256": _sha(raw), "size": len(raw)} for name, raw in payload.items()
                },
            }
        )
        _check_sizes(payload)
        _validate_payload(payload, stage)
        descriptor, filename = tempfile.mkstemp(prefix=".uaek-bundle-", dir=parent)
        os.close(descriptor)
        temporary_archive = Path(filename)
        published = False
        try:
            with zipfile.ZipFile(temporary_archive, "w", compression=zipfile.ZIP_STORED) as archive:
                for name in sorted(payload):
                    info = zipfile.ZipInfo(name)
                    info.create_system = 3
                    info.external_attr = (stat.S_IFREG | 0o600) << 16
                    archive.writestr(info, payload[name])
            raw = _read(temporary_archive, MAX_ARCHIVE_BYTES)
            _unpack(raw)
            with temporary_archive.open("rb") as stream:
                os.fsync(stream.fileno())
            _plain_path(parent, directory=True)
            os.link(temporary_archive, destination)
            published = True
            _fsync_directory(parent)
            return {
                "schema": SCHEMA,
                "status": "exported",
                "bundle": str(destination),
                "sha256": _sha(raw),
                "size": len(raw),
                "members": sorted(payload),
            }
        except BaseException:
            if (
                published
                and destination.exists()
                and os.path.samestat(
                    destination.lstat(),
                    temporary_archive.lstat(),
                )
            ):
                destination.unlink()
            raise
        finally:
            temporary_archive.unlink(missing_ok=True)


def verify_rpe_handoff_bundle(bundle: Path, *, trusted_sha256: str) -> dict[str, Any]:
    """Verify bounded archive bytes and existing gates without following old paths."""
    try:
        payload, checked = _verified(bundle, trusted_sha256)
    except sqlite3.Error as exc:
        raise ValueError("invalid SQLite snapshot") from exc
    return {
        "schema": SCHEMA,
        "passed": True,
        "sha256": trusted_sha256,
        "members": sorted(payload),
        **checked,
    }


def _output_name(name: str) -> None:
    reserved = _BASE | _SNAPSHOT | {"fresh-host.sqlite", "next-request.json", "preflight.json"}
    if (
        type(name) is not str
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.csv", name)
        or len(name) > 128
        or name.casefold() in reserved
        or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".")[0], re.IGNORECASE)
    ):
        raise ValueError("output_name must be a safe, nonreserved ASCII CSV basename")


def _request(
    packet: dict[str, Any], checked: dict[str, Any], artifact: bytes, output_name: str
) -> dict[str, Any]:
    encoding = "utf-8-sig" if artifact.startswith(b"\xef\xbb\xbf") else "utf-8"
    artifact.decode(encoding)  # Reject bytes that cannot be processed by this bounded CSV draft.
    execution = {
        **checked["options"],
        "input_path": "artifact.csv",
        "output_path": output_name,
        "encoding": encoding,
        "delimiter": ",",
    }
    return {
        "raw": packet["remaining"],
        "draft": {
            "capability": checked["capability"],
            "constraints": packet["constraints"],
            "execution": execution,
            "requirements": [
                {
                    "text": packet["remaining"],
                    "quote": None,
                    "fields": [
                        "/capability",
                        "/constraints",
                        *("/execution/" + key for key in execution),
                    ],
                }
            ],
            "unresolved": [],
        },
    }


def import_rpe_handoff_bundle(
    bundle: Path,
    *,
    trusted_sha256: str,
    workspace_parent: Path,
    output_name: str = "continued.csv",
) -> dict[str, Any]:
    """Prepare fresh private evidence and an unapproved request; never create Host/DB."""
    _output_name(output_name)
    parent = _plain_path(workspace_parent, directory=True)
    try:
        payload, checked = _verified(bundle, trusted_sha256)
    except sqlite3.Error as exc:
        raise ValueError("invalid SQLite snapshot") from exc
    request = _request(
        checked["packet"], checked["checked_response"], payload["artifact.csv"], output_name
    )
    _plain_path(parent, directory=True)
    workspace = Path(tempfile.mkdtemp(prefix="uaek-rpe-", dir=parent))
    try:
        os.chmod(workspace, 0o700)
        for name, raw in payload.items():
            _write(workspace / name, raw)
        if "snapshot.sqlite" in payload:
            os.chmod(workspace / "snapshot.sqlite", 0o400)
        request_path, fresh_db = workspace / "next-request.json", workspace / "fresh-host.sqlite"
        _write(request_path, _json_bytes(request))
        result = {
            "status": "ready_for_fresh_host",
            "workspace": str(workspace),
            "fresh_db": str(fresh_db),
            "request_path": str(request_path),
            "request": request,
            "upstream": {
                "bundle_sha256": trusted_sha256,
                "operation_id": checked["step"]["operation_id"],
                "run_id": checked["step"]["run_id"],
                "artifact_sha256": checked["step"]["output_sha256"],
            },
            "confirmation_required": True,
            "approval_inherited": False,
        }
        # Verify the materialized files, then publish ready metadata as the last file.
        actual = {name: _read(workspace / name, _LIMITS[name]) for name in payload}
        if actual != payload or _object(_read(request_path, MAX_JSON_BYTES)) != request:
            raise ValueError("materialized evidence or request changed")
        _validate_payload(actual, workspace, materialize=False)
        if fresh_db.exists() or fresh_db.is_symlink():
            raise ValueError("fresh Host database path must be absent")
        _write(workspace / "preflight.json", _json_bytes(result))
        _fsync_directory(workspace)
        if _object(_read(workspace / "preflight.json", MAX_JSON_BYTES)) != result:
            raise ValueError("ready metadata changed")
        return result
    except BaseException:

        def remove_readonly(function, path, error_info):
            # Windows deletion of a read-only snapshot needs its read-only flag cleared.
            # This callback is scoped to the one self-created evidence workspace.
            if (
                os.name != "nt"
                or not isinstance(error_info[1], PermissionError)
                or not Path(path).is_relative_to(workspace)
                or Path(path).name != "snapshot.sqlite"
            ):
                raise error_info[1]
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
            function(path)

        shutil.rmtree(workspace, onerror=remove_readonly)
        raise

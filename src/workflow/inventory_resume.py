"""Resume one RPE inventory receipt and retry explicit lock contention."""

import hashlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from src.workflow.portable_handoff import _object, _read

_RPE_SCHEMA = "rpe.inventory-rehearsal-resume/v1"
MAX_ATTEMPTS = 32
MAX_DELAY_SECONDS = 4.0


def _accepted_digest(receipt: Path, expected: object) -> str:
    # Validate the bytes and terminal fields together, including concurrent file changes.
    raw = _read(receipt, receipt.stat().st_size)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected:
        raise ValueError("terminal receipt SHA-256 differs from the RPE response")
    saved = _object(raw)
    if saved.get("status") != "passed" or saved.get("cleanup_complete") is not True:
        raise ValueError("RPE receipt is not a completed, accepted inventory")
    return digest


def resume_release_inventory(
    receipt: Path,
    rpe_script: Path,
    *,
    max_attempts: int = 8,
    retry_delay_seconds: float = 0.5,
) -> dict[str, Any]:
    """Execute RPE against one canonical path, retrying only its typed busy response."""
    if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise ValueError(f"max_attempts must be between 1 and {MAX_ATTEMPTS}")
    if not 0 <= retry_delay_seconds <= MAX_DELAY_SECONDS:
        raise ValueError(f"retry_delay_seconds must be between 0 and {MAX_DELAY_SECONDS}")
    # RPE checks the receipt basename itself, including symlinks. Resolve only the parent.
    receipt = receipt.parent.resolve() / receipt.name
    argv = [sys.executable, str(rpe_script.absolute()), "--resume", str(receipt), "--resume-json"]
    result: dict[str, Any] = {"schema": "uaek.release-inventory-resume/v1", "status": "error"}
    started = time.monotonic()
    delay = retry_delay_seconds
    for attempt in range(1, max_attempts + 1):
        result.update(attempts=attempt, busy_retries=attempt - 1, rpe_exit_code=None)
        child = None
        try:
            child = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True)
            result["rpe_exit_code"] = child.returncode
            reply = _object(child.stdout)
            if reply.get("schema") != _RPE_SCHEMA:
                raise ValueError("unexpected RPE resume response schema")
            status = reply.get("status")
            if child.returncode == 75 and status == "busy":
                if attempt == max_attempts:
                    result["status"] = "busy_exhausted"
                    break
                time.sleep(delay)
                delay = min(delay * 2, MAX_DELAY_SECONDS)
                continue
            if child.returncode != 0 or status not in ("accepted", "already_accepted"):
                message = reply.get("error") or reply.get("message")
                raise ValueError(f"RPE exit {child.returncode}, status {status!r}: {message or ''}")
            digest = _accepted_digest(receipt, reply.get("receipt_sha256"))
            result.update(status=status, receipt_sha256=digest)
        except (OSError, ValueError) as exc:
            result["error"] = str(exc)
            if child is not None and child.stderr:
                diagnostic = child.stderr[-1600:].decode("utf-8", errors="replace")
                result["rpe_stderr"] = diagnostic.strip()
        break
    result["elapsed_seconds"] = round(time.monotonic() - started, 6)
    return result

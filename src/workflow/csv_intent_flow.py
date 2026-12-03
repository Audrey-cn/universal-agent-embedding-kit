"""Public local prepare/complete orchestration; transport and approval stay caller-owned.

Prepared metadata is a trusted caller artifact, not a signed model receipt. Its
digests detect mismatches, not forgery by its owner. Only normalized parameters
are cached; original requests and prepared metadata are never put in that cache.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from src.evidence.common import stable_digest
from src.workflow import csv_binding_cache as cache
from src.workflow import csv_intent

_SCHEMA = "uaek.csv-intent-flow/v1"
_PREPARED_SCHEMA = "uaek.csv-intent-prepared/v1"
_FLOW_REVISION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
_PREPARED_FIELDS = {
    "schema",
    "request",
    "columns",
    "model_key",
    "source",
    "source_preflight",
    "cache_dir",
    "cache_key",
    "request_sha256",
    "flow_revision",
    "prepared_sha256",
}


def _result(status: str, **fields) -> dict[str, Any]:
    return {
        "schema": _SCHEMA,
        "status": status,
        "planning_required": status == "needs_planning",
        "binding": None,
        "preflight": None,
        "request": None,
        "prepared": None,
        "cache": None,
        **fields,
    }


def _rejected(reason: str, error: str, **fields) -> dict[str, Any]:
    return _result("rejected", reason=reason, error=error, **fields)


def prepare_csv_intent(
    goal: str,
    columns: list[str],
    *,
    model_key: dict[str, str],
    source: Path | str,
    cache_dir: Path | str,
) -> dict[str, Any]:
    """Read current source, reuse a binding or emit an explicit full model request.

    No model transport is accepted or invoked. A miss requires the caller to
    preserve the returned prepared object and send its request to its own model.
    """
    request = csv_intent.build_csv_intent_request(goal, columns)
    key, checked = cache._context(request, columns, model_key)
    if not isinstance(cache_dir, (str, Path)) or not str(cache_dir).strip():
        raise ValueError("cache must name a private directory")
    local = {"local_model_invoked": False}
    try:
        structural = cache.preflight_csv_intent_source(checked, source)
    except (ValueError, OSError) as exc:
        return _rejected("source_preflight_failed", str(exc), **local)
    lookup = cache.lookup_csv_binding(
        cache_dir,
        request=request,
        columns=checked,
        model_key=model_key,
        source=source,
    )
    cache_status = {"status": lookup["status"], "key": key, "reason": lookup["reason"]}
    if lookup["status"] == "rejected":
        return _rejected(lookup["reason"], lookup["error"], cache=cache_status, **local)
    if lookup["status"] == "hit":
        if lookup["preflight"]["source_sha256"] != structural["source_sha256"]:
            return _rejected(
                "source_changed",
                "CSV source changed during prepare; prepare again",
                cache=cache_status,
                **local,
            )
        return _result(
            "ready",
            binding=lookup["binding"],
            preflight=lookup["preflight"],
            cache=cache_status,
            **local,
        )
    prepared = {
        "schema": _PREPARED_SCHEMA,
        "request": request,
        "columns": checked,
        "model_key": dict(model_key),
        "source": str(Path(source).expanduser().absolute()),
        "source_preflight": structural,
        "cache_dir": str(Path(cache_dir).expanduser().absolute()),
        "cache_key": key,
        "request_sha256": stable_digest(request),
        "flow_revision": _FLOW_REVISION,
    }
    prepared["prepared_sha256"] = stable_digest(prepared)
    # JSON roundtrip detaches the output from mutable caller objects.
    encoded = json.dumps(prepared, ensure_ascii=False, allow_nan=False)
    if csv_intent._byte_length(encoded) > csv_intent._MAX_METADATA_BYTES:
        raise ValueError("prepared CSV intent metadata exceeds 65536 bytes")
    prepared = json.loads(encoded)
    return _result(
        "needs_planning",
        request=request,
        prepared=prepared,
        preflight=structural,
        cache=cache_status,
        **local,
    )


def _checked_prepared(prepared, model_key, request_sha256):
    if type(prepared) is not dict or set(prepared) != _PREPARED_FIELDS:
        raise ValueError("invalid original prepared CSV intent metadata fields")
    try:
        if csv_intent._byte_length(json.dumps(prepared, ensure_ascii=False, allow_nan=False)) > (
            csv_intent._MAX_METADATA_BYTES
        ):
            raise ValueError("prepared CSV intent metadata exceeds 65536 bytes")
        body = {k: v for k, v in prepared.items() if k != "prepared_sha256"}
        if (
            prepared["schema"] != _PREPARED_SCHEMA
            or prepared["flow_revision"] != _FLOW_REVISION
            or prepared["prepared_sha256"] != stable_digest(body)
        ):
            raise ValueError("original prepared CSV intent metadata changed or is stale")
        key, columns = cache._context(
            prepared["request"], prepared["columns"], prepared["model_key"]
        )
        identity = stable_digest(prepared["request"])
        if key != prepared["cache_key"] or identity != prepared["request_sha256"]:
            raise ValueError("original prepared CSV intent identity changed")
        for field in ("source", "cache_dir"):
            value = prepared[field]
            if type(value) is not str or str(Path(value).expanduser().absolute()) != value:
                raise ValueError("original prepared paths must be absolute")
    except (TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid original prepared CSV intent metadata") from exc
    # These labels must come from the caller's actual transport association.
    # They do not authenticate an external receipt or prove business semantics.
    cache._context(prepared["request"], columns, model_key)
    if model_key != prepared["model_key"]:
        raise ValueError("actual planning model identity differs from prepared model_key")
    if request_sha256 != identity:
        raise ValueError("actual planning request digest differs from original prepared request")
    return columns


def complete_csv_intent(
    prepared: dict[str, Any],
    reply: str,
    *,
    model_key: dict[str, str],
    request_sha256: str,
) -> dict[str, Any]:
    """Bind an actual reply to trusted prepared context and recheck current source.

    The caller owns transport/receipt authenticity and usage accounting. This
    function reports no aggregate invocation/usage status and grants no approval.
    A changed source requires another prepare, even if it remains valid CSV.
    """
    columns = _checked_prepared(prepared, model_key, request_sha256)
    receipt = {"planning_receipt": "caller_owned_unverified"}
    try:
        current = cache.preflight_csv_intent_source(columns, prepared["source"])
    except (ValueError, OSError) as exc:
        return _rejected("source_preflight_failed", str(exc), **receipt)
    if current != prepared["source_preflight"]:
        return _rejected(
            "source_changed", "CSV source changed since prepare; prepare again", **receipt
        )
    binding = csv_intent.bind_csv_intent_reply(reply, columns, request=prepared["request"])
    if binding["status"] != "ready":
        return _result("unsupported_or_ambiguous", binding=binding, preflight=current, **receipt)
    try:
        stored = cache.store_csv_binding(
            prepared["cache_dir"],
            binding,
            request=prepared["request"],
            columns=columns,
            model_key=model_key,
            source=prepared["source"],
            expected_source_sha256=current["source_sha256"],
        )
    except (ValueError, OSError) as exc:
        return _rejected("source_or_cache_preflight_failed", str(exc), **receipt)
    # Low-level cache-local model_invoked/usage fields do not describe planning.
    cache_status = {k: stored[k] for k in ("status", "key")}
    if "reason" in stored:
        cache_status["reason"] = stored["reason"]
    return _result(
        "ready",
        binding=stored["binding"],
        preflight=stored["preflight"],
        cache=cache_status,
        **receipt,
    )

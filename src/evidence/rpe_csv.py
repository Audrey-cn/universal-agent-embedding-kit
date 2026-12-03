"""Check trusted RPE Host exports and the bytes of a two-step customer CSV workflow.

The host owns authorization. The verifier checks the internal consistency of its
export and recomputes the independent business outcome from supplied CSV files.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from typing import Any

from src.evidence.common import JsonObjectSource, stable_digest
from src.evidence.rpe_json import (
    MAX_JSON_INPUT_BYTES,
    MAX_JSON_OUTPUT_BYTES,
    NORMALIZE,
    check_json_normalization,
    check_json_receipt,
)

DEDUP = "tabular.deduplicate"
FILTER = "tabular.filter"
MAX_RECEIPT_BYTES = 8 * 1024 * 1024
MAX_CSV_BYTES = 16 * 1024 * 1024
MAX_RECEIPT_DEPTH = 64
MAX_TABLE_CELLS = 1_000_000
MAX_DIFFERENCES = 100


def _read_snapshot(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError(f"expected a regular file of at most {limit} bytes")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (
            len(data) != before.st_size
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise ValueError("file changed while reading the snapshot")
        return data


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return doc


def _host_view(source: JsonObjectSource) -> dict[str, Any]:
    if isinstance(source, Mapping):
        view = dict(source)
        if len(json.dumps(view, ensure_ascii=False, allow_nan=False).encode()) > MAX_RECEIPT_BYTES:
            raise ValueError("receipt exceeds the size limit")
    else:
        view = json.loads(
            _read_snapshot(Path(source), MAX_RECEIPT_BYTES).decode("utf-8"),
            object_pairs_hook=_unique_object,
        )
    if not isinstance(view, dict):
        raise ValueError("receipt must be a JSON object")

    def check_depth(value: Any, depth: int) -> None:
        if depth > MAX_RECEIPT_DEPTH:
            raise ValueError(f"receipt nesting exceeds {MAX_RECEIPT_DEPTH} levels")
        if isinstance(value, dict):
            for child in value.values():
                check_depth(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                check_depth(child, depth + 1)

    check_depth(view, 0)
    return view


def _receipt(source: JsonObjectSource, capability: str | None = None) -> dict[str, Any]:
    view = _host_view(source)
    if "structuredContent" in view:
        if view.get("isError") is not False:
            raise ValueError("MCP tool reported an error")
        if not isinstance(view["structuredContent"], dict):
            raise ValueError("MCP structuredContent must be an embedded object")
        view = view["structuredContent"]
    confirmation, proposal_id = view["confirmation_id"], view["proposal_id"]
    if not isinstance(confirmation, str) or not re.fullmatch("[0-9a-f]{64}", confirmation):
        raise ValueError("missing confirmation")
    proposal = view["proposal"]
    document = {k: v for k, v in proposal.items() if k not in {"proposal_id", "proposal_sha256"}}
    if not (
        proposal_id
        == view["digest"]
        == proposal["proposal_sha256"]
        == proposal["proposal_id"]
        == stable_digest(document)
    ):
        raise ValueError("proposal digest mismatch")

    if capability is None:
        capability = proposal["draft"]["capability"]
    if capability not in (DEDUP, FILTER, NORMALIZE):
        raise ValueError("unsupported RPE handoff capability")
    run, execution = view["run"], view["execution_result"]
    if not all(record["status"] == "succeeded" for record in (view, run, execution)):
        raise ValueError("operation was not successfully executed")
    if run.get("source") == "recovery" or "original_run_id" in execution:
        raise ValueError(
            "unsupported_recovered_run: this export describes the recovery attempt; "
            "the verifier requires a direct execution receipt binding the original confirmation"
        )
    if (
        not isinstance(view["operation_id"], str)
        or not view["operation_id"].strip()
        or not isinstance(view["run_id"], str)
        or not view["run_id"].strip()
        or execution["confirmation_id"] != confirmation
        or execution["proposal_id"] != proposal_id
        or not (view["run_id"] == run["run_id"] == execution["run_id"])
        or not (view["event_id"] == run["event_id"] == "review-" + confirmation)
    ):
        raise ValueError("operation, confirmation or run linkage mismatch")
    proof = run["verification"]
    artifact = run["artifact"]
    if (
        artifact["published"] is not True
        or proof["passed"] is not True
        or run["verification_ok"] != 1
    ):
        raise ValueError("missing verified publication")
    anchors = [s["evidence"] for s in run["steps"] if s["stage"] == "plan"]
    complete = [s["evidence"] for s in run["steps"] if s["stage"] == "complete"]
    if len(anchors) != 1 or complete != [artifact] or view["artifact"] != artifact:
        raise ValueError("missing or inconsistent plan/publication records")
    plan = anchors[0]["plan"]
    excluded = {"goal", "source_ref", "session_id"}
    if capability == FILTER:
        excluded.add("output_format")
    plan_hash = stable_digest({k: v for k, v in plan.items() if k not in excluded})
    if not (
        plan["capability"] == capability == proposal["draft"]["capability"]
        and anchors[0]["plan_sha256"]
        == plan_hash
        == artifact["plan_sha256"]
        == proof["plan_sha256"]
        and plan["input_sha256"]
        == proof["input_sha256"]
        == artifact["input_sha256"]
        == proposal["input_sha256"]
        and artifact["sha256"] == proof["output_sha256"]
        and artifact["path"] == plan["output_path"]
    ):
        raise ValueError("capability, plan, input or output digest mismatch")
    approved = proposal.get("machine_contract")
    if not isinstance(approved, dict) or not approved:
        raise ValueError("unsupported_missing_machine_contract: approved execution details absent")
    if type(plan["contract_version"]) is not int or plan["contract_version"] != 1:
        raise ValueError("unsupported contract version")
    if capability == NORMALIZE:
        check_json_receipt(plan, proof, artifact)
        options = {"style": plan["style"]}
    elif plan["input_format"] != "csv":
        raise ValueError("expected a CSV input plan")
    elif capability == DEDUP:
        options = {k: plan[k] for k in ("key_columns", "keep", "sheet", "encoding", "delimiter")}
    else:
        options = json.loads(plan["options_json"], object_pairs_hook=_unique_object)
        if not isinstance(options, dict) or {"input_path", "output_path"}.intersection(options):
            raise ValueError("invalid filter plan options")
    executed = {
        "capability": capability,
        "contract_version": plan["contract_version"],
        "constraints": plan["constraints"],
        "execution": {
            **options,
            "input_path": plan["input_path"],
            "output_path": plan["output_path"],
        },
    }
    if stable_digest(approved) != stable_digest(executed):
        raise ValueError("executed plan differs from the approved machine contract")
    step = {
        "capability": capability,
        "operation_id": view["operation_id"],
        "run_id": run["run_id"],
        "confirmation_id": confirmation,
        "proposal_sha256": proposal_id,
        "plan_sha256": plan_hash,
        "input_path": plan["input_path"],
        "output_path": plan["output_path"],
        "input_sha256": proof["input_sha256"],
        "output_sha256": proof["output_sha256"],
        "contract_passed": True,
        "approved_contract_matches": True,
        "published": True,
        "options": options,
    }
    if capability == NORMALIZE:
        step["json_metrics"] = {
            key: proof[key] for key in ("input_bytes", "output_bytes", "root_type")
        }
    context = view.get("host_context", {})
    if not isinstance(context, dict):
        raise ValueError("expected host_context object")
    if "upstream_artifact" in context:
        upstream = context["upstream_artifact"]
        binding = [context.get("source_ref", "host-request"), view["operation_id"], upstream]
        step["upstream_artifact"] = upstream
        step["upstream_bound_to_proposal"] = proposal.get("source", {}).get(
            "source_ref"
        ) == "host:" + stable_digest(binding)
    return step


def verify_rpe_step(
    receipt: JsonObjectSource,
    *,
    source: Path,
    artifact: Path,
) -> dict[str, Any]:
    """Check one trusted Host export and the two explicitly supplied snapshots for handoff."""
    try:
        step = _receipt(receipt)
        if step.get("upstream_bound_to_proposal") is False:
            raise ValueError("declared upstream artifact is not bound to the approved proposal")
        is_json = step["capability"] == NORMALIZE
        original = _read_snapshot(Path(source), MAX_JSON_INPUT_BYTES if is_json else MAX_CSV_BYTES)
        published = _read_snapshot(
            Path(artifact), MAX_JSON_OUTPUT_BYTES if is_json else MAX_CSV_BYTES
        )
        for raw, field in ((original, "input_sha256"), (published, "output_sha256")):
            if hashlib.sha256(raw).hexdigest() != step[field]:
                raise ValueError(f"{field} differs from the supplied file")
        if is_json:
            check_json_normalization(
                original, published, step["options"]["style"], step["json_metrics"]
            )
    except (OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(f"unusable RPE step evidence: {exc}") from exc
    return step


def verify_rpe_csv_step(
    receipt: JsonObjectSource, *, source: Path, artifact: Path
) -> dict[str, Any]:
    """Check a single published CSV operation."""
    step = verify_rpe_step(receipt, source=source, artifact=artifact)
    if step["capability"] not in (DEDUP, FILTER):
        raise ValueError("expected a customer CSV capability")
    return step


def _table(data: bytes) -> tuple[list[str], list[tuple[str, ...]]]:
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if not header or not all(header) or len(set(header)) != len(header):
        raise ValueError("CSV must have a nonempty, unique column header")
    if len(header) > MAX_TABLE_CELLS:
        raise ValueError("CSV exceeds the supported cell count")
    rows: list[tuple[str, ...]] = []
    for row in reader:
        if len(row) != len(header):
            raise ValueError("CSV row width differs from header")
        if (len(rows) + 2) * len(header) > MAX_TABLE_CELLS:
            raise ValueError("CSV exceeds the supported cell count")
        rows.append(tuple(row))
    return header, rows


def _business(
    source: bytes,
    artifact: bytes,
    key: str,
    region_column: str,
    region: str,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    header, rows = _table(source)
    actual_header, actual = _table(artifact)
    identity, area = header.index(key), header.index(region_column)
    seen = set()
    expected = []
    for row in rows:
        if not row[identity].strip():
            raise ValueError(f"missing customer identifier in column {key}")
        if row[identity] not in seen:
            seen.add(row[identity])
            if row[area] == region:
                expected.append(row)
    expected_counts, actual_counts = Counter(expected), Counter(actual)
    missing_counts = expected_counts - actual_counts
    extra_counts = actual_counts - expected_counts
    missing = [dict(zip(header, row)) for row in islice(missing_counts.elements(), MAX_DIFFERENCES)]
    extra = [
        dict(zip(actual_header, row)) for row in islice(extra_counts.elements(), MAX_DIFFERENCES)
    ]
    correct_order = [step["capability"] for step in steps] == [DEDUP, FILTER]
    options = {s["capability"]: s["options"] for s in steps}
    same_parameters = (
        options[DEDUP].get("key_columns") == [key]
        and options[DEDUP].get("keep") == "first"
        and all(
            options[FILTER].get(k) == v
            for k, v in {"column": region_column, "operator": "equals", "value": region}.items()
        )
    )
    first_difference = None
    first_cell = None
    for i in range(max(len(expected), len(actual))):
        left = dict(zip(header, expected[i])) if i < len(expected) else None
        right = dict(zip(actual_header, actual[i])) if i < len(actual) else None
        if left != right:
            first_difference = {"data_row": i + 1, "expected": left, "actual": right}
            if left is not None and right is not None:
                for field in dict.fromkeys([*header, *actual_header]):
                    if left.get(field) != right.get(field):
                        first_cell = {
                            "data_row": i + 1,
                            "column": field,
                            "expected": left.get(field),
                            "actual": right.get(field),
                        }
                        break
            break
    matches = header == actual_header and expected == actual
    return {
        "passed": matches and correct_order and same_parameters,
        "evaluated": True,
        "operation_order_matches": correct_order,
        "parameters_match": same_parameters,
        "rows_and_order_match": matches,
        "expected_columns": header,
        "actual_columns": actual_header,
        "expected_row_count": len(expected),
        "actual_row_count": len(actual),
        "extra_rows": extra,
        "missing_rows": missing,
        "extra_row_count": extra_counts.total(),
        "missing_row_count": missing_counts.total(),
        "difference_sample_limit": MAX_DIFFERENCES,
        "first_differing_row": first_difference,
        "first_differing_cell": first_cell,
    }


def verify_customer_workflow(
    *,
    workflow_id: str,
    source: Path,
    intermediate: Path,
    artifact: Path,
    dedup_receipt: JsonObjectSource,
    filter_receipt: JsonObjectSource,
    key: str,
    region_column: str,
    region: str,
) -> dict[str, Any]:
    """Verify supplied snapshots without executing RPE or reading paths named inside receipts."""
    errors: list[str] = []
    steps: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    result: dict[str, Any] = {
        "schema": "uaek.rpe-customer-csv/v1",
        "workflow_id": workflow_id,
        "intent": {"key": key, "keep": "first", "region_column": region_column, "region": region},
        "steps": steps,
        "files_sha256": hashes,
        "content_chain_valid": False,
        "verified_handoff": False,
        "evidence_valid": False,
        "passed": False,
        "business_verdict": {"passed": False, "evaluated": False},
        "errors": errors,
    }
    for label, receipt in [(DEDUP, dedup_receipt), (FILTER, filter_receipt)]:
        try:
            steps.append(_receipt(receipt, label))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            errors.append(f"{label}: {exc}")
    files: dict[str, bytes] = {}
    for label, path in [("source", source), ("intermediate", intermediate), ("artifact", artifact)]:
        try:
            files[label] = _read_snapshot(Path(path), MAX_CSV_BYTES)
            hashes[label] = hashlib.sha256(files[label]).hexdigest()
        except (OSError, ValueError) as exc:
            errors.append(f"{label}: {exc}")
    if errors:
        return result
    for field in ("operation_id", "confirmation_id", "run_id"):
        if steps[0][field] == steps[1][field]:
            errors.append(f"two steps share one {field}")
            return result
    chains = [
        (first, second)
        for first, second in (steps, list(reversed(steps)))
        if first["output_path"] == second["input_path"]
    ]
    if len(chains) != 1:
        errors.append("receipts do not describe one unambiguous two-step chain")
        return result
    steps[:] = chains[0]
    for step, inp, out in zip(steps, ["source", "intermediate"], ["intermediate", "artifact"]):
        for field, filename in [("input_sha256", inp), ("output_sha256", out)]:
            if step[field] != hashes[filename]:
                errors.append(f"{step['capability']}: {filename} SHA-256 mismatch")
    if errors:
        return result
    result["content_chain_valid"] = True
    first, second = steps
    if "upstream_artifact" in second:
        expected_upstream = {
            "operation_id": first["operation_id"],
            "run_id": first["run_id"],
            "sha256": first["output_sha256"],
        }
        if (
            second["upstream_artifact"] != expected_upstream
            or not second["upstream_bound_to_proposal"]
        ):
            errors.append("declared upstream artifact does not bind the predecessor and proposal")
            return result
        result["verified_handoff"] = True
    result["evidence_valid"] = True
    try:
        verdict = _business(files["source"], files["artifact"], key, region_column, region, steps)
        result["business_verdict"] = verdict
        result["passed"] = verdict["passed"]
    except (UnicodeError, ValueError, csv.Error) as exc:
        errors.append(f"business verification: {exc}")
    return result

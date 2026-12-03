"""Describe observed two-session handoffs without imputing outcomes or model usage."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from graphlib import CycleError, TopologicalSorter
from typing import Any

from src.evidence.common import JsonObjectSource, load_json_object

STAGES = ("session-1", "session-2")
CONDITIONS = ("minimal", "full")
_FAILURES = {"rejected_draft", "draft_used_noncontract_options", "failed", "rejected"}


def _stage_usage(values: list[int | None]) -> dict[str, Any]:
    observed = [value for value in values if value is not None]
    return {
        "recorded_calls": len(values),
        "missing_usage_calls": len(values) - len(observed),
        "observed_input_tokens": sum(observed) if observed else None,
        "input_tokens": sum(observed) if values and len(observed) == len(values) else None,
    }


def _measurement(attempt: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    calls = attempt.get("calls")
    if not isinstance(calls, list):
        raise ValueError("calls must be a list of stage observations")
    readings: dict[str, list[int | None]] = defaultdict(list)
    for call in calls:
        if (
            not isinstance(call, dict)
            or not isinstance(call.get("stage"), str)
            or not call["stage"]
        ):
            raise ValueError("each call must identify its stage")
        usage = call.get("usage")
        if usage is not None and not isinstance(usage, dict):
            raise ValueError("usage must be an object or null")
        tokens = usage.get("input_tokens") if usage is not None else None
        if tokens is not None and (type(tokens) is not int or tokens < 0):
            raise ValueError("input_tokens must be a nonnegative integer or null")
        readings[call["stage"]].append(tokens)
    stages = {stage: _stage_usage(values) for stage, values in readings.items()}
    resume = attempt.get("resumes_cli_attempt")
    expected = ("session-2",) if resume else STAGES
    absent = [stage for stage in expected if stage not in stages]
    outcome = attempt.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        raise ValueError("outcome must identify the recorded result")
    verified = case.get("evidence_valid") is True and case.get("verified_handoff") is True
    if outcome == "accepted" and not absent and verified and type(case.get("passed")) is bool:
        status = "passed" if case["passed"] else "failed"
    elif outcome in _FAILURES:
        status = "failed"
    else:
        status = "inconclusive"
    return {
        "outcome": outcome,
        "status": status,
        "resumes_cli_attempt": resume,
        "retry_of": attempt.get("retry_of"),
        "absent_stages": absent,
        "stages": stages,
    }


def _counts(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    status = Counter(item["status"] for item in attempts)
    by_stage = {}
    for name in STAGES:
        measured = [item["stages"][name] for item in attempts if name in item["stages"]]
        observations = [
            stage["observed_input_tokens"]
            for stage in measured
            if stage["observed_input_tokens"] is not None
        ]
        absent = len(attempts) - len(measured)
        missing_usage = sum(stage["missing_usage_calls"] for stage in measured)
        by_stage[name] = {
            "attempts_with_stage": len(measured),
            "attempts_without_stage_record": absent,
            "missing_usage_calls": missing_usage,
            "additional_calls_in_same_stage": sum(
                stage["recorded_calls"] - 1 for stage in measured
            ),
            "observed_input_tokens": sum(observations) if observations else None,
            "input_tokens": sum(observations)
            if attempts and not (absent or missing_usage)
            else None,
        }
    return {
        "attempts": len(attempts),
        "passed": status["passed"],
        "failed": status["failed"],
        "inconclusive": status["inconclusive"],
        "timeouts": sum(item["outcome"] == "timeout" for item in attempts),
        "linked_restarts": sum(item["retry_of"] is not None for item in attempts),
        "stages": by_stage,
    }


def _matched_pairs(
    groups: dict[str, dict[str, list[str]]],
    attempts: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    matched = {}
    for pair, members in groups.items():
        if any(len(members.get(mode, [])) != 1 for mode in CONDITIONS):
            continue
        minimal_id, full_id = members["minimal"][0], members["full"][0]
        protocol = attempts[minimal_id]["protocol_id"]
        if (
            isinstance(protocol, str)
            and protocol.strip()
            and protocol == attempts[full_id]["protocol_id"]
        ):
            matched[pair] = {
                "minimal": minimal_id,
                "full": full_id,
                "protocol_id": protocol,
                "both_conclusive": all(
                    attempts[i]["status"] != "inconclusive" for i in (minimal_id, full_id)
                ),
            }
    return matched


def aggregate_handoffs(
    source: JsonObjectSource,
    *,
    minimal: Iterable[str] = (),
    full: Iterable[str] = (),
) -> dict[str, Any]:
    """Read observed attempts and optional predeclared pairing IDs; never invoke either host."""
    document = load_json_object(source)
    if "planner_attempts" in document and "codex_attempts" in document:
        raise ValueError("use only one of planner_attempts and codex_attempts per batch")
    legacy = "codex_attempts" in document
    records = document.get("codex_attempts" if legacy else "planner_attempts")
    cases = document.get("cases", {})
    if not isinstance(records, dict) or not records or not isinstance(cases, dict):
        raise ValueError(
            "expected a nonempty planner_attempts (or codex_attempts) and a cases object"
        )
    host = document.get("planner_host", "codex" if legacy else None)
    if not isinstance(host, str) or not host.strip():
        raise ValueError("planner_host must identify the planner for this batch")
    basis = document.get("input_token_basis")
    if basis is not None and (not isinstance(basis, str) or not basis.strip()):
        raise ValueError("input_token_basis must be a nonempty string or null")
    assignments = {}
    for condition, names in (("minimal", minimal), ("full", full)):
        for name in names:
            if name not in records or name in assignments:
                raise ValueError(f"unknown or multiply assigned attempt: {name}")
            assignments[name] = condition
    attempts: dict[str, Any] = {}
    # Keep experiments with a reused upstream out of the fresh two-session counts.
    continuations = []
    unassigned = []
    pairs: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    retries: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for name, record in records.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("attempt ID must be a nonempty string")
        if not isinstance(record, dict) or not isinstance(cases.get(name, {}), dict):
            raise ValueError(f"{name}: attempt and case must be objects")
        for field, declared in (("planner_host", host), ("input_token_basis", basis)):
            if field in record and record[field] != declared:
                raise ValueError(f"{name}: {field} conflicts with the batch declaration")
        mode = record.get("condition")
        if name in assignments and mode is not None and assignments[name] != mode:
            raise ValueError(f"{name}: condition conflicts with the supplied assignment")
        mode = assignments.get(name, mode)
        if mode is not None and mode not in CONDITIONS:
            raise ValueError(f"{name}: condition must be minimal or full")
        item = _measurement(record, cases.get(name, {}))
        item["condition"] = mode
        attempts[name] = item
        for link in ("resumes_cli_attempt", "retry_of"):
            parent = item[link]
            if parent is not None and (
                not isinstance(parent, str) or parent not in records or parent == name
            ):
                raise ValueError(f"{name}: {link} must identify another recorded attempt")
        if item["resumes_cli_attempt"] is not None and item["retry_of"] is not None:
            raise ValueError(f"{name}: distinguish a continuation from a restart")
        if item["resumes_cli_attempt"] is not None:
            continuations.append(name)
        elif mode is None:
            unassigned.append(name)
        pair = record.get("pair_id")
        item["pair_id"] = pair
        item["protocol_id"] = record.get("protocol_id")
        if pair is not None:
            if not isinstance(pair, str) or not pair.strip() or not mode:
                raise ValueError(f"{name}: a pair_id requires a nonempty ID and a condition")
            if item["resumes_cli_attempt"] is None:
                bucket = pairs if item["retry_of"] is None else retries
                bucket[pair][mode].append(name)
    lineage = {
        name: [parent for parent in (a["retry_of"], a["resumes_cli_attempt"]) if parent is not None]
        for name, a in attempts.items()
    }
    try:
        TopologicalSorter(lineage).prepare()
    except CycleError as exc:
        raise ValueError("retry and continuation links contain a cycle") from exc
    paired = _matched_pairs(pairs, attempts)
    originals = {(p["minimal"], p["full"]): pair for pair, p in paired.items()}
    paired_restarts = {}
    for pair, trial in _matched_pairs(retries, attempts).items():
        parents = (attempts[trial["minimal"]]["retry_of"], attempts[trial["full"]]["retry_of"])
        if parents in originals:
            paired_restarts[pair] = {**trial, "restarts_pair_id": originals[parents]}
    return {
        "schema": "uaek.handoff-measurements/v1",
        "planner_host": host,
        "input_token_basis": basis,
        "attempts": attempts,
        "conditions": {
            mode: _counts(
                [
                    a
                    for a in attempts.values()
                    if a["condition"] == mode and a["resumes_cli_attempt"] is None
                ]
            )
            for mode in CONDITIONS
        },
        "continuations": continuations,
        "unassigned_attempts": unassigned,
        "declared_pairs": paired,
        "unmatched_pair_ids": sorted(set(pairs) - set(paired)),
        "matched_pair_denominator": len(paired) if paired else None,
        "conclusive_pair_count": sum(p["both_conclusive"] for p in paired.values())
        if paired
        else None,
        "matched_restart_pairs": paired_restarts,
        "unmatched_restart_pair_ids": sorted(set(retries) - set(paired_restarts)),
    }

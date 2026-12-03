"""Account for measured, paired workflow costs separately from unknown lifetime costs."""

from __future__ import annotations

import re
from typing import Any

from src.evidence.common import JsonObjectSource, load_json_object

_ARMS = ("recipe", "ad_hoc")
_SETUP = {"exploration", "registration", "execution", "acceptance", "maintenance", "rollback"}
_REPEAT = {"planning", "execution", "acceptance", "maintenance", "rollback"}
_TOKENS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
)


def _digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _observed_cost(
    arm: dict[str, Any], phases: set[str], label: str, *, unused_setup: bool = False
) -> tuple[int, bool]:
    events = arm.get("stages")
    if not isinstance(events, dict) or set(events) != phases:
        raise ValueError(f"{label}: expected stages {sorted(phases)}")
    total = 0
    complete = True
    for phase, event in events.items():
        if not isinstance(event, dict):
            raise ValueError(f"{label}/{phase}: invalid event")
        status, duration = event.get("status"), event.get("elapsed_ns")
        if status == "measured" and type(duration) is int and duration >= 0:
            total += duration
        elif (
            status in ("not_triggered", "unknown")
            and duration is None
            and isinstance(event.get("reason"), str)
            and event["reason"].strip()
        ):
            if status == "unknown":
                complete = False
            if status == "not_triggered" and arm.get("outcome") == "accepted":
                if phase not in ("maintenance", "rollback"):
                    raise ValueError(f"{label}/{phase}: accepted work requires a cost observation")
        else:
            raise ValueError(f"{label}/{phase}: invalid status, elapsed_ns or reason")
    if unused_setup and any(event["status"] != "not_triggered" for event in events.values()):
        raise ValueError(f"{label}: not_applicable setup contains attempted work")
    return total, complete


def _account_usage(
    arm: dict[str, Any], totals: dict[str, dict[str, int]], label: str, *, unused_setup: bool
) -> bool:
    observation = arm.get("usage")
    if unused_setup:
        if observation is not None:
            raise ValueError(f"{label}: unused setup has a planner receipt")
        return False
    if isinstance(observation, dict) and observation.get("status") == "not_invoked":
        if (
            set(observation) != {"status", "model_call_count", "basis"}
            or type(observation["model_call_count"]) is not int
            or observation["model_call_count"] != 0
            or not isinstance(observation["basis"], str)
            or not observation["basis"].strip()
        ):
            raise ValueError(f"{label}: invalid not_invoked model observation")
        return True
    if observation is not None and not isinstance(observation, dict):
        raise ValueError(f"{label}: invalid planner receipt")
    counts = observation.get("usage") if observation is not None else None
    if counts is not None and not isinstance(counts, dict):
        raise ValueError(f"{label}: invalid usage counts")
    for metric in _TOKENS:
        value = counts.get(metric) if counts is not None else None
        if value is None:
            totals[metric]["unknown_observations"] += 1
        elif type(value) is int and value >= 0:
            totals[metric]["observed"] += value
        else:
            raise ValueError(f"{label}: invalid observed token count for {metric}")
    return False


def aggregate_recipe_payback(source: JsonObjectSource) -> dict[str, Any]:
    """Compare cumulative monotonic wall time for accepted pairs including reusable setup once."""
    ledger = load_json_object(source)
    if (
        ledger.get("schema") != "uaek.recipe-payback-ledger/v1"
        or ledger.get("unit") != "elapsed_ns"
    ):
        raise ValueError("expected uaek.recipe-payback-ledger/v1 with elapsed_ns")
    if not _digest(ledger.get("protocol_sha256")):
        raise ValueError("a sealed protocol digest is required")
    exclusions = ledger.get("unmeasured")
    if not isinstance(exclusions, list) or not all(
        isinstance(x, str) and x.strip() for x in exclusions
    ):
        raise ValueError("unmeasured must list the excluded costs")
    setup, pairs = ledger.get("setup"), ledger.get("pairs")
    if not isinstance(setup, dict) or set(setup) != set(_ARMS) or not isinstance(pairs, list):
        raise ValueError("expected both setup arms and an ordered list of task pairs")
    totals: dict[str, int] = {}
    usage = {arm: {k: {"observed": 0, "unknown_observations": 0} for k in _TOKENS} for arm in _ARMS}
    no_model_calls = {arm: 0 for arm in _ARMS}
    comparable = True
    for arm in _ARMS:
        row = setup[arm]
        if not isinstance(row, dict) or row.get("arm") != arm:
            raise ValueError(f"invalid {arm} setup")
        outcome = row.get("outcome")
        if outcome not in (
            ("accepted", "failed", "not_applicable") if arm == "ad_hoc" else ("accepted", "failed")
        ):
            raise ValueError(f"{arm}: invalid setup outcome")
        unused = outcome == "not_applicable"
        if outcome == "accepted" and (
            not _digest(row.get("reference_sha256"))
            or row.get("canonical_output_sha256") != row["reference_sha256"]
        ):
            raise ValueError(f"{arm}: accepted setup lacks a matching business reference")
        totals[arm], known = _observed_cost(row, _SETUP, f"setup/{arm}", unused_setup=unused)
        comparable = comparable and known and outcome != "failed"
        no_model_calls[arm] += _account_usage(row, usage[arm], arm, unused_setup=unused)
    initial = dict(totals)
    initial_delta = totals["recipe"] - totals["ad_hoc"]
    rows = []
    seen: set[str] = set()
    first_crossing = None
    for index, pair in enumerate(pairs, 1):
        if not isinstance(pair, dict):
            raise ValueError("each pair must be an object")
        task = pair.get("task_id")
        if not isinstance(task, str) or not task.strip() or task in seen:
            raise ValueError("expected unique nonempty task_id")
        seen.add(task)
        if pair.get("arm_order") not in (list(_ARMS), list(reversed(_ARMS))):
            raise ValueError(f"{task}: missing or invalid execution order")
        costs: dict[str, int] = {}
        fingerprints = []
        for arm in _ARMS:
            row = pair.get(arm)
            if not isinstance(row, dict) or row.get("arm") != arm:
                raise ValueError(f"{task}: invalid {arm} observation")
            ids = tuple(row.get(k) for k in ("input_sha256", "intent_sha256", "reference_sha256"))
            if not all(_digest(i) for i in ids):
                raise ValueError(f"{task}: missing input, intent or reference digest")
            fingerprints.append(ids)
            status = row.get("outcome")
            if status not in ("accepted", "failed"):
                raise ValueError(f"{task}: invalid outcome")
            if status == "accepted" and row.get("canonical_output_sha256") != ids[2]:
                raise ValueError(f"{task}: accepted output differs from its business reference")
            costs[arm], known = _observed_cost(row, _REPEAT, f"{task}/{arm}")
            totals[arm] += costs[arm]
            comparable = comparable and status == "accepted" and known
            no_model_calls[arm] += _account_usage(row, usage[arm], task, unused_setup=False)
        if fingerprints[0] != fingerprints[1]:
            raise ValueError(f"{task}: arms do not share input, intent and business reference")
        savings = totals["ad_hoc"] - totals["recipe"] if comparable else None
        if first_crossing is None and initial_delta > 0 and savings is not None and savings >= 0:
            first_crossing = index
        rows.append(
            {
                "task_id": task,
                "pair_number": index,
                "observed_ns": costs,
                "cumulative_observed_ns": dict(totals),
                "cumulative_savings_ns": savings,
            }
        )
    if not comparable or not pairs:
        status = "inconclusive"
    elif initial_delta <= 0:
        status = "no_incremental_setup_cost"
    elif first_crossing is None:
        status = "not_observed"
    else:
        status = "observed"
    result = {
        "schema": "uaek.recipe-payback-summary/v1",
        "unit": "elapsed_ns",
        "protocol_sha256": ledger["protocol_sha256"],
        "setup_observed_ns": initial,
        "pairs": rows,
        "total_observed_ns": totals,
        "running_delta_convention": "ad_hoc minus recipe (positive = less time for recipe)",
        "measured_batch_payback": status,
        "first_observed_crossing_pair": first_crossing,
        "terminal_savings_ns": rows[-1]["cumulative_savings_ns"] if rows else None,
        "cli_reported_token_counts": usage,
        "lifetime_or_monetary_payback": "unknown",
        "unmeasured": exclusions,
    }
    if any(no_model_calls.values()):
        result["no_model_call_observations"] = no_model_calls
    return result

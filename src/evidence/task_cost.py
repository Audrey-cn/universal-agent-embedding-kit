"""Join terminal task attempts without hiding failures or unknown lifetime costs."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from fractions import Fraction
from typing import Any, TypedDict, TypeGuard

from src.evidence.common import JsonObjectSource, contains_secret_material, load_json_object

TASK_COST_SCHEMA = "uaek.task-cost-ledger/v1"
_COHORTS = ("cold", "mixed", "warm")
_TASK_OUTCOMES = ("accepted", "failed", "refused", "timeout", "cancelled")
_ATTEMPT_STATUSES = ("completed", "failed", "refused", "timeout", "cancelled")
_TOKENS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
)
_COUNTS = (*_TOKENS, "model_calls", "elapsed_ns")
_METRICS = (*_COUNTS, "human_seconds", "measured_cost")
_MAX_OBSERVATION = 2**63 - 1


class _MetricSummary(TypedDict):
    observed: int | float
    total: int | float | None
    unknown_observations: int
    per_accepted_task: float | None


def _text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _identity(row: dict[str, Any]) -> tuple[str, str, str] | None:
    cohort, arm, task_id = row.get("cohort"), row.get("arm"), row.get("task_id")
    if _text(cohort) and _text(arm) and _text(task_id):
        return cohort, arm, task_id
    return None


def _number(value: Any, *, integer: bool) -> bool:
    if value is None:
        return True
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        return False
    return 0 <= value <= _MAX_OBSERVATION and (not isinstance(value, float) or math.isfinite(value))


def _value(row: dict[str, Any], metric: str) -> int | float | None:
    return (row.get("usage") or {}).get(metric) if metric in _TOKENS else row.get(metric)


def _validate_inclusive_bounds(
    rows: dict[str, dict[str, Any]], descendants: dict[str, set[str]], errors: list[str]
) -> None:
    children: dict[str, list[str]] = {key: [] for key in rows}
    for identifier, row in rows.items():
        if row.get("parent_attempt_id") is not None:
            children[row["parent_attempt_id"]].append(identifier)
    bounds: dict[str, dict[str, Fraction]] = {}
    # Children have fewer descendants than their ancestors; avoid recursion limits.
    for identifier in sorted(rows, key=lambda key: len(descendants[key])):
        row = rows[identifier]
        bounds[identifier] = {}
        for metric in _METRICS:
            child_values = [bounds[child][metric] for child in children[identifier]]
            # Wall windows may overlap. Additive resources must include all work.
            child_bound = (
                max(child_values, default=Fraction(0))
                if metric == "elapsed_ns"
                else sum(child_values, Fraction(0))
            )
            value = _value(row, metric)
            own = Fraction(str(value)) if value is not None else Fraction(0)
            if row["cost_scope"] == "inclusive":
                if value is not None and own < child_bound:
                    errors.append(f"{identifier}.{metric} is below covered descendant lower bound")
                bounds[identifier][metric] = max(own, child_bound)
            else:
                bounds[identifier][metric] = (
                    max(own, child_bound) if metric == "elapsed_ns" else own + child_bound
                )


def validate_task_cost_ledger(source: JsonObjectSource) -> dict[str, Any]:
    """Validate a declared task-cost ledger; do not certify its business artifacts.

    An accepted task is a caller's business-acceptance declaration. Completed model
    attempts do not imply accepted business delivery. Inclusive attempt costs must
    explicitly name their complete descendant set; ambiguous trees are rejected.
    """
    ledger = load_json_object(source)
    errors: list[str] = []
    if ledger.get("schema") != TASK_COST_SCHEMA:
        errors.append(f"schema must be {TASK_COST_SCHEMA}")
    if contains_secret_material(ledger):
        errors.append("task cost ledger contains secret material")
    tasks, attempts = ledger.get("tasks"), ledger.get("attempts")
    if not isinstance(tasks, list) or not tasks:
        errors.append("tasks must be a nonempty list")
        tasks = []
    if not isinstance(attempts, list) or not attempts:
        errors.append("attempts must be a nonempty list")
        attempts = []
    task_rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            errors.append(f"tasks[{index}] must be an object")
            continue
        identity = _identity(task)
        if identity is None:
            errors.append(f"tasks[{index}] requires cohort, arm and task_id strings")
        elif identity in task_rows:
            errors.append(f"duplicate task identity: {identity}")
        else:
            task_rows[identity] = task
        if task.get("cohort") not in _COHORTS:
            errors.append(f"tasks[{index}].cohort must be cold, mixed or warm")
        if task.get("outcome") not in _TASK_OUTCOMES:
            errors.append(f"tasks[{index}].outcome must be terminal")

    attempt_rows: dict[str, dict[str, Any]] = {}
    attempted_tasks: set[tuple[str, str, str]] = set()
    currencies: dict[tuple[str, str], set[str]] = defaultdict(set)
    for index, attempt in enumerate(attempts):
        label = f"attempts[{index}]"
        if not isinstance(attempt, dict):
            errors.append(f"{label} must be an object")
            continue
        identifier = attempt.get("attempt_id")
        if not _text(identifier):
            errors.append(f"{label}.attempt_id must be a nonempty string")
        elif identifier in attempt_rows:
            errors.append(f"duplicate attempt_id: {identifier}")
        else:
            attempt_rows[identifier] = attempt
        identity = _identity(attempt)
        if identity not in task_rows:
            errors.append(f"{label} must reference an existing task identity")
        elif identity is not None:
            attempted_tasks.add(identity)
        if attempt.get("status") not in _ATTEMPT_STATUSES:
            errors.append(f"{label}.status must be terminal")
        if not _text(attempt.get("phase")):
            errors.append(f"{label}.phase must describe the measured work")
        if attempt.get("cost_scope") not in ("exclusive", "inclusive"):
            errors.append(f"{label}.cost_scope must be exclusive or inclusive")
        usage = attempt.get("usage")
        if usage is not None and not isinstance(usage, dict):
            errors.append(f"{label}.usage must be an object or null")
            usage = None
        for metric in _METRICS:
            value = (
                usage.get(metric)
                if metric in _TOKENS and usage is not None
                else (None if metric in _TOKENS else attempt.get(metric))
            )
            if not _number(value, integer=metric in _COUNTS):
                errors.append(f"{label}.{metric} must be within 0..{_MAX_OBSERVATION} or null")
        currency = attempt.get("currency")
        if currency is not None and not _text(currency):
            errors.append(f"{label}.currency must be a nonempty string or null")
        if attempt.get("measured_cost") is not None and not _text(currency):
            errors.append(f"{label}.measured_cost requires an explicit currency")
        if identity is not None and _text(currency):
            currencies[identity[:2]].add(currency)
    for group, values in currencies.items():
        if len(values) > 1:
            errors.append(f"{group}: mixed currencies cannot be aggregated")
    for identity in task_rows.keys() - attempted_tasks:
        errors.append(f"{identity}: task has no terminal attempt")
    for identity, task in task_rows.items():
        if task.get("outcome") == "accepted" and not any(
            _identity(row) == identity and row.get("status") == "completed"
            for row in attempt_rows.values()
        ):
            errors.append(f"{identity}: accepted task has no completed delivery/recovery attempt")

    descendants: dict[str, set[str]] = {key: set() for key in attempt_rows}
    for identifier, attempt in attempt_rows.items():
        parent = attempt.get("parent_attempt_id")
        visited = {identifier}
        while parent is not None:
            if not _text(parent) or parent not in attempt_rows:
                errors.append(f"{identifier}: parent_attempt_id must reference an existing attempt")
                break
            if parent in visited:
                errors.append(f"{identifier}: parent_attempt_id cycle")
                break
            visited.add(parent)
            if _identity(attempt_rows[parent]) != _identity(attempt):
                errors.append(f"{identifier}: parent and child must share task, cohort and arm")
            descendants[parent].add(identifier)
            parent = attempt_rows[parent].get("parent_attempt_id")
    for identifier, attempt in attempt_rows.items():
        covers = attempt.get("covers_attempt_ids")
        if attempt.get("cost_scope") == "inclusive":
            if (
                not isinstance(covers, list)
                or not all(_text(v) for v in covers)
                or len(set(covers)) != len(covers)
                or set(covers) != descendants[identifier]
            ):
                errors.append(f"{identifier}: covers_attempt_ids must name every descendant once")
        elif covers not in (None, []):
            errors.append(f"{identifier}: exclusive cost cannot have covers_attempt_ids")
    if not errors:
        _validate_inclusive_bounds(attempt_rows, descendants, errors)
    return {
        "schema": "uaek.task-cost-validation/v1",
        "valid": not errors,
        "errors": errors,
        "tasks": tasks,
        "attempts": attempts,
    }


def aggregate_task_cost(source: JsonObjectSource) -> dict[str, Any]:
    """Charge failures and recovery once, preserving missing values and cohorts."""
    validation = validate_task_cost_ledger(source)
    if not validation["valid"]:
        raise ValueError("; ".join(validation["errors"]))
    rows = {row["attempt_id"]: row for row in validation["attempts"]}
    covered = set().union(
        *(
            set(row["covers_attempt_ids"])
            for row in rows.values()
            if row["cost_scope"] == "inclusive"
        )
    )
    groups = []
    keys = sorted({(task["cohort"], task["arm"]) for task in validation["tasks"]})
    for cohort, arm in keys:
        tasks = [t for t in validation["tasks"] if (t["cohort"], t["arm"]) == (cohort, arm)]
        attempts = [r for r in rows.values() if (r["cohort"], r["arm"]) == (cohort, arm)]
        charged = [r for r in attempts if r["attempt_id"] not in covered]
        accepted = sum(t["outcome"] == "accepted" for t in tasks)
        metrics: dict[str, _MetricSummary] = {}
        for field in _METRICS:
            values = [
                (r.get("usage") or {}).get(field) if field in _TOKENS else r.get(field)
                for r in charged
            ]
            observed = sum(v for v in values if v is not None)
            missing = sum(v is None for v in values)
            total = None if missing else observed
            metrics[field] = {
                "observed": observed,
                "total": total,
                "unknown_observations": missing,
                "per_accepted_task": total / accepted if total is not None and accepted else None,
            }
        usage_known = all(metrics[k]["total"] is not None for k in _TOKENS)
        observed_usage = sum(metrics[k]["observed"] for k in _TOKENS)
        currencies = {r["currency"] for r in charged if r.get("currency") is not None}
        groups.append(
            {
                "cohort": cohort,
                "arm": arm,
                "tasks": {"total": len(tasks), "business_accepted": accepted},
                "attempt_status_counts": dict(
                    sorted(Counter(r["status"] for r in attempts).items())
                ),
                "phase_counts": dict(sorted(Counter(r["phase"] for r in attempts).items())),
                "charged_attempt_ids": [r["attempt_id"] for r in charged],
                "included_in_parent_attempt_ids": [
                    r["attempt_id"] for r in attempts if r["attempt_id"] in covered
                ],
                "metrics": metrics,
                "observed_usage_total": observed_usage,
                "usage_total": observed_usage if usage_known else None,
                "usage_per_accepted_task": (
                    observed_usage / accepted if usage_known and accepted else None
                ),
                "currency": next(iter(currencies)) if currencies else None,
            }
        )
    return {
        "schema": "uaek.task-cost-summary/v1",
        "groups": groups,
        "basis": (
            "Declared observations; failures and recovery included; "
            "inclusive descendants charged once"
        ),
        "lifetime_or_monetary_payback": "not_established",
    }

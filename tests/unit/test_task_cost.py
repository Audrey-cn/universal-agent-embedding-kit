from __future__ import annotations

import copy

import pytest

from src.evidence.task_cost import aggregate_task_cost, validate_task_cost_ledger


def _attempt(identifier="one", **changes):
    row = {
        "attempt_id": identifier,
        "task_id": "invoice",
        "cohort": "cold",
        "arm": "recipe",
        "status": "completed",
        "phase": "execution",
        "parent_attempt_id": None,
        "cost_scope": "exclusive",
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 20,
            "cache_creation_input_tokens": 0,
            "output_tokens": 3,
        },
        "model_calls": 1,
        "elapsed_ns": 100,
        "human_seconds": None,
        "measured_cost": None,
        "currency": None,
    }
    row.update(changes)
    return row


def _ledger(*attempts, outcome="accepted"):
    return {
        "schema": "uaek.task-cost-ledger/v1",
        "tasks": [{"task_id": "invoice", "cohort": "cold", "arm": "recipe", "outcome": outcome}],
        "attempts": list(attempts or [_attempt()]),
    }


def test_failed_attempt_and_recovery_cost_are_both_charged_to_one_delivery():
    failed = _attempt("failed", status="failed", phase="planning")
    recovery = _attempt("recovery", phase="recovery")
    ledger = _ledger(failed, recovery)
    result = aggregate_task_cost(ledger)["groups"][0]

    assert result["tasks"] == {"total": 1, "business_accepted": 1}
    assert result["attempt_status_counts"] == {"completed": 1, "failed": 1}
    assert result["metrics"]["input_tokens"]["per_accepted_task"] == 20
    assert result["metrics"]["model_calls"]["total"] == 2
    assert result["metrics"]["elapsed_ns"]["total"] == 200
    assert result["usage_total"] == 66  # Cache counts appear exactly once.
    assert result["metrics"]["human_seconds"]["total"] is None
    assert result["metrics"]["measured_cost"]["total"] is None


@pytest.mark.parametrize(
    ("recovery_seconds", "observed", "total", "unknown_observations", "per_accepted_task"),
    [(None, 4, None, 1, None), (0, 4, 4, 0, 4), (3, 7, 7, 0, 7)],
)
def test_recovery_human_time_distinguishes_unknown_from_zero(
    recovery_seconds, observed, total, unknown_observations, per_accepted_task
):
    failed = _attempt("failed", status="failed", human_seconds=4)
    recovery = _attempt("recovery", phase="recovery", human_seconds=recovery_seconds)
    metrics = aggregate_task_cost(_ledger(failed, recovery))["groups"][0]["metrics"]

    assert metrics["human_seconds"] == {
        "observed": observed,
        "total": total,
        "unknown_observations": unknown_observations,
        "per_accepted_task": per_accepted_task,
    }
    assert metrics["model_calls"]["total"] == 2


def test_missing_usage_remains_unknown_and_does_not_get_a_zero_saving():
    ledger = _ledger(_attempt("initial", status="timeout", usage=None), _attempt("recovered"))
    result = aggregate_task_cost(ledger)["groups"][0]

    assert result["metrics"]["input_tokens"] == {
        "observed": 10,
        "total": None,
        "unknown_observations": 1,
        "per_accepted_task": None,
    }
    assert result["observed_usage_total"] == 33
    assert result["usage_total"] is None
    assert result["usage_per_accepted_task"] is None


def test_cohorts_arms_and_failed_tasks_keep_independent_denominators():
    ledger = _ledger()
    ledger["tasks"].extend(
        [
            {"task_id": "invoice", "cohort": "cold", "arm": "ad_hoc", "outcome": "failed"},
            {"task_id": "invoice", "cohort": "warm", "arm": "recipe", "outcome": "accepted"},
        ]
    )
    ledger["attempts"].extend(
        [
            _attempt("adhoc", arm="ad_hoc", status="failed"),
            _attempt("warm", cohort="warm"),
        ]
    )
    groups = aggregate_task_cost(ledger)["groups"]
    assert len(groups) == 3
    assert "overall_saving" not in aggregate_task_cost(ledger)
    failed = next(g for g in groups if g["arm"] == "ad_hoc")
    assert failed["tasks"]["business_accepted"] == 0
    assert failed["metrics"]["model_calls"]["total"] == 1
    assert failed["metrics"]["model_calls"]["per_accepted_task"] is None


def test_inclusive_parent_requires_complete_coverage_and_is_charged_once():
    parent = _attempt("parent", cost_scope="inclusive", covers_attempt_ids=["child", "leaf"])
    parent["usage"] = {key: value * 2 for key, value in parent["usage"].items()}
    parent["model_calls"] = 2
    child = _attempt("child", parent_attempt_id="parent")
    leaf = _attempt("leaf", parent_attempt_id="child")
    ledger = _ledger(parent, child, leaf)
    result = aggregate_task_cost(ledger)["groups"][0]
    assert result["metrics"]["model_calls"]["total"] == 2
    assert result["usage_total"] == 66
    assert result["charged_attempt_ids"] == ["parent"]
    assert result["included_in_parent_attempt_ids"] == ["child", "leaf"]
    assert result["attempt_status_counts"] == {"completed": 3}
    parent["covers_attempt_ids"] = ["child"]
    validation = validate_task_cost_ledger(ledger)
    assert not validation["valid"]
    assert any("covers_attempt_ids" in error for error in validation["errors"])


def test_exclusive_parent_adds_only_its_own_cost_and_keeps_child_cost():
    ledger = _ledger(_attempt("parent"), _attempt("child", parent_attempt_id="parent"))
    result = aggregate_task_cost(ledger)["groups"][0]
    assert result["metrics"]["model_calls"]["total"] == 2
    assert result["usage_total"] == 66


@pytest.mark.parametrize("defect", ["duplicate", "orphan", "cycle", "cross_arm", "uncovered"])
def test_invalid_identity_or_ambiguous_nested_cost_is_rejected(defect):
    ledger = _ledger(_attempt("parent"), _attempt("child", parent_attempt_id="parent"))
    if defect == "duplicate":
        ledger["attempts"][1]["attempt_id"] = "parent"
    elif defect == "orphan":
        ledger["attempts"][1]["parent_attempt_id"] = "missing"
    elif defect == "cycle":
        ledger["attempts"][0]["parent_attempt_id"] = "child"
    elif defect == "cross_arm":
        ledger["tasks"].append(
            {"task_id": "invoice", "cohort": "cold", "arm": "ad_hoc", "outcome": "accepted"}
        )
        ledger["attempts"][1]["arm"] = "ad_hoc"
    else:
        ledger["attempts"][0]["cost_scope"] = "inclusive"
    assert not validate_task_cost_ledger(ledger)["valid"]
    with pytest.raises(ValueError):
        aggregate_task_cost(ledger)


def test_money_is_aggregated_only_with_one_explicit_currency():
    ledger = _ledger(
        _attempt("first", measured_cost=0.2, currency="CNY"),
        _attempt("recovery", measured_cost=0.3, currency="CNY"),
    )
    group = aggregate_task_cost(ledger)["groups"][0]
    assert group["currency"] == "CNY"
    assert group["metrics"]["measured_cost"]["total"] == pytest.approx(0.5)
    ledger["attempts"][1]["currency"] = "USD"
    assert not validate_task_cost_ledger(ledger)["valid"]
    ledger["attempts"][1]["currency"] = None
    assert not validate_task_cost_ledger(ledger)["valid"]


@pytest.mark.parametrize("defect", ["no_attempt", "nonterminal", "bool_usage", "negative", "nan"])
def test_incomplete_or_invalid_observations_are_rejected(defect):
    ledger = _ledger()
    if defect == "no_attempt":
        ledger["attempts"] = []
    elif defect == "nonterminal":
        ledger["attempts"][0]["status"] = "running"
    elif defect == "bool_usage":
        ledger["attempts"][0]["usage"]["input_tokens"] = True
    elif defect == "negative":
        ledger["attempts"][0]["elapsed_ns"] = -1
    else:
        ledger["attempts"][0]["human_seconds"] = float("nan")
    assert not validate_task_cost_ledger(ledger)["valid"]


def test_validation_loads_json_path_and_does_not_mutate_source(tmp_path):
    import json

    ledger = _ledger()
    before = copy.deepcopy(ledger)
    path = tmp_path / "task-cost.json"
    path.write_text(json.dumps(ledger))
    assert validate_task_cost_ledger(path)["valid"]
    assert aggregate_task_cost(path) == aggregate_task_cost(ledger)
    assert ledger == before


@pytest.mark.parametrize(
    "section,field", [("tasks", "cohort"), ("tasks", "outcome"), ("attempts", "status")]
)
def test_malformed_json_enum_types_are_validation_errors(section, field):
    ledger = _ledger()
    ledger[section][0][field] = []
    assert not validate_task_cost_ledger(ledger)["valid"]


def test_business_acceptance_cannot_hide_a_missing_completed_recovery():
    ledger = _ledger(_attempt("failed", status="failed"))
    validation = validate_task_cost_ledger(ledger)
    assert not validation["valid"]
    assert any("accepted task" in error for error in validation["errors"])


@pytest.mark.parametrize(
    "metric",
    [
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "output_tokens",
        "model_calls",
        "elapsed_ns",
        "human_seconds",
        "measured_cost",
    ],
)
def test_inclusive_parent_rejects_known_cost_below_covered_child(metric):
    parent = _attempt("parent", cost_scope="inclusive", covers_attempt_ids=["child"])
    child = _attempt("child", parent_attempt_id="parent")
    if metric.endswith("tokens"):
        parent["usage"][metric], child["usage"][metric] = 1, 100
    else:
        parent[metric], child[metric] = 1, 100
    if metric == "measured_cost":
        parent["currency"] = child["currency"] = "CNY"
    ledger = _ledger(parent, child)
    assert not validate_task_cost_ledger(ledger)["valid"]
    with pytest.raises(ValueError, match=metric):
        aggregate_task_cost(ledger)


@pytest.mark.parametrize("metric", ["input_tokens", "model_calls", "elapsed_ns", "human_seconds"])
def test_values_outside_supported_numeric_range_are_rejected(metric):
    row = _attempt()
    if metric.endswith("tokens"):
        row["usage"][metric] = 10**400
    else:
        row[metric] = 10**400
    ledger = _ledger(row)
    assert not validate_task_cost_ledger(ledger)["valid"]
    with pytest.raises(ValueError):
        aggregate_task_cost(ledger)


def test_nested_inclusive_subtree_is_not_added_twice_and_wall_windows_can_overlap():
    parent = _attempt(
        "parent",
        usage=None,
        model_calls=2,
        elapsed_ns=100,
        cost_scope="inclusive",
        covers_attempt_ids=["child", "leaf", "sibling"],
    )
    child = _attempt(
        "child",
        parent_attempt_id="parent",
        usage=None,
        cost_scope="inclusive",
        covers_attempt_ids=["leaf"],
    )
    leaf = _attempt("leaf", parent_attempt_id="child", usage=None)
    sibling = _attempt("sibling", parent_attempt_id="parent", usage=None)
    result = aggregate_task_cost(_ledger(parent, child, leaf, sibling))["groups"][0]
    assert result["metrics"]["model_calls"]["total"] == 2
    assert result["metrics"]["elapsed_ns"]["total"] == 100
    assert result["usage_total"] is None
    parent["model_calls"] = 1
    assert not validate_task_cost_ledger(_ledger(parent, child, leaf, sibling))["valid"]


def test_known_parent_still_checks_lower_bound_under_an_unknown_child():
    parent = _attempt("parent", cost_scope="inclusive", covers_attempt_ids=["child", "leaf"])
    child = _attempt("child", parent_attempt_id="parent", usage=None, model_calls=None)
    leaf = _attempt("leaf", parent_attempt_id="child", model_calls=3)
    assert not validate_task_cost_ledger(_ledger(parent, child, leaf))["valid"]
    parent["usage"] = None
    parent["model_calls"] = None
    result = aggregate_task_cost(_ledger(parent, child, leaf))["groups"][0]
    assert result["usage_total"] is None
    assert result["metrics"]["model_calls"]["total"] is None


def test_monetary_lower_bound_uses_declared_decimals_without_float_sum_noise():
    parent = _attempt(
        "parent",
        usage=None,
        model_calls=None,
        cost_scope="inclusive",
        covers_attempt_ids=["child", "sibling"],
        measured_cost=0.3,
        currency="CNY",
    )
    child = _attempt(
        "child",
        usage=None,
        model_calls=None,
        parent_attempt_id="parent",
        measured_cost=0.1,
        currency="CNY",
    )
    sibling = _attempt(
        "sibling",
        usage=None,
        model_calls=None,
        parent_attempt_id="parent",
        measured_cost=0.2,
        currency="CNY",
    )
    assert validate_task_cost_ledger(_ledger(parent, child, sibling))["valid"]
    parent["measured_cost"] = 0.1
    sibling["measured_cost"] = 1e-50
    assert not validate_task_cost_ledger(_ledger(parent, child, sibling))["valid"]


def test_supported_integer_limit_aggregates_to_finite_json():
    import json

    row = _attempt()
    row["usage"]["input_tokens"] = 2**63 - 1
    result = aggregate_task_cost(_ledger(row))
    assert json.loads(json.dumps(result, allow_nan=False))["groups"][0]["usage_total"] > 0

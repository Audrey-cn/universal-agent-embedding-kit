from copy import deepcopy

import pytest

from src.evidence.recipe_cost import aggregate_recipe_payback


def _stage(ns):
    return {"status": "measured", "elapsed_ns": ns}


def _unused():
    return {
        "status": "not_triggered",
        "elapsed_ns": None,
        "reason": "fixture did not run this stage",
    }


def _arm(name, cost, *, setup=False):
    stage = "exploration" if setup else "planning"
    phases = [stage, "execution", "acceptance", "maintenance", "rollback"]
    if setup:
        phases.append("registration")
    evidence = {
        "arm": name,
        "outcome": "accepted",
        "input_sha256": "d" * 64,
        "intent_sha256": "e" * 64,
        "reference_sha256": "c" * 64,
        "canonical_output_sha256": "c" * 64,
        "stages": {p: _stage(cost if p == stage else 0) for p in phases},
        "usage": {"usage": {"input_tokens": 3, "output_tokens": 1}},
    }
    if setup and name == "ad_hoc":
        evidence.update(outcome="not_applicable", stages={p: _unused() for p in phases}, usage=None)
    return evidence


def _ledger():
    pair = {
        "task_id": "one",
        "arm_order": ["ad_hoc", "recipe"],
        "recipe": _arm("recipe", 1),
        "ad_hoc": _arm("ad_hoc", 5),
    }
    second = deepcopy(pair)
    second["task_id"] = "two"
    second["arm_order"].reverse()
    return {
        "schema": "uaek.recipe-payback-ledger/v1",
        "unit": "elapsed_ns",
        "protocol_sha256": "a" * 64,
        "unmeasured": ["authoring and labor"],
        "setup": {n: _arm(n, 7, setup=True) for n in ("recipe", "ad_hoc")},
        "pairs": [pair, second],
    }


def test_crossing_includes_setup_and_maintenance_once():
    ledger = _ledger()
    output = aggregate_recipe_payback(ledger)
    assert [p["cumulative_savings_ns"] for p in output["pairs"]] == [-3, 1]
    assert output["first_observed_crossing_pair"] == 2
    assert output["measured_batch_payback"] == "observed"
    assert output["cli_reported_token_counts"]["ad_hoc"]["cache_read_input_tokens"] == {
        "observed": 0,
        "unknown_observations": 2,
    }
    ledger["pairs"][1]["recipe"]["stages"]["maintenance"] = _stage(2)
    output = aggregate_recipe_payback(ledger)
    assert output["first_observed_crossing_pair"] is None
    assert output["measured_batch_payback"] == "not_observed"


@pytest.mark.parametrize("condition", ["unknown_stage", "failed_attempt"])
def test_partial_observation_preserves_elapsed_without_claiming_break_even(condition):
    ledger = _ledger()
    recipe = ledger["pairs"][0]["recipe"]
    if condition == "unknown_stage":
        recipe["stages"]["rollback"] = {
            "status": "unknown",
            "elapsed_ns": None,
            "reason": "timer lost",
        }
    else:
        recipe["outcome"] = "failed"
        recipe["canonical_output_sha256"] = None
    result = aggregate_recipe_payback(ledger)
    assert result["terminal_savings_ns"] is None
    assert result["measured_batch_payback"] == "inconclusive"
    assert result["total_observed_ns"]["recipe"] == 9
    assert result["lifetime_or_monetary_payback"] == "unknown"


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("input_sha256", "b" * 64),
        ("intent_sha256", "b" * 64),
        ("canonical_output_sha256", None),
        ("reference_sha256", "bad"),
    ],
)
def test_invalid_business_reference_or_unpaired_conditions_fail(field, invalid):
    ledger = _ledger()
    ledger["pairs"][1]["recipe"][field] = invalid
    with pytest.raises(ValueError):
        aggregate_recipe_payback(ledger)


def test_does_not_treat_missing_mandatory_stage_or_boolean_time_as_free():
    ledger = _ledger()
    del ledger["pairs"][0]["recipe"]["stages"]["acceptance"]
    with pytest.raises(ValueError):
        aggregate_recipe_payback(ledger)
    ledger = _ledger()
    ledger["pairs"][0]["recipe"]["stages"]["execution"] = _stage(False)
    with pytest.raises(ValueError):
        aggregate_recipe_payback(ledger)


def test_recovery_cost_can_reverse_an_earlier_crossing():
    ledger = _ledger()
    third = deepcopy(ledger["pairs"][-1])
    third["task_id"] = "third"
    third["recipe"]["stages"]["rollback"] = _stage(14)
    ledger["pairs"].append(third)
    result = aggregate_recipe_payback(ledger)
    assert result["first_observed_crossing_pair"] == 2
    assert result["terminal_savings_ns"] == -9


@pytest.mark.parametrize("invalid", [[], {}])
def test_structured_setup_outcome_is_a_validation_error(invalid):
    ledger = _ledger()
    ledger["setup"]["recipe"]["outcome"] = invalid
    with pytest.raises(ValueError, match="invalid setup outcome"):
        aggregate_recipe_payback(ledger)


def test_explicit_no_model_observations_do_not_create_token_counts_or_unknowns():
    ledger = _ledger()
    for pair in ledger["pairs"]:
        pair["recipe"]["usage"] = {
            "status": "not_invoked",
            "model_call_count": 0,
            "basis": "local deterministic template binding",
        }
    output = aggregate_recipe_payback(ledger)
    assert output["no_model_call_observations"] == {"recipe": 2, "ad_hoc": 0}
    assert output["cli_reported_token_counts"]["recipe"]["input_tokens"] == {
        "observed": 3,
        "unknown_observations": 0,
    }
    assert output["cli_reported_token_counts"]["recipe"]["cache_read_input_tokens"] == {
        "observed": 0,
        "unknown_observations": 1,
    }
    assert "no_model_call_observations" not in aggregate_recipe_payback(_ledger())


@pytest.mark.parametrize(
    "mutation", ["bool_count", "positive_count", "tokens", "session", "model", "empty_basis"]
)
def test_no_model_observation_cannot_hide_a_real_call_or_missing_usage(mutation):
    ledger = _ledger()
    observation = {"status": "not_invoked", "model_call_count": 0, "basis": "local binding"}
    if mutation == "bool_count":
        observation["model_call_count"] = False
    elif mutation == "positive_count":
        observation["model_call_count"] = 1
    elif mutation == "tokens":
        observation["usage"] = {"input_tokens": 7}
    elif mutation == "session":
        observation["session_id"] = "actual-call"
    elif mutation == "model":
        observation["model"] = "requested-model"
    else:
        observation["basis"] = " "
    ledger["pairs"][0]["recipe"]["usage"] = observation
    with pytest.raises(ValueError, match="not_invoked"):
        aggregate_recipe_payback(ledger)

import json

import pytest
from click.testing import CliRunner

from src.evidence.cli import evidence
from src.evidence.handoff import aggregate_handoffs


def stage(name, tokens):
    return {
        "stage": name,
        "usage": None
        if tokens is None
        else {
            "input_tokens": tokens,
            "cached_input_tokens": tokens,
        },
    }


def attempt(outcome="accepted", *, tokens=(11, 13), **metadata):
    return {
        "outcome": outcome,
        "calls": [stage(f"session-{i}", t) for i, t in enumerate(tokens, 1)],
        **metadata,
    }


def artifact(**records):
    return {
        "codex_attempts": records,
        "cases": {
            name: {"passed": True, "verified_handoff": True, "evidence_valid": True}
            for name, trial in records.items()
            if trial["outcome"] == "accepted"
        },
    }


def test_acceptance_and_stage_observations_are_separate():
    data = artifact(
        good=attempt(tokens=(11, 13)),
        late=attempt("timeout", tokens=(11, None)),
        early=attempt("timeout", tokens=(None,)),
        bad=attempt("rejected_draft", tokens=(11, 0)),
        probe={"outcome": "draft_used_noncontract_options", "calls": [stage("a", 17)]},
        resumed={
            "outcome": "accepted",
            "resumes_cli_attempt": "late",
            "calls": [stage("session-2", None)],
        },
    )
    result = aggregate_handoffs(data, minimal=("good", "late", "bad"), full=("early",))
    minimal, full = result["conditions"]["minimal"], result["conditions"]["full"]
    assert (minimal["attempts"], minimal["passed"], minimal["failed"], minimal["inconclusive"]) == (
        3,
        1,
        1,
        1,
    )
    assert minimal["stages"]["session-2"] == {
        "attempts_with_stage": 3,
        "attempts_without_stage_record": 0,
        "missing_usage_calls": 1,
        "additional_calls_in_same_stage": 0,
        "observed_input_tokens": 13,
        "input_tokens": None,
    }
    assert minimal["stages"]["session-1"]["input_tokens"] == 33
    assert full["stages"]["session-1"]["observed_input_tokens"] is None
    assert full["stages"]["session-2"]["attempts_without_stage_record"] == 1
    assert result["attempts"]["bad"]["stages"]["session-2"]["input_tokens"] == 0
    assert result["continuations"] == ["resumed"]
    assert result["attempts"]["resumed"]["status"] == "passed"
    assert result["unassigned_attempts"] == ["probe"]
    assert result["matched_pair_denominator"] is None
    assert result["planner_host"] == "codex" and result["input_token_basis"] is None


def test_cli_summarizes_one_declared_planner_batch(tmp_path):
    data = artifact(
        a=attempt(condition="minimal", pair_id="replicate", protocol_id="P"),
        b=attempt(condition="full", pair_id="replicate", protocol_id="P"),
    )
    data["planner_attempts"] = data.pop("codex_attempts")
    data["planner_host"] = "claude-code"
    data["input_token_basis"] = (
        "Claude Code usage.input_tokens; cache read and creation reported separately"
    )
    call = data["planner_attempts"]["a"]["calls"][1]
    call["usage"] = {
        "input_tokens": 13,
        "cache_read_input_tokens": 70,
        "cache_creation_input_tokens": 5,
    }
    source = tmp_path / "measurement.json"
    source.write_text(json.dumps(data))
    result = CliRunner().invoke(evidence, ["handoff", str(source)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["planner_host"] == data["planner_host"]
    assert report["input_token_basis"] == data["input_token_basis"]
    assert report["matched_pair_denominator"] == report["conclusive_pair_count"] == 1
    assert report["conditions"]["minimal"]["stages"]["session-2"]["input_tokens"] == 13


def test_planner_batch_requires_one_attempt_table_and_a_single_host_and_basis():
    data = {"planner_attempts": {"a": attempt()}, "codex_attempts": None}
    with pytest.raises(ValueError, match="only one"):
        aggregate_handoffs(data)
    del data["codex_attempts"]
    with pytest.raises(ValueError, match="planner_host"):
        aggregate_handoffs(data)
    data["planner_host"] = "claude-code"
    assert aggregate_handoffs(data)["input_token_basis"] is None
    data["input_token_basis"] = []
    with pytest.raises(ValueError, match="input_token_basis"):
        aggregate_handoffs(data)
    data["input_token_basis"] = "usage.input_tokens"
    for field in ("planner_host", "input_token_basis"):
        data["planner_attempts"]["a"][field] = "different"
        with pytest.raises(ValueError, match=field):
            aggregate_handoffs(data)
        del data["planner_attempts"]["a"][field]


def test_aggregate_does_not_infer_mode_or_pair_from_names():
    result = aggregate_handoffs(artifact(minimal=attempt(), full=attempt()))
    assert result["conditions"]["minimal"]["attempts"] == 0
    assert result["unassigned_attempts"] == ["minimal", "full"]
    assert result["matched_pair_denominator"] is None


def test_require_verdict_and_both_stage_records_for_a_new_success():
    data = artifact(missing=attempt(), negative=attempt(), partial=attempt(tokens=(11,)))
    del data["cases"]["missing"]
    data["cases"]["negative"]["passed"] = False
    summary = aggregate_handoffs(data, full=tuple(data["codex_attempts"]))
    assert summary["conditions"]["full"]["passed"] == 0
    assert summary["attempts"]["negative"]["status"] == "failed"
    assert summary["attempts"]["partial"]["absent_stages"] == ["session-2"]
    assert summary["conditions"]["full"]["inconclusive"] == 2


def test_count_repeated_calls_and_restarts_without_changing_paired_denominator():
    data = artifact(
        a=attempt(condition="minimal", pair_id="p1", protocol_id="frozen-A"),
        b=attempt(condition="full", pair_id="p1", protocol_id="frozen-A"),
        c=attempt(condition="minimal", pair_id="p1", protocol_id="frozen-A", retry_of="a"),
        d=attempt(condition="full", pair_id="p2"),
        e=attempt(condition="minimal", pair_id="p2", protocol_id="frozen-B"),
    )
    data["codex_attempts"]["c"]["calls"].append(stage("session-2", 19))
    summary = aggregate_handoffs(data)
    assert summary["matched_pair_denominator"] == 1
    assert summary["declared_pairs"] == {
        "p1": {"minimal": "a", "full": "b", "protocol_id": "frozen-A", "both_conclusive": True}
    }
    assert summary["unmatched_pair_ids"] == ["p2"]
    minimal = summary["conditions"]["minimal"]
    assert minimal["linked_restarts"] == 1
    assert minimal["stages"]["session-2"]["additional_calls_in_same_stage"] == 1
    assert minimal["stages"]["session-2"]["input_tokens"] == 3 * 13 + 19


@pytest.mark.parametrize("value", [True, -1, 1.5, "1"])
def test_reject_invalid_usage(value):
    with pytest.raises(ValueError, match="input_tokens"):
        aggregate_handoffs(artifact(a=attempt(tokens=(value,))))


def test_validate_attempt_assignment_and_parent_links():
    with pytest.raises(ValueError, match="another recorded"):
        aggregate_handoffs(artifact(a=attempt(retry_of="missing")))
    with pytest.raises(ValueError, match="cycle"):
        aggregate_handoffs(artifact(a=attempt(retry_of="b"), b=attempt(resumes_cli_attempt="a")))
    with pytest.raises(ValueError, match="multiply assigned"):
        aggregate_handoffs(artifact(a=attempt()), minimal=("a",), full=("a",))
    with pytest.raises(ValueError, match="conflicts"):
        aggregate_handoffs(artifact(a=attempt(condition="full")), minimal=("a",))


def test_cli_reports_observed_zero_and_rejects_unknown_assignment(tmp_path):
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(artifact(a=attempt(tokens=(0, 0)))))
    runner = CliRunner()
    result = runner.invoke(evidence, ["handoff", str(path), "--minimal", "a"])
    assert result.exit_code == 0
    report = json.loads(result.output)
    assert report["conditions"]["minimal"]["stages"]["session-2"]["observed_input_tokens"] == 0
    assert runner.invoke(evidence, ["handoff", str(path), "--minimal", "absent"]).exit_code == 1


def test_separate_preassigned_setup_errors_from_two_fresh_restarts():
    data = artifact(
        left=attempt(
            "setup_error", tokens=(9,), condition="minimal", pair_id="original", protocol_id="P"
        ),
        right=attempt(
            "setup_error", tokens=(10,), condition="full", pair_id="original", protocol_id="P"
        ),
        new_left=attempt(condition="minimal", pair_id="repeat", protocol_id="Q", retry_of="left"),
        new_right=attempt(condition="full", pair_id="repeat", protocol_id="Q", retry_of="right"),
    )
    s = aggregate_handoffs(data)
    assert s["matched_pair_denominator"] == 1 and s["conclusive_pair_count"] == 0
    assert s["matched_restart_pairs"]["repeat"]["restarts_pair_id"] == "original"
    assert s["matched_restart_pairs"]["repeat"]["both_conclusive"]
    assert s["conditions"]["minimal"]["attempts"] == s["conditions"]["full"]["attempts"] == 2
    assert s["conditions"]["full"]["stages"]["session-1"]["observed_input_tokens"] == 21

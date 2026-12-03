"""A caller's explicit next-step contract gates the actual model response."""

import json
import os
from copy import deepcopy

import pytest


def packet(remaining=""):
    return {
        "schema": "uaek.rpe-handoff/v1",
        "upstream_operation_id": "op-previous",
        "verified_step": {
            "capability": "tabular.deduplicate",
            "run_id": "run-previous",
            "output_sha256": "a" * 64,
        },
        "remaining": "Select APAC rows",
        "constraints": ["Keep identifiers as text"],
        "planning_contract": {
            "remaining_after_next": remaining,
            "terminal_after_next": remaining == "",
        },
    }


def step():
    return {
        "capability": "tabular.filter",
        "options": {"column": "region", "operator": "equals", "value": "APAC"},
    }


@pytest.mark.parametrize("remaining", ["", "Normalize the approved result"])
def test_matching_actual_response_is_returned_without_execution_or_authorization(remaining):
    from src.workflow.planner_response import validate_planner_response

    original_packet, expected = packet(remaining), step()
    response = {**step(), "remaining": remaining}
    before = deepcopy((original_packet, response, expected))
    result = validate_planner_response(original_packet, response, expected_step=expected)
    assert result == response
    assert (original_packet, response, expected) == before
    assert set(result) == {"capability", "options", "remaining"}


@pytest.mark.parametrize(
    "change",
    [
        "nonterminal",
        "terminal",
        "different_remaining",
        "remaining_whitespace",
        "remaining_bool",
        "extra",
        "terminal_flag",
        "capability",
        "options",
        "nested_path",
        "unsupported",
        "legacy",
        "contract_conflict",
        "contract_bool",
        "contract_extra",
        "contract_blank",
        "packet_schema",
        "packet_extra",
        "expected_extra",
        "bad_expected",
        "options_type",
    ],
)
def test_rejects_actual_response_or_caller_contract_disagreement(change):
    from src.workflow.planner_response import validate_planner_response

    handoff, expected, response = packet(), step(), {**step(), "remaining": ""}
    if change == "nonterminal":
        response["remaining"] = "already completed"
    elif change == "terminal":
        handoff = packet("Review export")
    elif change == "different_remaining":
        handoff = packet("Review export")
        response["remaining"] = "Send export"
    elif change == "remaining_whitespace":
        response["remaining"] = " \n"
    elif change == "remaining_bool":
        response["remaining"] = False
    elif change == "extra":
        response["approval"] = True
    elif change == "terminal_flag":
        response["terminal_after_next"] = True
    elif change == "capability":
        response["capability"] = "json.normalize"
    elif change == "options":
        response["options"]["value"] = "EMEA"
    elif change == "nested_path":
        response["options"]["output_path"] = "published.csv"
    elif change == "unsupported":
        expected = {"capability": "shell.run", "options": {}}
        response = {**expected, "remaining": ""}
    elif change == "legacy":
        del handoff["planning_contract"]
    elif change == "contract_conflict":
        handoff["planning_contract"]["terminal_after_next"] = False
    elif change == "contract_bool":
        handoff["planning_contract"]["terminal_after_next"] = 1
    elif change == "contract_extra":
        handoff["planning_contract"]["execute"] = True
    elif change == "contract_blank":
        handoff["planning_contract"]["remaining_after_next"] = " "
    elif change == "packet_schema":
        handoff["schema"] = "unsupported"
    elif change == "packet_extra":
        handoff["allow_execution"] = True
    elif change == "expected_extra":
        expected["remaining"] = ""
    elif change == "bad_expected":
        expected["options"]["column"] = " "
    elif change == "options_type":
        expected["options"]["value"] = 7
    with pytest.raises(ValueError):
        validate_planner_response(handoff, response, expected_step=expected)


@pytest.mark.parametrize(
    "expected",
    [
        {"capability": "tabular.deduplicate", "options": {"key_columns": ["id"], "keep": "first"}},
        {"capability": "json.normalize", "options": {"style": "pretty"}},
        {"capability": "json.normalize", "options": {"style": "minify"}},
    ],
)
def test_existing_bounded_public_plans_are_accepted(expected):
    from src.workflow.planner_response import validate_planner_response

    response = {**expected, "remaining": ""}
    assert validate_planner_response(packet(), response, expected_step=expected) == response


def test_loads_json_paths_but_rejects_duplicate_keys_and_oversize(tmp_path):
    from src.workflow.planner_response import validate_planner_response

    handoff, expected, response = (
        tmp_path / "packet.json",
        tmp_path / "step.json",
        tmp_path / "reply.json",
    )
    handoff.write_text(json.dumps(packet()))
    expected.write_text(json.dumps(step()))
    response.write_text(json.dumps({**step(), "remaining": ""}))
    assert validate_planner_response(handoff, response, expected_step=expected)["remaining"] == ""
    response.write_text('{"remaining":"wrong",' + json.dumps({**step(), "remaining": ""})[1:])
    with pytest.raises(ValueError, match="duplicate"):
        validate_planner_response(handoff, response, expected_step=expected)
    response.write_text(" " * 65537)
    with pytest.raises(ValueError, match="65536"):
        validate_planner_response(handoff, response, expected_step=expected)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX named pipe control")
def test_metadata_reader_rejects_a_named_pipe_without_waiting_for_a_writer(tmp_path):
    from src.workflow.planner_response import validate_planner_response

    pipe = tmp_path / "planner.json"
    os.mkfifo(pipe)
    with pytest.raises(ValueError, match="regular file"):
        validate_planner_response(packet(), pipe, expected_step=step())

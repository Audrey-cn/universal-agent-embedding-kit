from __future__ import annotations

import json

from click.testing import CliRunner

from src.cli import main


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False))
    return str(path)


def request(tmp_path):
    columns = write(tmp_path / "columns.json", ["id", "region", "note"])
    result = CliRunner().invoke(
        main,
        [
            "workflow-csv-intent-request",
            "--goal",
            "First filter region equal to the empty string, then keep the first row per id.",
            "--columns",
            columns,
            "--profile",
            "full",
        ],
    )
    assert result.exit_code == 0, result.output
    return write(tmp_path / "request.json", json.loads(result.output)), columns


def test_public_csv_intent_cli_builds_request_and_binds_an_empty_literal(tmp_path):
    original, columns = request(tmp_path)
    response = write(
        tmp_path / "response.json",
        {
            "key": "id",
            "region_column": "region",
            "region": "",
            "order": "filter_first",
        },
    )
    result = CliRunner().invoke(
        main,
        [
            "workflow-bind-csv-intent",
            "--request",
            original,
            "--response",
            response,
            "--columns",
            columns,
        ],
    )
    assert result.exit_code == 0, result.output
    bound = json.loads(result.output)
    assert bound["request_bound"] and bound["status"] == "ready"
    assert bound["parameters"] == {
        "key": "id",
        "region_column": "region",
        "region": "",
        "order": "filter_first",
    }
    assert [step["capability"] for step in bound["plan"]] == [
        "tabular.filter",
        "tabular.deduplicate",
    ]
    assert set(bound).isdisjoint({"confirmation_id", "run_id"})


def test_public_csv_intent_cli_refuses_column_reordering_before_binding(tmp_path):
    original, columns = request(tmp_path)
    response = write(
        tmp_path / "response.json",
        {
            "key": "id",
            "region_column": "region",
            "region": "",
            "order": "filter_first",
        },
    )
    write(tmp_path / "columns.json", ["region", "id", "note"])
    result = CliRunner().invoke(
        main,
        [
            "workflow-bind-csv-intent",
            "--request",
            original,
            "--response",
            response,
            "--columns",
            columns,
        ],
    )
    assert result.exit_code == 1
    assert "columns" in result.output


def test_public_csv_intent_cli_null_is_a_bound_refusal_with_no_plan(tmp_path):
    original, columns = request(tmp_path)
    response = write(tmp_path / "response.json", None)
    result = CliRunner().invoke(
        main,
        [
            "workflow-bind-csv-intent",
            "--request",
            original,
            "--response",
            response,
            "--columns",
            columns,
        ],
    )
    assert result.exit_code == 0, result.output
    bound = json.loads(result.output)
    assert bound["status"] == "unsupported_or_ambiguous"
    assert bound["request_bound"]
    assert bound["parameters"] is bound["plan"] is None


def test_public_csv_intent_cli_rejects_duplicate_request_fields(tmp_path):
    original, columns = request(tmp_path)
    data = json.loads((tmp_path / "request.json").read_text())
    with (tmp_path / "request.json").open("w") as stream:
        stream.write('{"profile":"full",' + json.dumps(data)[1:])
    response = write(
        tmp_path / "response.json",
        {
            "key": "id",
            "region_column": "region",
            "region": "",
            "order": "filter_first",
        },
    )
    result = CliRunner().invoke(
        main,
        [
            "workflow-bind-csv-intent",
            "--request",
            original,
            "--response",
            response,
            "--columns",
            columns,
        ],
    )
    assert result.exit_code == 1
    assert "duplicate" in result.output

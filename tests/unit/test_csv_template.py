import json
from copy import deepcopy

import pytest
from click.testing import CliRunner

from src.cli import main
from src.workflow import render_csv_template


@pytest.fixture
def template():
    dedup = {
        "capability": "tabular.deduplicate",
        "options": {"key_columns": ["$key"], "keep": "first"},
    }
    select = {
        "capability": "tabular.filter",
        "options": {"column": "$region_column", "operator": "equals", "value": "$region"},
    }
    return {"dedup_first": [dedup, select], "filter_first": [select, dedup]}


@pytest.fixture
def parameters():
    return {
        "key": "receipt_id",
        "region_column": "状态",
        "region": "0007,$key",
        "order": "filter_first",
    }


def test_binding_preserves_literal_parameters_and_requested_order(template, parameters):
    original = deepcopy(template)
    result = render_csv_template(template, parameters, ["receipt_id", "状态"])
    assert result["plan"] == [
        {
            "capability": "tabular.filter",
            "options": {"column": "状态", "operator": "equals", "value": "0007,$key"},
        },
        {
            "capability": "tabular.deduplicate",
            "options": {"key_columns": ["receipt_id"], "keep": "first"},
        },
    ]
    assert template == original
    parameters["order"] = "dedup_first"
    parameters["region"] = ""
    other = render_csv_template(template, parameters, ["receipt_id", "状态"])
    assert other["plan"][0]["capability"] == "tabular.deduplicate"
    assert other["plan"][1]["options"]["value"] == ""
    assert other["template_sha256"] == result["template_sha256"]
    assert other["parameters_sha256"] != result["parameters_sha256"]


@pytest.mark.parametrize("change", ["keep", "operator", "slot", "extra", "same_order"])
def test_only_the_bounded_two_step_template_can_bind(template, parameters, change):
    template = deepcopy(template)
    if change == "keep":
        template["dedup_first"][0]["options"]["keep"] = "last"
    elif change == "operator":
        template["dedup_first"][1]["options"]["operator"] = "contains"
    elif change == "slot":
        template["filter_first"][0]["options"]["value"] = "literal"
    elif change == "extra":
        template["filter_first"][0]["options"]["output_path"] = "result.csv"
    else:
        template["filter_first"] = template["dedup_first"]
    with pytest.raises(ValueError, match="bounded"):
        render_csv_template(template, parameters, ["receipt_id", "状态"])


@pytest.mark.parametrize(
    "change",
    ["unknown_column", "extra_parameter", "nonstring", "invalid_order", "duplicate_columns"],
)
def test_explicit_parameters_and_columns_are_checked(template, parameters, change):
    columns = ["receipt_id", "状态"]
    if change == "unknown_column":
        parameters["key"] = "receipt_id "
    elif change == "extra_parameter":
        parameters["keep"] = "last"
    elif change == "nonstring":
        parameters["region"] = 7
    elif change == "invalid_order":
        parameters["order"] = "reverse"
    else:
        columns.append("receipt_id")
    with pytest.raises(ValueError):
        render_csv_template(template, parameters, columns)


def test_public_cli_binds_json_metadata_and_rejects_duplicate_fields(
    tmp_path, template, parameters
):
    paths = {
        "template": tmp_path / "template.json",
        "parameters": tmp_path / "parameters.json",
        "columns": tmp_path / "columns.json",
    }
    for key, value in {
        "template": template,
        "parameters": parameters,
        "columns": ["receipt_id", "状态"],
    }.items():
        paths[key].write_text(json.dumps(value), encoding="utf-8")
    arguments = ["workflow-render-csv"]
    for key, path in paths.items():
        arguments.extend(["--" + key, str(path)])
    runner = CliRunner()
    result = runner.invoke(main, arguments)
    assert result.exit_code == 0
    assert json.loads(result.output) == render_csv_template(
        template, parameters, ["receipt_id", "状态"]
    )
    paths["parameters"].write_text('{"key":"a","key":"b"}', encoding="utf-8")
    rejected = runner.invoke(main, arguments)
    assert rejected.exit_code != 0 and "duplicate" in rejected.output


def test_whitespace_only_column_is_rejected_but_literal_column_spacing_is_preserved(
    template, parameters
):
    with pytest.raises(ValueError, match="columns"):
        render_csv_template(template, parameters, ["receipt_id", "状态", "   "])
    parameters["key"] = " id "
    result = render_csv_template(template, parameters, [" id ", "状态"])
    assert result["plan"][1]["options"]["key_columns"] == [" id "]
    with pytest.raises(ValueError, match="exactly"):
        render_csv_template(template, parameters, ["id", "状态"])

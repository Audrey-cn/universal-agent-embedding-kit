from __future__ import annotations

import json

from click.testing import CliRunner

from src.cli import main
from src.workflow.csv_intent import bind_csv_intent_reply, build_csv_intent_request


def _write(path, value):
    path.write_text(json.dumps(value))
    return str(path)


def _fixture(tmp_path, rows="1,open\n2,open\n"):
    columns = ["id", "state"]
    request = build_csv_intent_request(
        "Filter state open first, then keep first row per id",
        columns,
    )
    binding = bind_csv_intent_reply(
        json.dumps(
            {
                "key": "id",
                "region_column": "state",
                "region": "open",
                "order": "filter_first",
            }
        ),
        columns,
        request=request,
    )
    source = tmp_path / "source.csv"
    source.write_text("id,state\n" + rows)
    args = [
        "--request",
        _write(tmp_path / "request.json", request),
        "--binding",
        _write(tmp_path / "binding.json", binding),
        "--columns",
        _write(tmp_path / "columns.json", columns),
        "--source",
        str(source),
    ]
    cache_args = [
        "--model-key",
        _write(
            tmp_path / "model.json",
            {
                "provider": "test",
                "model": "test",
                "version": "v1",
            },
        ),
        "--cache-dir",
        str(tmp_path / "cache"),
    ]
    return args, cache_args, source


def test_cache_cli_reuses_named_parameters_on_new_rows_and_rechecks_source(tmp_path):
    args, cache_args, source = _fixture(tmp_path)
    stored = CliRunner().invoke(main, ["workflow-store-csv-binding", *args, *cache_args])
    assert stored.exit_code == 0, stored.output
    assert json.loads(stored.output)["status"] == "stored"
    source.write_text("id,state\n9,closed\n001,open\n")
    # Lookup does not receive a caller-supplied binding; it reconstructs it.
    lookup = [x for i, x in enumerate(args) if i not in (2, 3)]
    hit = CliRunner().invoke(main, ["workflow-lookup-csv-binding", *lookup, *cache_args])
    assert hit.exit_code == 0, hit.output
    result = json.loads(hit.output)
    assert result["status"] == "hit"
    assert result["binding"]["parameters"]["key"] == "id"
    assert result["planner_usage"]["status"] == "not_invoked"
    assert result["planner_usage"]["usage"] is None
    source.write_text("id,state\n,open\n")
    refused = CliRunner().invoke(main, ["workflow-lookup-csv-binding", *lookup, *cache_args])
    assert refused.exit_code == 1, refused.output
    assert json.loads(refused.output)["status"] == "rejected"


def test_preflight_cli_rejects_only_blank_keys_that_would_reach_dedup(tmp_path):
    args, _, source = _fixture(tmp_path, rows=",closed\n1,open\n")
    good = CliRunner().invoke(main, ["workflow-preflight-csv-binding", *args])
    assert good.exit_code == 0, good.output
    assert json.loads(good.output)["status"] == "ready"
    source.write_text("id,state\n,open\n1,open\n")
    bad = CliRunner().invoke(main, ["workflow-preflight-csv-binding", *args])
    assert bad.exit_code == 1
    assert "key" in bad.output and "blank" in bad.output


def test_store_cli_does_not_publish_a_binding_for_invalid_current_data(tmp_path):
    args, cache_args, source = _fixture(tmp_path, rows=",open\n")
    original = source.read_bytes()
    result = CliRunner().invoke(main, ["workflow-store-csv-binding", *args, *cache_args])
    assert result.exit_code == 1
    assert "key" in result.output and "blank" in result.output
    assert source.read_bytes() == original
    assert not list((tmp_path / "cache").glob("*.json"))

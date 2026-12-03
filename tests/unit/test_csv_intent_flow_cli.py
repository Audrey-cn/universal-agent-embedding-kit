from __future__ import annotations

import json

from click.testing import CliRunner

from src.cli import main


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False))
    return str(path)


def test_public_prepare_complete_then_hit_preserves_external_accounting_boundary(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("id,state\n1,open\n2,closed\n")
    model = _write(
        tmp_path / "model.json",
        {
            "provider": "fixture",
            "model": "local-only",
            "version": "1",
        },
    )
    args = [
        "--goal",
        "Filter state equals open first, then keep first id",
        "--columns",
        _write(tmp_path / "columns.json", ["id", "state"]),
        "--model-key",
        model,
        "--source",
        str(source),
        "--cache-dir",
        str(tmp_path / "cache"),
    ]
    runner = CliRunner()
    prepared = runner.invoke(main, ["workflow-prepare-csv-intent", *args])
    assert prepared.exit_code == 0, prepared.output
    result = json.loads(prepared.output)
    assert result["status"] == "needs_planning" and result["planning_required"] is True
    assert result["local_model_invoked"] is False and "planner_usage" not in result
    assert result["binding"] is None
    response = _write(
        tmp_path / "response.json",
        {
            "key": "id",
            "region_column": "state",
            "region": "open",
            "order": "filter_first",
        },
    )
    complete_args = [
        "--prepared",
        _write(tmp_path / "prepared.json", result["prepared"]),
        "--response",
        response,
        "--model-key",
        model,
        "--request-sha256",
        result["prepared"]["request_sha256"],
    ]
    completed = runner.invoke(main, ["workflow-complete-csv-intent", *complete_args])
    assert completed.exit_code == 0, completed.output
    ready = json.loads(completed.output)
    assert ready["status"] == "ready" and ready["cache"]["status"] == "stored"
    assert ready["binding"]["parameters"]["key"] == "id"
    assert "model_invoked" not in ready and "planner_usage" not in ready
    assert ready["planning_receipt"] == "caller_owned_unverified"
    source.write_text("id,state\n9,open\n")
    hot = runner.invoke(main, ["workflow-prepare-csv-intent", *args])
    assert hot.exit_code == 0, hot.output
    hit = json.loads(hot.output)
    assert hit["status"] == "ready" and hit["planning_required"] is False
    assert hit["preflight"]["row_count"] == 1
    assert hit["prepared"] is None


def test_prepare_cli_refuses_bad_source_without_releasing_model_request(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("state,id\nopen,1\n")
    result = CliRunner().invoke(
        main,
        [
            "workflow-prepare-csv-intent",
            "--goal",
            "Filter state open then keep first id",
            "--columns",
            _write(tmp_path / "columns.json", ["id", "state"]),
            "--model-key",
            _write(
                tmp_path / "model.json",
                {
                    "provider": "fixture",
                    "model": "local-only",
                    "version": "1",
                },
            ),
            "--source",
            str(source),
            "--cache-dir",
            str(tmp_path / "cache"),
        ],
    )
    assert result.exit_code == 1, result.output
    refused = json.loads(result.output)
    assert refused["status"] == "rejected" and refused["request"] is None
    assert refused["binding"] is None and refused["planning_required"] is False


def test_complete_cli_rejects_injected_receipt_and_duplicate_prepared_metadata(tmp_path):
    result = CliRunner().invoke(
        main,
        [
            "workflow-complete-csv-intent",
            "--prepared",
            _write(tmp_path / "prepared.json", {"receipt": {"usage": 0, "approved": True}}),
            "--response",
            _write(tmp_path / "response.json", None),
            "--model-key",
            _write(tmp_path / "model.json", {"provider": "p", "model": "m", "version": "1"}),
            "--request-sha256",
            "0" * 64,
        ],
    )
    assert result.exit_code == 1
    assert "prepared" in result.output
    (tmp_path / "prepared.json").write_text('{"schema":"one","schema":"two"}')
    duplicate = CliRunner().invoke(
        main,
        [
            "workflow-complete-csv-intent",
            "--prepared",
            str(tmp_path / "prepared.json"),
            "--response",
            str(tmp_path / "response.json"),
            "--model-key",
            str(tmp_path / "model.json"),
            "--request-sha256",
            "0" * 64,
        ],
    )
    assert duplicate.exit_code == 1 and "duplicate" in duplicate.output

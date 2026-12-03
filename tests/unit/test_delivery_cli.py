from __future__ import annotations

import json
import sqlite3

from click.testing import CliRunner

from src.cli import main


def _write(path, value):
    path.write_text(json.dumps(value))
    return str(path)


def test_task_cost_summary_cli_counts_failed_attempt_before_recovery(tmp_path):
    attempt = {
        "attempt_id": "first",
        "task_id": "task",
        "cohort": "cold",
        "arm": "recipe",
        "status": "failed",
        "phase": "planning",
        "parent_attempt_id": None,
        "cost_scope": "exclusive",
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 2,
        },
        "model_calls": 1,
        "elapsed_ns": 100,
        "human_seconds": None,
        "measured_cost": None,
        "currency": None,
    }
    ledger = {
        "schema": "uaek.task-cost-ledger/v1",
        "tasks": [{"task_id": "task", "cohort": "cold", "arm": "recipe", "outcome": "accepted"}],
        "attempts": [attempt, dict(attempt, attempt_id="recovery", status="completed")],
    }
    result = CliRunner().invoke(
        main, ["task-cost-summary", "--ledger", _write(tmp_path / "ledger.json", ledger)]
    )
    assert result.exit_code == 0, result.output
    group = json.loads(result.output)["groups"][0]
    assert group["usage_total"] == 24
    assert group["metrics"]["model_calls"]["per_accepted_task"] == 2
    assert group["metrics"]["measured_cost"]["total"] is None


def test_response_cli_rejects_unfinished_terminal_draft(tmp_path):
    packet = {
        "schema": "uaek.rpe-handoff/v1",
        "upstream_operation_id": "upstream",
        "verified_step": {
            "capability": "tabular.deduplicate",
            "run_id": "run",
            "output_sha256": "a" * 64,
        },
        "remaining": "Filter state open",
        "constraints": ["preserve_original"],
        "planning_contract": {"remaining_after_next": "", "terminal_after_next": True},
    }
    step = {
        "capability": "tabular.filter",
        "options": {"column": "state", "operator": "equals", "value": "open"},
    }
    response = dict(step, remaining="Still need to filter")
    args = [
        "workflow-validate-response",
        "--packet",
        _write(tmp_path / "packet.json", packet),
        "--response",
        _write(tmp_path / "response.json", response),
        "--expected-step",
        _write(tmp_path / "expected.json", step),
    ]
    rejected = CliRunner().invoke(main, args)
    assert rejected.exit_code == 1
    assert "remaining" in rejected.output
    _write(tmp_path / "response.json", dict(step, remaining=""))
    accepted = CliRunner().invoke(main, args)
    assert accepted.exit_code == 0, accepted.output
    assert json.loads(accepted.output) == dict(step, remaining="")


def test_sqlite_backup_cli_cold_copy_and_reject_modified_snapshot(tmp_path):
    source, snapshot = tmp_path / "live.db", tmp_path / "snapshot.db"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO runs VALUES('accepted-run')")
    result = CliRunner().invoke(
        main, ["sqlite-backup", "--source", str(source), "--destination", str(snapshot)]
    )
    assert result.exit_code == 0, result.output
    manifest = json.loads(result.output)
    manifest_path = _write(tmp_path / "manifest.json", manifest)
    cold = tmp_path / "cold.db"
    cold.write_bytes(snapshot.read_bytes())
    args = ["sqlite-verify", "--manifest", manifest_path, "--snapshot", str(cold)]
    verified = CliRunner().invoke(main, args)
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.output)["passed"]
    with sqlite3.connect(cold) as db:
        db.execute("INSERT INTO runs VALUES('unexpected')")
    rejected = CliRunner().invoke(main, args)
    assert rejected.exit_code == 1
    assert "bytes differ" in rejected.output.lower()

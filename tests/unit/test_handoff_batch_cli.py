"""Actual CLI entrypoints preserve isolated batch outcomes and explicit completion."""

import json

from click.testing import CliRunner

from src.cli import main
from tests.unit.test_portable_handoff import exported


def create(runner, tmp_path, entries):
    path = tmp_path / "entries.json"
    path.write_text(json.dumps(entries))
    batch = tmp_path / "batch"
    result = runner.invoke(
        main, ["workflow-batch-create", "--batch", str(batch), "--entries", str(path)]
    )
    assert result.exit_code == 0, result.output
    return batch, json.loads(result.output)


def invoke(runner, command, batch, *args):
    result = runner.invoke(main, ["workflow-batch-" + command, "--batch", str(batch), *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_cli_create_status_prepare_reuses_and_isolates_bad_peer(tmp_path):
    _, bundle, exported_result = exported(tmp_path)
    runner = CliRunner()
    entries = [
        {"item_id": "good", "bundle": str(bundle), "trusted_sha256": exported_result["sha256"]},
        {"item_id": "bad", "bundle": str(tmp_path / "missing.zip"), "trusted_sha256": "a" * 64},
    ]
    batch, state = create(runner, tmp_path, entries)
    assert state["total"] == 2 and state["counts"]["pending"] == 2
    state = invoke(runner, "prepare", batch)
    assert state["counts"]["ready"] == state["counts"]["blocked"] == 1
    assert state["all_completed"] is False
    good = next(item for item in state["items"] if item["item_id"] == "good")
    assert good["prepared"]["approval_inherited"] is False
    first_workspace = good["prepared"]["workspace"]
    state = invoke(runner, "prepare", batch, "--item-id", "good")
    good = next(item for item in state["items"] if item["item_id"] == "good")
    assert good["prepared"]["workspace"] == first_workspace
    assert good["attempts"] == 1
    assert invoke(runner, "status", batch)["counts"] == state["counts"]


def test_cli_unknown_or_duplicate_selection_has_no_prepare_side_effects(tmp_path):
    _, bundle, result = exported(tmp_path)
    runner = CliRunner()
    batch, _ = create(
        runner,
        tmp_path,
        [{"item_id": "good", "bundle": str(bundle), "trusted_sha256": result["sha256"]}],
    )
    for selection in [("good", "unknown"), ("good", "good")]:
        arguments = [part for item in selection for part in ("--item-id", item)]
        result = runner.invoke(main, ["workflow-batch-prepare", "--batch", str(batch), *arguments])
        assert result.exit_code == 1 and "Error:" in result.output
        assert invoke(runner, "status", batch)["counts"]["pending"] == 1


def test_cli_rejects_invalid_entries_without_creating_batch(tmp_path):
    runner = CliRunner()
    path = tmp_path / "entries.json"
    batch = tmp_path / "batch"
    for raw in ["{}", '[{"item_id":"x","item_id":"y"}]', "[" + " " * 65537 + "]"]:
        path.write_text(raw)
        result = runner.invoke(
            main, ["workflow-batch-create", "--batch", str(batch), "--entries", str(path)]
        )
        assert result.exit_code == 1 and "Error:" in result.output
        assert not batch.exists()


def test_cli_completion_invalid_receipt_is_explicit_and_cannot_mark_success(tmp_path):
    _, bundle, result = exported(tmp_path)
    runner = CliRunner()
    batch, _ = create(
        runner,
        tmp_path,
        [{"item_id": "one", "bundle": str(bundle), "trusted_sha256": result["sha256"]}],
    )
    invoke(runner, "prepare", batch)
    bad_receipt = tmp_path / "wrong-receipt.json"
    bad_receipt.write_text("{}")
    result = runner.invoke(
        main,
        [
            "workflow-batch-complete",
            "--batch",
            str(batch),
            "--item-id",
            "one",
            "--receipt",
            str(bad_receipt),
        ],
    )
    # A rejected item is reported explicitly, without turning it into a completed item.
    assert result.exit_code in (0, 1), result.output
    if result.exit_code == 0:
        assert json.loads(result.output)["status"] != "completed"
    else:
        assert "Error:" in result.output
    assert invoke(runner, "status", batch)["counts"]["completed"] == 0


def test_cli_deeply_nested_json_reports_structural_error_without_creating_batch(tmp_path):
    path, batch = tmp_path / "entries.json", tmp_path / "batch"
    path.write_text("[" * 16000 + "]" * 16000)
    result = CliRunner().invoke(
        main, ["workflow-batch-create", "--batch", str(batch), "--entries", str(path)]
    )
    assert result.exit_code == 1 and "Error:" in result.output
    assert not batch.exists()

"""Persistent batch preparation never grants Host approval or retries uncertainty."""

import concurrent.futures
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.evidence.common import stable_digest
from tests.test_rpe_csv_evidence import FINAL, _receipt
from tests.unit.test_portable_handoff import exported


def api():
    from src.workflow import handoff_batch

    return handoff_batch


def registered(tmp_path, **kwargs):
    _, bundle, exported_result = exported(tmp_path, **kwargs)
    batch = tmp_path / "batch"
    api().create_rpe_handoff_batch(
        batch, [{"item_id": "first", "bundle": bundle, "trusted_sha256": exported_result["sha256"]}]
    )
    return batch, bundle


def receipt_for(prepared, *, output=FINAL, same_ids=False, draft_change=False):
    workspace = Path(prepared["workspace"])
    source = workspace / "artifact.csv"
    target = workspace / prepared["request"]["draft"]["execution"]["output_path"]
    target.write_text(output)
    result = _receipt(prepared["request"]["draft"]["capability"], source, target)
    result["host_context"] = {"workspace": str(workspace)}
    result["draft"] = copy.deepcopy(prepared["request"]["draft"])
    plan = result["run"]["steps"][0]["evidence"]["plan"]
    plan.update(input_path=str(source), output_path=str(target))
    if prepared["request"]["draft"]["capability"] == "tabular.deduplicate":
        plan["encoding"] = prepared["request"]["draft"]["execution"]["encoding"]
    else:
        opts = json.loads(plan["options_json"])
        opts["encoding"] = prepared["request"]["draft"]["execution"]["encoding"]
        plan["options_json"] = json.dumps(opts)
    plan_hash = stable_digest(plan)
    artifact = result["artifact"]
    artifact.update(path=str(target), plan_sha256=plan_hash)
    result["run"]["steps"][0]["evidence"]["plan_sha256"] = plan_hash
    result["run"]["verification"]["plan_sha256"] = plan_hash
    proposal = result["proposal"]
    proposal["draft"] = copy.deepcopy(prepared["request"]["draft"])
    if draft_change:
        proposal["draft"]["requirements"][0]["text"] += " changed"
    proposal["machine_contract"]["execution"].update(
        input_path=str(source),
        output_path=str(target),
        encoding=prepared["request"]["draft"]["execution"]["encoding"],
    )
    proposal_doc = {
        k: v for k, v in proposal.items() if k not in ("proposal_id", "proposal_sha256")
    }
    digest = stable_digest(proposal_doc)
    proposal.update(proposal_id=digest, proposal_sha256=digest)
    result.update(proposal_id=digest, digest=digest)
    result["execution_result"]["proposal_id"] = digest
    if same_ids:
        result["operation_id"] = prepared["upstream"]["operation_id"]
    path = workspace / "host-receipt.json"
    path.write_text(json.dumps(result))
    return path


def test_registration_is_pending_and_validates_every_entry_before_writing(tmp_path):
    batch = tmp_path / "batch"
    entries = [{"item_id": "ok", "bundle": tmp_path / "missing.zip", "trusted_sha256": "a" * 64}]
    result = api().create_rpe_handoff_batch(batch, entries)
    assert result["counts"] == dict(
        pending=1, ready=0, needs_reconciliation=0, completed=0, blocked=0
    )
    assert result["items"][0] == dict(
        item_id="ok",
        status="pending",
        prepared=None,
        completion=None,
        error=None,
        reused=False,
        attempts=0,
    )
    assert result["total"] == 1 and result["all_completed"] is False
    with pytest.raises(FileExistsError):
        api().create_rpe_handoff_batch(batch, entries)
    bad = tmp_path / "bad"
    with pytest.raises(ValueError):
        api().create_rpe_handoff_batch(bad, entries + [{**entries[0], "item_id": "../bad"}])
    assert not bad.exists()


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [{}],
        [{"item_id": "a", "bundle": "text", "trusted_sha256": "a" * 64}],
        [{"item_id": "a", "bundle": Path("/abs"), "trusted_sha256": "A" * 64}],
    ],
)
def test_invalid_registration_is_atomic(tmp_path, invalid):
    with pytest.raises((TypeError, ValueError)):
        api().create_rpe_handoff_batch(tmp_path / "batch", invalid)
    assert not (tmp_path / "batch").exists()


def test_prepare_restart_reuses_one_verified_workspace(tmp_path):
    batch, _ = registered(tmp_path, database=True)
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert first["status"] == "ready" and first["attempts"] == 1 and not first["reused"]
    assert not Path(first["prepared"]["fresh_db"]).exists()
    second = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert second["prepared"] == first["prepared"]
    assert second["reused"] and second["attempts"] == 1
    assert api().inspect_rpe_handoff_batch(batch)["items"][0]["status"] == "ready"


def test_missing_bundle_is_isolated_and_retryable(tmp_path):
    batch, bundle = registered(tmp_path)
    raw = bundle.read_bytes()
    bundle.unlink()
    assert api().prepare_rpe_handoff_batch_item(batch, "first")["status"] == "blocked"
    bundle.write_bytes(raw)
    assert api().prepare_rpe_handoff_batch_item(batch, "first")["status"] == "ready"


@pytest.mark.parametrize("role", ["artifact.csv", "next-request.json", "preflight.json"])
def test_reuse_reverifies_materialized_files(tmp_path, role):
    batch, _ = registered(tmp_path)
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    target = Path(first["prepared"]["workspace"]) / role
    before = target.read_bytes()
    target.write_bytes(before + b"changed")
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "blocked" and result["attempts"] == 1
    target.write_bytes(before)
    assert api().prepare_rpe_handoff_batch_item(batch, "first")["status"] == "ready"


def test_bundle_tamper_and_host_state_block_reimport(tmp_path):
    batch, bundle = registered(tmp_path)
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    original = bundle.read_bytes()
    bundle.write_bytes(original + b"tamper")
    assert api().inspect_rpe_handoff_batch(batch)["items"][0]["status"] == "blocked"
    bundle.write_bytes(original)
    db = Path(first["prepared"]["fresh_db"])
    db.write_bytes(b"not a database and must never be opened")
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "needs_reconciliation" and result["attempts"] == 1
    assert db.read_bytes().startswith(b"not a database")


def test_lost_import_return_adopts_workspace(tmp_path, monkeypatch):
    batch, _ = registered(tmp_path)
    original = api().portable.import_rpe_handoff_bundle

    def lost(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("lost response")

    monkeypatch.setattr(api().portable, "import_rpe_handoff_bundle", lost)
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert first["status"] in ("ready", "needs_reconciliation")
    monkeypatch.setattr(api().portable, "import_rpe_handoff_bundle", original)
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "ready" and result["attempts"] == 1 and result["reused"]


@pytest.mark.parametrize("complete_candidate", [False, True])
def test_orphan_partial_or_multiple_workspaces_are_preserved(tmp_path, complete_candidate):
    batch, _ = registered(tmp_path)
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    workspace = Path(first["prepared"]["workspace"])
    orphan = workspace.parent / "uaek-rpe-partial"
    orphan.mkdir()
    (orphan / "keep").write_text("uncertain")
    if not complete_candidate:
        (workspace / "preflight.json").unlink()
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "needs_reconciliation" and result["attempts"] == 1
    assert (orphan / "keep").read_text() == "uncertain"


def test_concurrent_process_prepare_imports_once(tmp_path):
    batch, _ = registered(tmp_path)
    code = (
        "import json,sys; from pathlib import Path; "
        "from src.workflow.handoff_batch import prepare_rpe_handoff_batch_item as p; "
        'print(json.dumps(p(Path(sys.argv[1]), "first")))'
    )

    def run():
        return json.loads(
            subprocess.check_output([sys.executable, "-c", code, str(batch)], text=True)
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: run(), range(4)))
    assert {r["status"] for r in results} == {"ready"}
    assert {r["attempts"] for r in results} == {1}
    assert len({r["prepared"]["workspace"] for r in results}) == 1


def test_abrupt_exit_after_durable_import_keeps_committed_intent(tmp_path):
    batch, _ = registered(tmp_path)
    code = """import os,sys
from pathlib import Path
from src.workflow import handoff_batch as b
original = b.portable.import_rpe_handoff_bundle
def die(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(72)
b.portable.import_rpe_handoff_bundle = die
b.prepare_rpe_handoff_batch_item(Path(sys.argv[1]), 'first')
"""
    process = subprocess.run([sys.executable, "-c", code, str(batch)], check=False)
    assert process.returncode == 72
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "ready" and result["attempts"] == 1 and result["reused"]


def test_completion_is_idempotent_and_reverified(tmp_path):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared)
    result = api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)
    assert result["status"] == "completed" and result["completion"]["contract_passed"]
    assert api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)["reused"]
    assert api().inspect_rpe_handoff_batch(batch)["all_completed"]
    source = Path(prepared["workspace"]) / "continued.csv"
    source.write_text("tampered")
    assert api().inspect_rpe_handoff_batch(batch)["items"][0]["status"] == "blocked"
    assert api().prepare_rpe_handoff_batch_item(batch, "first")["status"] == "blocked"


@pytest.mark.parametrize(
    "kwargs", [{"output": "customer_id,region,note\n"}, {"same_ids": True}, {"draft_change": True}]
)
def test_completion_rejects_wrong_semantics_old_identity_or_changed_draft(tmp_path, kwargs):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared, **kwargs)
    result = api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)
    assert result["status"] == "blocked" and result["completion"] is None


def test_completion_copy_survives_lost_ledger_update(tmp_path, monkeypatch):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared)
    original = api()._save

    def lost(connection, row):
        if row["status"] == "completed":
            raise RuntimeError("lost completion update")
        return original(connection, row)

    monkeypatch.setattr(api(), "_save", lost)
    with pytest.raises(RuntimeError, match="lost completion"):
        api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)
    monkeypatch.setattr(api(), "_save", original)
    result = api().inspect_rpe_handoff_batch(batch)["items"][0]
    assert result["status"] == "completed" and result["reused"]


def test_evidence_symlink_is_rejected(tmp_path):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    target = Path(prepared["workspace"]) / "artifact.csv"
    raw = target.read_bytes()
    target.unlink()
    elsewhere = tmp_path / "elsewhere.csv"
    elsewhere.write_bytes(raw)
    target.symlink_to(elsewhere)
    result = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert result["status"] == "blocked" and result["attempts"] == 1


def test_blocked_bundle_remains_blocked_on_inspect_until_explicit_retry(tmp_path):
    batch, bundle = registered(tmp_path)
    raw = bundle.read_bytes()
    bundle.write_bytes(b"broken")
    first = api().prepare_rpe_handoff_batch_item(batch, "first")
    assert first["status"] == "blocked"
    second = api().inspect_rpe_handoff_batch(batch)["items"][0]
    assert second["status"] == "blocked" and second["error"] == first["error"]
    bundle.write_bytes(raw)
    assert api().inspect_rpe_handoff_batch(batch)["items"][0]["status"] == "blocked"
    assert api().prepare_rpe_handoff_batch_item(batch, "first")["status"] == "ready"


@pytest.mark.parametrize("field", ["host_context", "proposal"])
def test_completion_malformed_metadata_is_isolated(tmp_path, field):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared)
    document = json.loads(receipt.read_text())
    document[field] = []
    receipt.write_text(json.dumps(document))
    assert (
        api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)["status"]
        == "blocked"
    )


def test_completion_rejects_top_level_draft_tamper(tmp_path):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared)
    document = json.loads(receipt.read_text())
    document["draft"]["requirements"][0]["text"] += " changed"
    receipt.write_text(json.dumps(document))
    assert (
        api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)["status"]
        == "blocked"
    )


def test_completion_cross_workspace_and_malformed_csv_are_blocked(tmp_path):
    batch, _ = registered(tmp_path)
    prepared = api().prepare_rpe_handoff_batch_item(batch, "first")["prepared"]
    receipt = receipt_for(prepared)
    document = json.loads(receipt.read_text())
    document["host_context"]["workspace"] = str(tmp_path)
    receipt.write_text(json.dumps(document))
    assert (
        api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)["status"]
        == "blocked"
    )
    receipt = receipt_for(prepared, output='customer_id,region,note\n"unterminated')
    assert (
        api().complete_rpe_handoff_batch_item(batch, "first", receipt=receipt)["status"]
        == "blocked"
    )

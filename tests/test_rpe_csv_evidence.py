"""Test the portable verifier independently of an RPE installation."""

import hashlib
import json

import pytest
from click.testing import CliRunner

from src.evidence.cli import evidence
from src.evidence.common import stable_digest
from src.evidence.rpe_csv import DEDUP, FILTER, verify_customer_workflow

HEADER = "customer_id,region,note\n"
RAW = HEADER + '0041,EU,"first,keep"\n0041,APAC,later\n0007,APAC,blue\n0008,APAC,red\n'
DEDUPED = HEADER + '0041,EU,"first,keep"\n0007,APAC,blue\n0008,APAC,red\n'
FINAL = HEADER + "0007,APAC,blue\n0008,APAC,red\n"
FILTERED = HEADER + "0041,APAC,later\n0007,APAC,blue\n0008,APAC,red\n"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _receipt(cap, inp, out, *, style="minify"):
    in_hash, out_hash = _sha(inp.read_bytes()), _sha(out.read_bytes())
    plan = dict(
        capability=cap,
        contract_version=1,
        constraints=["preserve_order", "preserve_original"],
        input_format="csv",
        input_path=f"/original/{inp.name}",
        input_sha256=in_hash,
        output_path=f"/original/{out.name}",
    )
    if cap == DEDUP:
        options = {
            "key_columns": ["customer_id"],
            "keep": "first",
            "sheet": None,
            "encoding": "utf-8-sig",
            "delimiter": ",",
        }
        plan.update(options)
    elif cap == "json.normalize":
        options = {"style": style}
        plan.update(
            options,
            executor_id="builtin/json-normalize",
            executor_revision="a" * 64,
            verifier_revision="b" * 64,
            input_format="json",
        )
    else:
        options = {
            "column": "region",
            "operator": "equals",
            "value": "APAC",
            "encoding": "utf-8",
            "delimiter": ",",
        }
        plan["options_json"] = json.dumps(options)
    plan_hash = stable_digest(plan)
    if cap == "json.normalize":
        plan.update(goal="Normalize JSON", source_ref="fixture", session_id="first")
    artifact = {
        "published": True,
        "path": plan["output_path"],
        "input_sha256": in_hash,
        "sha256": out_hash,
        "plan_sha256": plan_hash,
    }
    proposal = {
        "schema_version": "rpe.proposal/v1",
        "draft": {"capability": cap},
        "machine_contract": {
            "capability": cap,
            "contract_version": 1,
            "constraints": list(plan["constraints"]),
            "execution": {
                **options,
                "input_path": plan["input_path"],
                "output_path": plan["output_path"],
            },
        },
        "input_sha256": in_hash,
    }
    proposal_id = stable_digest(proposal)
    confirmation = _sha(cap.encode())
    run_id = f"run-{cap}"
    view = {
        "operation_id": f"op-{cap}",
        "status": "succeeded",
        "confirmation_id": confirmation,
        "proposal_id": proposal_id,
        "digest": proposal_id,
        "run_id": run_id,
        "event_id": "review-" + confirmation,
        "proposal": {**proposal, "proposal_id": proposal_id, "proposal_sha256": proposal_id},
        "run": {
            "run_id": run_id,
            "event_id": "review-" + confirmation,
            "status": "succeeded",
            "steps": [
                {"stage": "plan", "evidence": {"plan": plan, "plan_sha256": plan_hash}},
                {"stage": "complete", "evidence": artifact},
            ],
            "verification_ok": 1,
            "verification": {
                "passed": True,
                "plan_sha256": plan_hash,
                "input_sha256": in_hash,
                "output_sha256": out_hash,
            },
            "artifact": artifact,
        },
        "artifact": artifact,
        "execution_result": {
            "confirmation_id": confirmation,
            "proposal_id": proposal_id,
            "run_id": run_id,
            "status": "succeeded",
        },
    }
    if cap == "json.normalize":
        metrics = dict(
            input_bytes=inp.stat().st_size, output_bytes=out.stat().st_size, root_type="object"
        )
        artifact.update(
            metrics,
            format="json",
            actual_executor=dict(
                kind="builtin",
                executor_id=plan["executor_id"],
                code_sha256=plan["executor_revision"],
                plan_sha256=plan_hash,
            ),
        )
        view["run"]["verification"].update(
            metrics,
            checks=dict.fromkeys(
                (
                    "request_bound",
                    "source_unchanged",
                    "strict_json",
                    "root_type_preserved",
                    "raw_tokens_preserved",
                    "requested_style",
                ),
                True,
            ),
        )
    return view


def _case(tmp_path, *, reverse=False, final=None):
    files = [tmp_path / name for name in ("source.csv", "middle.csv", "final.csv")]
    for path, content in zip(
        files,
        [
            RAW,
            FILTERED if reverse else DEDUPED,
            final if final is not None else FILTERED if reverse else FINAL,
        ],
    ):
        path.write_bytes(content.encode())
    first, second = (FILTER, DEDUP) if reverse else (DEDUP, FILTER)
    receipts = {
        first: _receipt(first, files[0], files[1]),
        second: _receipt(second, files[1], files[2]),
    }
    return dict(
        workflow_id="customers",
        source=files[0],
        intermediate=files[1],
        artifact=files[2],
        key="customer_id",
        region_column="region",
        region="APAC",
        dedup_receipt=receipts[DEDUP],
        filter_receipt=receipts[FILTER],
    )


def test_relocatable_receipts_and_semantics(tmp_path):
    args = _case(tmp_path)
    args["dedup_receipt"] = {"structuredContent": args["dedup_receipt"], "isError": False}
    result = verify_customer_workflow(**args)
    assert result["passed"] and result["evidence_valid"]
    assert result["business_verdict"]["actual_row_count"] == 2
    assert result["business_verdict"]["first_differing_row"] is None


def test_reversed_chain_passes_contracts_but_fails_goal(tmp_path):
    result = verify_customer_workflow(**_case(tmp_path, reverse=True))
    assert result["evidence_valid"] and not result["passed"]
    assert [s["capability"] for s in result["steps"]] == [FILTER, DEDUP]
    verdict = result["business_verdict"]
    assert not verdict["operation_order_matches"]
    assert verdict["extra_rows"] == [{"customer_id": "0041", "region": "APAC", "note": "later"}]
    assert verdict["missing_rows"] == []


def test_preserves_row_order_even_when_membership_matches(tmp_path):
    result = verify_customer_workflow(
        **_case(tmp_path, final=HEADER + "0008,APAC,red\n0007,APAC,blue\n")
    )
    verdict = result["business_verdict"]
    assert not result["passed"] and result["evidence_valid"]
    assert not verdict["extra_rows"] and not verdict["missing_rows"]
    assert verdict["first_differing_row"]["actual"]["customer_id"] == "0008"


@pytest.mark.parametrize(
    "failure",
    [
        "unconfirmed",
        "unpublished",
        "tampered",
        "missing",
        "input",
        "intermediate",
        "artifact",
        "torn_receipt",
        "swapped_receipt",
    ],
)
def test_refuses_incomplete_or_changed_evidence(tmp_path, failure):
    args = _case(tmp_path)
    if failure == "unconfirmed":
        args["dedup_receipt"]["confirmation_id"] = None
    elif failure == "unpublished":
        args["filter_receipt"]["artifact"]["published"] = False
    elif failure == "tampered":
        args["dedup_receipt"]["proposal"]["draft"]["capability"] = "changed"
    elif failure == "missing":
        args["dedup_receipt"] = tmp_path / "missing.json"
    elif failure == "torn_receipt":
        args["filter_receipt"]["run"]["steps"].pop()
    elif failure == "swapped_receipt":
        args["filter_receipt"] = args["dedup_receipt"]
    else:
        args["source" if failure == "input" else failure].write_bytes(b"changed")
    result = verify_customer_workflow(**args)
    assert result["errors"] and not result["evidence_valid"] and not result["passed"]
    assert not result["business_verdict"]["evaluated"]


def test_cli_returns_json_and_nonzero_for_goal_failure(tmp_path):
    args = _case(tmp_path, reverse=True)
    flags = []
    for key, value in args.items():
        if key.endswith("_receipt"):
            path = tmp_path / (key + ".json")
            path.write_text(json.dumps(value))
            value = path
        flags.extend(["--" + key.replace("_", "-"), str(value)])
    reply = CliRunner().invoke(evidence, ["rpe-csv", *flags])
    assert reply.exit_code == 1
    assert json.loads(reply.output)["business_verdict"]["extra_rows"][0]["customer_id"] == "0041"


def test_mcp_wrapper_cannot_read_receipt_by_embedded_path(tmp_path):
    args = _case(tmp_path)
    receipt = tmp_path / "unrequested.json"
    receipt.write_text(json.dumps(args["dedup_receipt"]))
    args["dedup_receipt"] = {"isError": False, "structuredContent": str(receipt)}
    result = verify_customer_workflow(**args)
    assert not result["passed"]
    assert "embedded object" in result["errors"][0]


@pytest.mark.parametrize("kind", ["csv_size", "receipt_size", "duplicate_json_key", "nested"])
def test_input_bounds_fail_closed(tmp_path, kind, monkeypatch):
    from src.evidence import rpe_csv

    args = _case(tmp_path)
    path = tmp_path / "dedup-show.json"
    if kind == "csv_size":
        monkeypatch.setattr(rpe_csv, "MAX_CSV_BYTES", 8)
    elif kind == "receipt_size":
        monkeypatch.setattr(rpe_csv, "MAX_RECEIPT_BYTES", 30)
        path.write_text(json.dumps(args["dedup_receipt"]))
        args["dedup_receipt"] = path
    elif kind == "duplicate_json_key":
        path.write_text('{"run":1,"run":2}')
        args["dedup_receipt"] = path
    else:
        path.write_text('{"extra":' + "[" * 100 + "0" + "]" * 100 + "}")
        args["dedup_receipt"] = path
    result = verify_customer_workflow(**args)
    assert not result["passed"] and not result["evidence_valid"] and result["errors"]


def test_reports_complete_counts_with_bounded_diff_samples(tmp_path, monkeypatch):
    from src.evidence import rpe_csv

    monkeypatch.setattr(rpe_csv, "MAX_DIFFERENCES", 1)
    result = verify_customer_workflow(**_case(tmp_path, final=HEADER + "11,APAC,x\n12,APAC,y\n"))
    verdict = result["business_verdict"]
    assert not result["passed"] and result["evidence_valid"]
    assert verdict["extra_row_count"] == verdict["missing_row_count"] == 2
    assert len(verdict["extra_rows"]) == len(verdict["missing_rows"]) == 1


def _bind_handoff(first, second, **overrides):
    upstream = {
        "operation_id": first["operation_id"],
        "run_id": first["run_id"],
        "sha256": first["artifact"]["sha256"],
        **overrides,
    }
    second["host_context"] = {"upstream_artifact": upstream}
    source_ref = "host:" + stable_digest(["host-request", second["operation_id"], upstream])
    proposal = second["proposal"]
    proposal["source"] = {"source_ref": source_ref}
    _rehash_proposal(second)


def _rehash_proposal(view):
    proposal = view["proposal"]
    document = {k: v for k, v in proposal.items() if k not in {"proposal_id", "proposal_sha256"}}
    digest = stable_digest(document)
    proposal.update(proposal_id=digest, proposal_sha256=digest)
    view.update(proposal_id=digest, digest=digest)
    view["execution_result"]["proposal_id"] = digest


@pytest.mark.parametrize("reverse", [True, False])
def test_linked_handoff_is_independent_of_business_order(tmp_path, reverse):
    args = _case(tmp_path, reverse=reverse)
    receipts = [args["dedup_receipt"], args["filter_receipt"]]
    _bind_handoff(*reversed(receipts) if reverse else receipts)
    result = verify_customer_workflow(**args)
    assert result["content_chain_valid"] and result["verified_handoff"] and result["evidence_valid"]
    assert result["passed"] != reverse


@pytest.mark.parametrize("changed", ["run_id", "operation_id", "sha256", "binding"])
def test_content_chain_alone_cannot_authenticate_declared_handoff(tmp_path, changed):
    args = _case(tmp_path)
    first, second = args["dedup_receipt"], args["filter_receipt"]
    _bind_handoff(first, second, **({} if changed == "binding" else {changed: "other"}))
    if changed == "binding":
        second["host_context"]["source_ref"] = "altered"
    result = verify_customer_workflow(**args)
    assert result["content_chain_valid"] and not result["verified_handoff"]
    assert not result["evidence_valid"] and not result["passed"]


def test_legacy_export_does_not_claim_verified_handoff(tmp_path):
    result = verify_customer_workflow(**_case(tmp_path))
    assert result["passed"] and result["evidence_valid"] and result["content_chain_valid"]
    assert result["verified_handoff"] is False


def test_successful_recovered_attempt_reports_unsupported_evidence(tmp_path):
    args = _case(tmp_path)
    view = args["dedup_receipt"]
    view["execution_result"] = {**view["run"], "retry_of": "failed", "original_run_id": "failed"}
    result = verify_customer_workflow(**args)
    assert not result["passed"]
    assert "unsupported_recovered_run" in result["errors"][0]


def test_header_only_table_respects_cell_limit(tmp_path, monkeypatch):
    from src.evidence import rpe_csv

    monkeypatch.setattr(rpe_csv, "MAX_TABLE_CELLS", 2)
    with pytest.raises(ValueError, match="cell count"):
        rpe_csv._table(b"a,b,c\n")


@pytest.mark.parametrize(
    "field", ["input_path", "output_path", "operator", "constraints", "version", "missing"]
)
def test_reject_even_rehashed_proposal_with_a_different_execution_contract(tmp_path, field):
    args = _case(tmp_path)
    view = args["filter_receipt"]
    contract = view["proposal"]["machine_contract"]
    if field == "missing":
        del view["proposal"]["machine_contract"]
    elif field == "constraints":
        contract["constraints"] = []
    elif field == "version":
        contract["contract_version"] = True
    else:
        contract["execution"][field] = "different"
    _rehash_proposal(view)
    result = verify_customer_workflow(**args)
    assert not result["evidence_valid"] and not result["passed"]
    msg = (
        "unsupported_missing_machine_contract"
        if field == "missing"
        else "approved machine contract"
    )
    assert msg in result["errors"][0]


@pytest.mark.parametrize("reverse", [False, True])
def test_runtime_handoff_exports_verified_state_to_a_fresh_session(tmp_path, reverse):
    from src.workflow import create_rpe_handoff

    inputs = _case(tmp_path, reverse=reverse)
    receipt = inputs["filter_receipt"] if reverse else inputs["dedup_receipt"]
    constraints = ["preserve_order", "preserve_original"]
    remaining = "Apply the remaining step using exact text identifiers."
    packet = create_rpe_handoff(
        {"structuredContent": receipt, "isError": False},
        source=inputs["source"],
        artifact=inputs["intermediate"],
        remaining=remaining,
        constraints=constraints,
    )
    parsed = json.loads(json.dumps(packet))
    constraints.clear()
    assert parsed == {
        "schema": "uaek.rpe-handoff/v1",
        "upstream_operation_id": receipt["operation_id"],
        "verified_step": {
            "capability": FILTER if reverse else DEDUP,
            "run_id": receipt["run_id"],
            "output_sha256": _sha(inputs["intermediate"].read_bytes()),
        },
        "remaining": remaining,
        "constraints": ["preserve_order", "preserve_original"],
    }
    assert packet == parsed


@pytest.mark.parametrize(
    "change", ["receipt", "input", "output", "approval", "published", "remaining", "constraints"]
)
def test_runtime_handoff_rejects_incomplete_evidence_or_intent(tmp_path, change):
    from src.workflow import create_rpe_handoff

    inputs = _case(tmp_path)
    receipt = inputs["dedup_receipt"]
    args = dict(
        source=inputs["source"], artifact=inputs["intermediate"], remaining="Filter", constraints=[]
    )
    if change == "receipt":
        del receipt["run"]
    elif change in ("input", "output"):
        args["source" if change == "input" else "artifact"].write_bytes(b"changed")
    elif change == "approval":
        receipt["confirmation_id"] = None
    elif change == "published":
        receipt["artifact"]["published"] = False
    elif change == "remaining":
        args["remaining"] = " "
    else:
        args["constraints"] = "preserve_order"
    with pytest.raises(ValueError):
        create_rpe_handoff(receipt, **args)


@pytest.mark.parametrize("fault", ["committed_before_backup", "after_backup", "uncommitted"])
def test_cold_backup_handoff_matrix_preserves_commit_boundary_and_rejects_changed_artifact(
    tmp_path,
    fault,
):
    """Real child death + cold files, using a recorded Host receipt (not a new model sample)."""
    import shutil
    import sqlite3
    import subprocess
    import sys

    from src.workflow.handoff import create_rpe_handoff
    from src.workflow.planner_response import validate_planner_response
    from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive

    inputs = _case(tmp_path)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps(inputs["dedup_receipt"]))
    database, backup = tmp_path / "live.sqlite", tmp_path / "snapshot.sqlite"
    writer = """
import json, sqlite3, sys
from pathlib import Path
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("CREATE TABLE runs (operation_id TEXT, receipt TEXT)")
db.commit()
db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
receipt = Path(sys.argv[2]).read_text()
operation_id = json.loads(receipt)["operation_id"]
db.execute("INSERT INTO runs VALUES (?, ?)", (operation_id, receipt))
if sys.argv[3] != "uncommitted":
    db.commit()
print("ready", flush=True)
sys.stdin.read()
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", writer, str(database), str(receipt), fault],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        if fault != "after_backup":
            process.kill()
            process.wait(timeout=5)
        manifest = archive_sqlite(database, backup)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        cold = tmp_path / "cold"
        cold.mkdir()
        relocated = cold / "snapshot.sqlite"
        shutil.copyfile(backup, relocated)
        assert verify_sqlite_archive(manifest, snapshot=relocated)["passed"]
        with sqlite3.connect(relocated.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
            rows = db.execute("SELECT operation_id, receipt FROM runs").fetchall()
        if fault == "uncommitted":
            assert rows == []
            return  # No committed receipt exists; no handoff or confirmation can be produced.
        assert len(rows) == 1 and rows[0][0] == inputs["dedup_receipt"]["operation_id"]
        saved = json.loads(rows[0][1])
        source, artifact = cold / "source.csv", cold / "intermediate.csv"
        shutil.copyfile(inputs["source"], source)
        shutil.copyfile(inputs["intermediate"], artifact)
        args = dict(
            source=source,
            artifact=artifact,
            remaining="Filter region APAC",
            constraints=["preserve_original"],
            remaining_after_next="",
        )
        packet = create_rpe_handoff(saved, **args)
        step = {
            "capability": FILTER,
            "options": {"column": "region", "operator": "equals", "value": "APAC"},
        }
        assert validate_planner_response(packet, {**step, "remaining": ""}, expected_step=step)
        artifact.write_bytes(b"substituted after crash")
        with pytest.raises(ValueError):
            create_rpe_handoff(saved, **args)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)


def test_workflow_handoff_cli_emits_only_packet_or_error(tmp_path):
    from src.cli import main

    inputs = _case(tmp_path)
    receipt_path = tmp_path / "show.json"
    receipt_path.write_text(json.dumps(inputs["dedup_receipt"]))
    remaining = "Filter region APAC"
    flags = [
        "workflow-handoff",
        "--receipt",
        str(receipt_path),
        "--source",
        str(inputs["source"]),
        "--artifact",
        str(inputs["intermediate"]),
        "--remaining",
        remaining,
        "--constraint",
        "preserve_order",
    ]
    cli = CliRunner()
    result = cli.invoke(main, flags)
    assert result.exit_code == 0, result.output
    packet = json.loads(result.stdout)
    assert packet["remaining"] == remaining
    assert packet["constraints"] == ["preserve_order"]
    assert "confirmation_id" not in result.stdout and str(tmp_path) not in result.stdout
    inputs["intermediate"].unlink()
    failed = cli.invoke(main, flags)
    assert failed.exit_code == 1
    assert not failed.stdout


@pytest.mark.parametrize(
    ("remaining_after_next", "terminal"), [("", True), ("Review the export", False)]
)
def test_handoff_carries_caller_declared_next_step_completion(
    tmp_path, remaining_after_next, terminal
):
    from src.workflow import create_rpe_handoff

    inputs = _case(tmp_path)
    packet = create_rpe_handoff(
        inputs["dedup_receipt"],
        source=inputs["source"],
        artifact=inputs["intermediate"],
        remaining="Filter region APAC",
        constraints=[],
        remaining_after_next=remaining_after_next,
    )
    assert packet["planning_contract"] == {
        "remaining_after_next": remaining_after_next,
        "terminal_after_next": terminal,
    }
    assert packet["remaining"] == "Filter region APAC"


@pytest.mark.parametrize("remaining_after_next", [" ", "\n", False, 0, [], {}])
def test_handoff_rejects_ambiguous_or_malformed_next_step_completion(
    tmp_path, remaining_after_next
):
    from src.workflow import create_rpe_handoff

    inputs = _case(tmp_path)
    with pytest.raises(ValueError, match="remaining_after_next"):
        create_rpe_handoff(
            inputs["dedup_receipt"],
            source=inputs["source"],
            artifact=inputs["intermediate"],
            remaining="Filter region APAC",
            constraints=[],
            remaining_after_next=remaining_after_next,
        )


@pytest.mark.parametrize("remaining_after_next", ["", "Review the export"])
def test_workflow_handoff_cli_exports_explicit_completion_contract(tmp_path, remaining_after_next):
    from src.cli import main

    inputs = _case(tmp_path)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps(inputs["dedup_receipt"]))
    result = CliRunner().invoke(
        main,
        [
            "workflow-handoff",
            "--receipt",
            str(receipt),
            "--source",
            str(inputs["source"]),
            "--artifact",
            str(inputs["intermediate"]),
            "--remaining",
            "Filter region APAC",
            "--remaining-after-next",
            remaining_after_next,
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["planning_contract"] == {
        "remaining_after_next": remaining_after_next,
        "terminal_after_next": remaining_after_next == "",
    }


JSON_SOURCE = b'  { "z" : [ 1.2300, -0, 9E+03, [] ], "escaped" : "\\u0061 /", "empty" : {} } '
JSON_MINIFIED = b'{"z":[1.2300,-0,9E+03,[]],"escaped":"\\u0061 /","empty":{}}\n'
JSON_PRETTY = (
    b'{\n  "z": [\n    1.2300,\n    -0,\n    9E+03,\n    []\n  ],\n'
    b'  "escaped": "\\u0061 /",\n  "empty": {}\n}\n'
)


@pytest.mark.parametrize(
    ("style", "expected"), [("minify", JSON_MINIFIED), ("pretty", JSON_PRETTY)]
)
def test_json_handoff_cli_keeps_original_tokens(tmp_path, style, expected):
    from src.cli import main
    from src.evidence import verify_rpe_step
    from src.evidence.rpe_csv import verify_rpe_csv_step

    source, artifact, path = (tmp_path / n for n in ("input.json", "output.json", "export.json"))
    source.write_bytes(JSON_SOURCE)
    artifact.write_bytes(expected)
    receipt = _receipt("json.normalize", source, artifact, style=style)
    path.write_text(json.dumps({"isError": False, "structuredContent": receipt}))
    result = CliRunner().invoke(
        main,
        [
            "workflow-handoff",
            "--receipt",
            str(path),
            "--source",
            str(source),
            "--artifact",
            str(artifact),
            "--remaining",
            "Prepare the review copy",
            "--constraint",
            "preserve_original",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["verified_step"] == {
        "capability": "json.normalize",
        "run_id": "run-json.normalize",
        "output_sha256": _sha(expected),
    }
    assert verify_rpe_step(path, source=source, artifact=artifact)["options"] == {"style": style}
    with pytest.raises(ValueError, match="CSV"):
        verify_rpe_csv_step(path, source=source, artifact=artifact)


@pytest.mark.parametrize(
    "issue",
    [
        "number_spelling",
        "escaped_string",
        "key_order",
        "wrong_style",
        "extra_lf",
        "host_check",
        "missing_host_check",
        "approved_style",
        "executor",
        "metrics",
        "root_type",
        "duplicate_member",
        "nonfinite",
        "unpaired_surrogate",
    ],
)
def test_json_handoff_rejects_even_hash_consistent_contradictions(tmp_path, issue):
    from src.workflow import create_rpe_handoff

    source, artifact = tmp_path / "input.json", tmp_path / "output.json"
    original, published = JSON_SOURCE, JSON_MINIFIED
    if issue == "number_spelling":
        published = published.replace(b"1.2300", b"1.23")
    elif issue == "escaped_string":
        published = published.replace(b"\\u0061", b"a")
    elif issue == "key_order":
        published = b'{"empty":{},' + published[1:].replace(b',"empty":{}', b"")
    elif issue == "wrong_style":
        published = JSON_PRETTY
    elif issue == "extra_lf":
        published += b"\n"
    elif issue == "duplicate_member":
        original = b'{"a":1,"\\u0061":2}'
        published = original + b"\n"
    elif issue == "nonfinite":
        original = b'{"a":NaN}'
        published = original + b"\n"
    elif issue == "unpaired_surrogate":
        original = b'{"a":"\\ud800"}'
        published = original + b"\n"
    source.write_bytes(original)
    artifact.write_bytes(published)
    receipt = _receipt("json.normalize", source, artifact)
    proof = receipt["run"]["verification"]
    if issue == "host_check":
        proof["checks"]["raw_tokens_preserved"] = False
    elif issue == "missing_host_check":
        del proof["checks"]["requested_style"]
    elif issue == "approved_style":
        receipt["proposal"]["machine_contract"]["execution"]["style"] = "pretty"
        _rehash_proposal(receipt)
    elif issue == "executor":
        receipt["artifact"]["actual_executor"]["plan_sha256"] = "0" * 64
    elif issue == "metrics":
        proof["output_bytes"] += 1
        receipt["artifact"]["output_bytes"] += 1
    elif issue == "root_type":
        proof["root_type"] = receipt["artifact"]["root_type"] = "array"
    with pytest.raises(ValueError):
        create_rpe_handoff(
            receipt, source=source, artifact=artifact, remaining="Review", constraints=[]
        )

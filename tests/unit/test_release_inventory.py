"""Release inventories bind current sources and both approved CSV steps."""

import copy
import csv
import hashlib
import importlib
import io
import json
from pathlib import Path

import pytest

from src.evidence.common import stable_digest
from src.evidence.rpe_csv import DEDUP, FILTER
from src.workflow.handoff_batch import (
    complete_rpe_handoff_batch_item,
    create_rpe_handoff_batch,
    prepare_rpe_handoff_batch_item,
)
from src.workflow.portable_handoff import export_rpe_handoff_bundle


def api():
    return importlib.import_module("src.workflow.release_inventory")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def csv_bytes(header, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerows([header, *rows])
    return stream.getvalue().encode()


@pytest.fixture
def collected(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text('{"fixture":"collector boundary"}\n')
    source = tmp_path / "declarations.txt"
    source.write_text("original declarations\n")
    definitions = [
        (
            "runtime-dependencies",
            ["project", "package", "scope", "requirement"],
            [
                ["alias", "alpha", "runtime", "alpha>=1"],
                ["alias", "alpha", "dev", "alpha>=0"],
                ["alias", "beta", "dev", "beta"],
            ],
            [
                {
                    "capability": DEDUP,
                    "options": {"key_columns": ["project", "package"], "keep": "first"},
                },
                {
                    "capability": FILTER,
                    "options": {"column": "scope", "operator": "equals", "value": "runtime"},
                },
            ],
        ),
        (
            "windows-regression-list",
            ["project", "test_path", "runner", "selection_expression"],
            [
                ["alias", "tests/test_one.py", "windows-latest", "one"],
                ["alias", "tests/test_one.py", "windows-latest", "two"],
                ["alias", "tests/test_one.py", "windows-latest", "one"],
                ["alias", "tests/test_linux.py", "ubuntu-latest", ""],
            ],
            [
                {
                    "capability": FILTER,
                    "options": {
                        "column": "runner",
                        "operator": "equals",
                        "value": "windows-latest",
                    },
                },
                {
                    "capability": DEDUP,
                    "options": {
                        "key_columns": ["project", "test_path", "selection_expression"],
                        "keep": "first",
                    },
                },
            ],
        ),
        (
            "review-closure",
            ["project", "case_id", "passed", "review_phase"],
            [
                ["alias", "still-open", "false", "latest"],
                ["alias", "resolved", "true", "latest"],
                ["alias", "still-open", "true", "older"],
            ],
            [
                {
                    "capability": DEDUP,
                    "options": {"key_columns": ["project", "case_id"], "keep": "first"},
                },
                {
                    "capability": FILTER,
                    "options": {"column": "passed", "operator": "equals", "value": "true"},
                },
            ],
        ),
    ]
    items = [
        {
            "item_id": name,
            "title": name + " title",
            "remaining": name + " next",
            "header": header,
            "rows": rows,
            "steps": steps,
        }
        for name, header, rows, steps in definitions
    ]

    def collect(path):
        assert path == config
        sources = [
            {
                "original_path": str(p),
                "sha256": sha(p.read_bytes()),
                "raw": p.read_bytes(),
                "role": role,
            }
            for p, role in [(config, "config"), (source, "declarations")]
        ]
        return {
            "schema": "uaek.release-inventory-data/v1",
            "sources": sources,
            "items": copy.deepcopy(items),
            "observations": {"fixture": True},
        }

    monkeypatch.setattr(api(), "_collect", collect)
    return config, source, items


def prepare(tmp_path, collected):
    return api().prepare_release_inventory(collected[0], tmp_path / "prepared")


def test_prepare_freezes_sources_and_unapproved_complete_requests(tmp_path, collected):
    result = prepare(tmp_path, collected)
    root = Path(result["prepared"])
    assert result["status"] == "prepared_unapproved"
    assert result["confirmation_required"] is True and result["approval_inherited"] is False
    assert root.stat().st_mode & 0o777 == 0o700
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert sha(Path(result["manifest"]).read_bytes()) == result["manifest_sha256"]
    assert manifest["prepared_root"] == str(root)
    for entry in manifest["sources"]:
        original = Path(entry["original_path"]).read_bytes()
        assert Path(entry["snapshot_path"]).read_bytes() == original
        assert "raw" not in entry
    item = result["items"][0]
    assert Path(item["source_csv"]).read_text() == (
        "project,package,scope,requirement\nalias,alpha,runtime,alpha>=1\n"
        "alias,alpha,dev,alpha>=0\nalias,beta,dev,beta\n"
    )
    request = json.loads(Path(item["first_request_path"]).read_text())
    assert request["draft"]["execution"] == {
        "key_columns": ["project", "package"],
        "keep": "first",
        "input_path": "source.csv",
        "output_path": "artifact.csv",
        "encoding": "utf-8",
        "delimiter": ",",
    }
    assert request["draft"]["constraints"] == ["preserve_original", "preserve_order"]
    assert set(request["draft"]["requirements"][0]["fields"]) == {
        "/capability",
        "/constraints",
        "/execution/key_columns",
        "/execution/keep",
        "/execution/input_path",
        "/execution/output_path",
        "/execution/encoding",
        "/execution/delimiter",
    }
    assert request["draft"]["unresolved"] == []
    assert not list(root.rglob("*.sqlite"))
    assert not list(root.rglob("*receipt*"))


def test_prepare_refuses_existing_destination_and_can_repeat_in_new_root(tmp_path, collected):
    result = prepare(tmp_path, collected)
    before = {str(p): p.read_bytes() for p in Path(result["prepared"]).rglob("*") if p.is_file()}
    with pytest.raises(FileExistsError):
        prepare(tmp_path, collected)
    again = api().prepare_release_inventory(collected[0], tmp_path / "new-prepared")
    assert again["status"] == "prepared_unapproved"
    assert all(Path(p).read_bytes() == raw for p, raw in before.items())


def test_prepare_removes_only_own_partial_root_on_write_failure(tmp_path, collected, monkeypatch):
    write = Path.write_bytes

    def fail(path, raw):
        if path.name == "first-request.json":
            raise OSError("injected publication failure")
        return write(path, raw)

    monkeypatch.setattr(Path, "write_bytes", fail)
    with pytest.raises(OSError, match="injected"):
        prepare(tmp_path, collected)
    assert not (tmp_path / "prepared").exists()
    assert collected[1].read_text() == "original declarations\n"


@pytest.mark.parametrize("change", ["source", "snapshot", "request", "csv", "manifest", "trusted"])
def test_verify_refuses_mutated_preparation_before_batch_or_publication(
    tmp_path,
    collected,
    change,
):
    result = prepare(tmp_path, collected)
    manifest_path = Path(result["manifest"])
    manifest = json.loads(manifest_path.read_text())
    trusted = result["manifest_sha256"]
    if change == "source":
        collected[1].write_text("changed declarations")
    elif change == "snapshot":
        Path(manifest["sources"][1]["snapshot_path"]).write_text("changed snapshot")
    elif change == "request":
        Path(result["items"][0]["first_request_path"]).write_text("{}")
    elif change == "csv":
        Path(result["items"][0]["source_csv"]).write_text("changed CSV")
    elif change == "manifest":
        manifest["prepared_root"] = str(tmp_path)
        manifest_path.write_text(json.dumps(manifest))
    else:
        trusted = "0" * 64
    with pytest.raises(ValueError):
        api().verify_release_inventory(
            Path(result["prepared"]),
            batch=tmp_path / "not-a-batch",
            destination=tmp_path / "delivered",
            trusted_manifest_sha256=trusted,
        )
    assert not (tmp_path / "delivered").exists()


def receipt(request, workspace, source, target, identity, *, approved_constraints=None):
    """A complete consistent trusted-export fixture, never a verifier replacement."""
    draft = copy.deepcopy(request["draft"])
    cap = draft["capability"]
    options = {
        k: v for k, v in draft["execution"].items() if k not in ("input_path", "output_path")
    }
    if cap == DEDUP:
        options["sheet"] = None
    constraints = draft["constraints"] if approved_constraints is None else approved_constraints
    plan = {
        "capability": cap,
        "contract_version": 1,
        "constraints": constraints,
        "input_format": "csv",
        "input_path": str(source),
        "output_path": str(target),
        "input_sha256": sha(source.read_bytes()),
    }
    plan.update(options if cap == DEDUP else {"options_json": json.dumps(options)})
    digest = stable_digest(plan)
    artifact = {
        "published": True,
        "path": str(target),
        "input_sha256": plan["input_sha256"],
        "sha256": sha(target.read_bytes()),
        "plan_sha256": digest,
    }
    proposal = {
        "schema_version": "rpe.proposal/v1",
        "draft": draft,
        "input_sha256": plan["input_sha256"],
        "machine_contract": {
            "capability": cap,
            "contract_version": 1,
            "constraints": constraints,
            "execution": {**options, "input_path": str(source), "output_path": str(target)},
        },
    }
    proposal_id = stable_digest(proposal)
    proposal.update(proposal_id=proposal_id, proposal_sha256=proposal_id)
    confirmation, run_id = sha(identity.encode()), "run-" + identity
    return {
        "operation_id": "op-" + identity,
        "status": "succeeded",
        "draft": draft,
        "host_context": {"workspace": str(workspace)},
        "proposal_id": proposal_id,
        "digest": proposal_id,
        "confirmation_id": confirmation,
        "run_id": run_id,
        "event_id": "review-" + confirmation,
        "proposal": proposal,
        "artifact": artifact,
        "execution_result": {
            "confirmation_id": confirmation,
            "proposal_id": proposal_id,
            "run_id": run_id,
            "status": "succeeded",
        },
        "run": {
            "run_id": run_id,
            "event_id": "review-" + confirmation,
            "status": "succeeded",
            "verification_ok": 1,
            "artifact": artifact,
            "steps": [
                {"stage": "plan", "evidence": {"plan": plan, "plan_sha256": digest}},
                {"stage": "complete", "evidence": artifact},
            ],
            "verification": {
                "passed": True,
                "plan_sha256": digest,
                "input_sha256": plan["input_sha256"],
                "output_sha256": artifact["sha256"],
            },
        },
    }


def batch_for(tmp_path, prepared, items, *, bad=None, complete=True):
    middle = [items[0]["rows"][::2], items[1]["rows"][:3], items[2]["rows"][:2]]
    final = [items[0]["rows"][:1], items[1]["rows"][:2], items[2]["rows"][1:2]]
    entries = []
    for index, (item, data) in enumerate(zip(prepared["items"], items, strict=True)):
        root = tmp_path / ("upstream-" + item["item_id"])
        root.mkdir()
        source, artifact = root / "source.csv", root / "artifact.csv"
        source.write_bytes(Path(item["source_csv"]).read_bytes())
        request = json.loads(Path(item["first_request_path"]).read_text())
        if index == 0 and bad == "draft":
            request["draft"]["requirements"][0]["text"] = "unrelated first task"
        if index == 0 and bad == "semantics":
            middle[index] = data["rows"]
            final[index] = data["rows"][:1]
        artifact.write_bytes(csv_bytes(data["header"], middle[index]))
        upstream = root / "receipt.json"
        constraints = None
        if index == 0 and bad == "canonical_constraints":
            constraints = ["preserve_order", "preserve_original"]
        elif index == 0 and bad == "duplicate_constraints":
            constraints = ["preserve_original", "preserve_order", "preserve_order"]
        view = receipt(
            request,
            root,
            source,
            artifact,
            "source-" + str(index),
            approved_constraints=constraints,
        )
        if index == 0 and bad == "missing_context":
            view.pop("host_context")
        upstream.write_text(json.dumps(view))
        bundle = root / "bundle.zip"
        exported = export_rpe_handoff_bundle(
            bundle,
            receipt=upstream,
            source=source,
            artifact=artifact,
            remaining=item["remaining"],
            constraints=["preserve_original", "preserve_order"],
            remaining_after_next="",
            expected_step=Path(item["expected_step_path"]),
            response=Path(item["response_path"]),
        )
        entries.append(
            {"item_id": item["item_id"], "bundle": bundle, "trusted_sha256": exported["sha256"]}
        )
    batch = tmp_path / "batch"
    create_rpe_handoff_batch(batch, entries)
    if complete:
        for index, entry in enumerate(entries):
            fresh = prepare_rpe_handoff_batch_item(batch, entry["item_id"])["prepared"]
            root = Path(fresh["workspace"])
            output = root / fresh["request"]["draft"]["execution"]["output_path"]
            output.write_bytes(csv_bytes(items[index]["header"], final[index]))
            exported = root / "fresh-receipt.json"
            exported.write_text(
                json.dumps(
                    receipt(
                        fresh["request"], root, root / "artifact.csv", output, "fresh-" + str(index)
                    )
                )
            )
            result = complete_rpe_handoff_batch_item(batch, entry["item_id"], receipt=exported)
            assert result["status"] == "completed", result
    return batch


def test_verify_publishes_bound_inventories_and_reports_latest_false_as_unresolved(
    tmp_path,
    collected,
):
    prepared = prepare(tmp_path, collected)
    batch = batch_for(tmp_path, prepared, collected[2])
    output = tmp_path / "delivery"
    result = api().verify_release_inventory(
        Path(prepared["prepared"]),
        batch=batch,
        destination=output,
        trusted_manifest_sha256=prepared["manifest_sha256"],
    )
    assert result["status"] == "verified_inventory" and result["release_approval"] is False
    assert result["observations"]["latest_review_total"] == 2
    assert result["observations"]["latest_review_passed"] == 1
    assert result["observations"]["latest_review_unresolved"] == 1
    assert result["observations"]["unique_test_files"] == 1
    assert result["observations"]["selection_records"] == 2
    assert [i["final_rows"] for i in result["items"]] == [1, 2, 1]
    assert (output / "runtime-dependencies.csv").read_bytes() == (
        b"project,package,scope,requirement\nalias,alpha,runtime,alpha>=1\n"
    )
    assert json.loads((output / "inventory.json").read_text()) == result
    before = {p: p.read_bytes() for p in output.iterdir()}
    with pytest.raises(FileExistsError):
        api().verify_release_inventory(
            Path(prepared["prepared"]),
            batch=batch,
            destination=output,
            trusted_manifest_sha256=prepared["manifest_sha256"],
        )
    assert all(p.read_bytes() == raw for p, raw in before.items())


@pytest.mark.parametrize(
    "bad", ["draft", "semantics", "pending", "missing_context", "duplicate_constraints"]
)
def test_verify_rejects_unrelated_first_draft_wrong_first_semantics_or_pending(
    tmp_path,
    collected,
    bad,
):
    prepared = prepare(tmp_path, collected)
    batch = batch_for(tmp_path, prepared, collected[2], bad=bad, complete=bad != "pending")
    with pytest.raises(ValueError):
        api().verify_release_inventory(
            Path(prepared["prepared"]),
            batch=batch,
            destination=tmp_path / "delivery",
            trusted_manifest_sha256=prepared["manifest_sha256"],
        )
    assert not (tmp_path / "delivery").exists()


def test_verify_accepts_host_canonical_constraint_order_while_binding_exact_saved_draft(
    tmp_path,
    collected,
):
    prepared = prepare(tmp_path, collected)
    batch = batch_for(tmp_path, prepared, collected[2], bad="canonical_constraints")
    result = api().verify_release_inventory(
        Path(prepared["prepared"]),
        batch=batch,
        destination=tmp_path / "delivery",
        trusted_manifest_sha256=prepared["manifest_sha256"],
    )
    assert result["status"] == "verified_inventory"
    assert [item["final_rows"] for item in result["items"]] == [1, 2, 1]


def test_prepare_uses_actual_collector_and_preserves_current_aliased_source_bytes(tmp_path):
    from tests.unit.test_release_inventory_sources import fixture

    config, _ = fixture(tmp_path)
    result = api().prepare_release_inventory(config, tmp_path / "prepared")
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert [item["row_count"] for item in result["items"]] == [4, 2, 3]
    assert manifest["observations"]["latest_review_unresolved"] == 1
    source_paths = {source["original_path"] for source in manifest["sources"]}
    assert str(tmp_path / "checkout/tests/test_orbit.py") in source_paths
    assert manifest["sources"][0]["original_path"] == str(config)
    requirements = Path(result["items"][0]["source_csv"]).read_text()
    assert "Orbit_Core>=2,<3" in requirements and "Orbit_Core<3,>=2" in requirements


@pytest.mark.parametrize("change", ["config", "wheel", "referenced_test"])
def test_actual_source_change_refuses_old_preparation_without_publishing(tmp_path, change):
    from tests.unit.test_release_inventory_sources import fixture

    config, document = fixture(tmp_path)
    result = api().prepare_release_inventory(config, tmp_path / "prepared")
    if change == "config":
        config.write_text(json.dumps(document, indent=2))
    elif change == "wheel":
        wheel = tmp_path / document["projects"][0]["wheel"]
        wheel.write_bytes(wheel.read_bytes() + b"changed ZIP trailing bytes")
    else:
        (tmp_path / "checkout/tests/test_orbit.py").write_text("def test_changed(): pass\n")
    with pytest.raises(ValueError):
        api().verify_release_inventory(
            Path(result["prepared"]),
            batch=tmp_path / "not-a-batch",
            destination=tmp_path / "delivery",
            trusted_manifest_sha256=result["manifest_sha256"],
        )
    assert not (tmp_path / "delivery").exists()


def test_prepare_rejects_symlink_destination_parent_without_creating_root(tmp_path, collected):
    parent = tmp_path / "parent"
    parent.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(parent, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        api().prepare_release_inventory(collected[0], alias / "prepared")
    assert list(parent.iterdir()) == []

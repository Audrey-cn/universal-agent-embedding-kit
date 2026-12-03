"""Prepare unapproved release tasks and verify their completed evidence."""

import csv
import hashlib
import io
import os
import re
import shutil
from pathlib import Path

from src.evidence.rpe_csv import DEDUP, FILTER, _table, verify_rpe_step
from src.workflow import portable_handoff as files
from src.workflow.handoff_batch import inspect_rpe_handoff_batch

_SCHEMA = "uaek.release-inventory-prepared/v1"
_ITEMS = {"runtime-dependencies", "windows-regression-list", "review-closure"}
_CONSTRAINTS = ["preserve_original", "preserve_order"]
_MAX_SOURCE = 32 * 1024 * 1024
_MAX_MANIFEST = 4 * 1024 * 1024


def _collect(config: Path) -> dict:
    from src.workflow.release_inventory_sources import collect_release_inventory

    return collect_release_inventory(config)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _destination(path: Path) -> Path:
    if not isinstance(path, Path):
        raise TypeError("destination must be a pathlib.Path")
    absolute = Path(os.path.abspath(path))
    parent = files._plain_path(absolute.parent, directory=True)
    result = parent / absolute.name
    if result.exists() or result.is_symlink():
        raise FileExistsError(f"destination already exists: {result}")
    return result


def _csv(header: list, rows: list) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerows([header, *rows])
    raw = stream.getvalue().encode("utf-8")
    if len(raw) > files._LIMITS["source.csv"]:
        raise ValueError("inventory CSV exceeds the portable handoff size limit")
    return raw


def _request(item: dict) -> dict:
    first = item["steps"][0]
    execution = {
        **first["options"],
        "input_path": "source.csv",
        "output_path": "artifact.csv",
        "encoding": "utf-8",
        "delimiter": ",",
    }
    return {
        "raw": item["title"],
        "draft": {
            "capability": first["capability"],
            "constraints": list(_CONSTRAINTS),
            "execution": execution,
            "requirements": [
                {
                    "text": item["title"],
                    "quote": None,
                    "fields": [
                        "/capability",
                        "/constraints",
                        *["/execution/" + k for k in execution],
                    ],
                }
            ],
            "unresolved": [],
        },
    }


def _layout(data: dict, root: Path) -> tuple[dict, dict[Path, bytes]]:
    """Derive canonical metadata and bytes from the collector, without writing."""
    if data["schema"] != "uaek.release-inventory-data/v1":
        raise ValueError("unsupported release inventory collector schema")
    if len(data["items"]) != 3 or {i["item_id"] for i in data["items"]} != _ITEMS:
        raise ValueError("release inventory requires the three declared task types")
    payload, sources, items = {}, [], []
    for index, entry in enumerate(data["sources"]):
        snapshot = root / "sources" / f"{index:04d}.bin"
        raw = entry["raw"]
        if _sha(raw) != entry["sha256"]:
            raise ValueError("collector source digest mismatch")
        payload[snapshot] = raw
        sources.append(
            {
                "original_path": entry["original_path"],
                "role": entry["role"],
                "snapshot_path": str(snapshot),
                "sha256": _sha(raw),
                "size_bytes": len(raw),
            }
        )
    if not sources:
        raise ValueError("release inventory requires the original config source")
    for item in data["items"]:
        name = item["item_id"]
        source = root / "inputs" / (name + ".csv")
        task = root / "tasks" / name
        request, expected, response = (
            task / filename
            for filename in ("first-request.json", "expected-step.json", "response.json")
        )
        raw = _csv(item["header"], item["rows"])
        payload[source] = raw
        payload[request] = files._json_bytes(_request(item))
        payload[expected] = files._json_bytes(item["steps"][1])
        payload[response] = files._json_bytes({**item["steps"][1], "remaining": ""})
        if any(len(payload[p]) > files.MAX_JSON_BYTES for p in (request, expected, response)):
            raise ValueError("inventory request exceeds the portable handoff size limit")
        items.append(
            {k: v for k, v in item.items() if k != "rows"}
            | {
                "source_csv": str(source),
                "source_csv_sha256": _sha(raw),
                "row_count": len(item["rows"]),
                "first_request_path": str(request),
                "expected_step_path": str(expected),
                "response_path": str(response),
            }
        )
    manifest = {
        "schema": _SCHEMA,
        "prepared_root": str(root),
        "sources": sources,
        "observations": data["observations"],
        "items": items,
    }
    if len(files._json_bytes(manifest)) > _MAX_MANIFEST:
        raise ValueError("inventory manifest exceeds size limit")
    return manifest, payload


def _check_originals(manifest: dict) -> None:
    for source in manifest["sources"]:
        raw = files._read(Path(source["original_path"]), _MAX_SOURCE)
        if len(raw) != source["size_bytes"] or _sha(raw) != source["sha256"]:
            raise ValueError("original source changed; prepare into a new destination")


def _publish(root: Path, payload: dict[Path, bytes], last: Path, raw: bytes) -> None:
    """Create only an absent destination; remove only this call's partial root."""
    root.mkdir(mode=0o700)
    identity = root.stat()
    try:
        for path, content in [*payload.items(), (last, raw)]:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            files._write(path, content)
        for directory in sorted({p.parent for p in payload} | {root}, key=lambda p: -len(p.parts)):
            files._fsync_directory(directory)
        files._fsync_directory(root.parent)
    except BaseException:
        if root.exists() and os.path.samestat(root.lstat(), identity):
            shutil.rmtree(root)
        raise


def prepare_release_inventory(config: Path, destination: Path) -> dict:
    """Freeze explicitly configured inputs without invoking or approving a Host."""
    config = files._plain_path(config)
    root = _destination(destination)
    data = _collect(config)
    manifest, payload = _layout(data, root)
    if manifest["sources"][0]["original_path"] != str(config):
        raise ValueError("first source must be the original config")
    _check_originals(manifest)
    raw = files._json_bytes(manifest)
    path = root / "manifest.json"
    _publish(root, payload, path, raw)
    return {
        "status": "prepared_unapproved",
        "prepared": str(root),
        "manifest": str(path),
        "manifest_sha256": _sha(raw),
        "items": manifest["items"],
        "confirmation_required": True,
        "approval_inherited": False,
    }


def _preparation(root: Path, trusted: str) -> tuple[dict, dict]:
    if type(trusted) is not str or not re.fullmatch("[0-9a-f]{64}", trusted):
        raise ValueError("trusted_manifest_sha256 must be a lowercase SHA-256 digest")
    raw = files._read(root / "manifest.json", _MAX_MANIFEST)
    if _sha(raw) != trusted:
        raise ValueError("prepared manifest differs from trusted_manifest_sha256")
    manifest = files._object(raw)
    if manifest.get("schema") != _SCHEMA or manifest.get("prepared_root") != str(root):
        raise ValueError("prepared manifest schema or canonical root differs")
    try:
        config = files._plain_path(Path(manifest["sources"][0]["original_path"]))
        data = _collect(config)
        expected, payload = _layout(data, root)
        if manifest != expected:
            raise ValueError("sources or preparation changed; prepare into a new destination")
        for path, content in payload.items():
            if files._read(path, max(_MAX_SOURCE, len(content))) != content:
                raise ValueError("prepared source snapshot, CSV or request changed")
        _check_originals(manifest)
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("unusable prepared inventory manifest") from exc
    return manifest, data


def _apply(header: list[str], rows: list, step: dict) -> list:
    options = step["options"]
    if step["capability"] == FILTER:
        if options["operator"] != "equals":
            raise ValueError("unsupported inventory FILTER operator")
        index = header.index(options["column"])
        return [row for row in rows if row[index] == options["value"]]
    if step["capability"] != DEDUP or options["keep"] != "first":
        raise ValueError("unsupported inventory CSV step")
    indices = [header.index(column) for column in options["key_columns"]]
    seen, wanted = set(), []
    for row in rows:
        key = tuple(row[index] for index in indices)
        if key not in seen:
            seen.add(key)
            wanted.append(row)
    return wanted


def _read_json(path: Path) -> dict:
    return files._object(files._read(path, files.MAX_JSON_BYTES))


def _verified_item(item: dict, record: dict) -> tuple[dict, bytes, list, list]:
    fresh, completion = record["prepared"], record["completion"]
    workspace = files._plain_path(Path(fresh["workspace"]), directory=True)
    source, intermediate = workspace / "source.csv", workspace / "artifact.csv"
    original = files._read(Path(item["source_csv"]), files._LIMITS["source.csv"])
    if files._read(source, files._LIMITS["source.csv"]) != original:
        raise ValueError("batch source CSV differs from prepared inventory")
    if _read_json(workspace / "expected-step.json") != item["steps"][1] or _read_json(
        workspace / "response.json"
    ) != {**item["steps"][1], "remaining": ""}:
        raise ValueError("batch next step differs from prepared inventory")
    packet = _read_json(workspace / "packet.json")
    terminal = {"remaining_after_next": "", "terminal_after_next": True}
    if (
        packet["remaining"] != item["remaining"]
        or packet["constraints"] != _CONSTRAINTS
        or packet["planning_contract"] != terminal
    ):
        raise ValueError("batch next goal, constraints or terminal flag differs")
    receipt = files._object(files._read(workspace / "receipt.json", files._LIMITS["receipt.json"]))
    receipt = receipt.get("structuredContent", receipt)
    request = _read_json(Path(item["first_request_path"]))
    if receipt.get("draft") != request["draft"] or receipt["proposal"]["draft"] != request["draft"]:
        raise ValueError("upstream saved or approved draft differs from prepared first request")
    upstream = verify_rpe_step(workspace / "receipt.json", source=source, artifact=intermediate)
    expected_options = {**item["steps"][0]["options"], "encoding": "utf-8", "delimiter": ","}
    if upstream["capability"] == DEDUP:
        expected_options["sheet"] = None
    if (
        upstream["capability"] != item["steps"][0]["capability"]
        or upstream["options"] != expected_options
    ):
        raise ValueError("upstream executed options differ from prepared first step")
    approved = receipt["proposal"]["machine_contract"]
    constraints = approved["constraints"]
    # The Host canonicalizes machine-contract constraint order; the original
    # saved and approved drafts above must still match the prepared bytes exactly.
    if (
        type(constraints) is not list
        or len(constraints) != len(_CONSTRAINTS)
        or not all(type(value) is str for value in constraints)
        or set(constraints) != set(_CONSTRAINTS)
    ):
        raise ValueError("upstream approved constraints differ from prepared first step")
    # Paths in the upstream receipt remain inert; only their relationship to its
    # own workspace and approved relative draft is checked, never opened.
    context = receipt.get("host_context")
    if type(context) is not dict or type(context.get("workspace")) is not str:
        raise ValueError("upstream receipt requires its original Host workspace")
    old_workspace = Path(context["workspace"])
    if (
        not old_workspace.is_absolute()
        or upstream["input_path"] != str(old_workspace / "source.csv")
        or upstream["output_path"] != str(old_workspace / "artifact.csv")
    ):
        raise ValueError("upstream executed paths differ from the approved relative draft")
    header, rows = _table(original)
    middle = _apply(header, rows, item["steps"][0])
    middle_raw = files._read(intermediate, files._LIMITS["artifact.csv"])
    if _table(middle_raw) != (header, middle):
        raise ValueError("upstream artifact differs from independently recomputed first step")
    final = _apply(header, middle, item["steps"][1])
    output = Path(completion["output_path"])
    if output.parent != workspace:
        raise ValueError("final output is outside the canonical batch workspace")
    published = files._read(output, files._LIMITS["artifact.csv"])
    if _sha(published) != completion["output_sha256"] or _table(published) != (header, final):
        raise ValueError("final output differs from independently recomputed second step")
    result = {
        "item_id": item["item_id"],
        "input_rows": len(rows),
        "intermediate_rows": len(middle),
        "final_rows": len(final),
        "sha256": _sha(published),
        "upstream_operation_id": upstream["operation_id"],
        "upstream_run_id": upstream["run_id"],
        "fresh_operation_id": completion["operation_id"],
        "fresh_run_id": completion["run_id"],
    }
    return result, published, middle, final


def verify_release_inventory(
    prepared: Path,
    *,
    batch: Path,
    destination: Path,
    trusted_manifest_sha256: str,
) -> dict:
    """Verify a pinned preparation against a completed public batch."""
    root = files._plain_path(prepared, directory=True)
    destination = _destination(destination)
    manifest, _ = _preparation(root, trusted_manifest_sha256)
    state = inspect_rpe_handoff_batch(batch)
    records = state["items"]
    if (
        state["total"] != 3
        or not state["all_completed"]
        or len(records) != 3
        or {r["item_id"] for r in records} != _ITEMS
        or any(r["status"] != "completed" for r in records)
    ):
        raise ValueError("release inventory requires exactly the three completed batch items")
    records = {record["item_id"]: record for record in records}
    items, payload = [], {}
    observations = dict(manifest["observations"])
    for item in manifest["items"]:
        result, raw, middle, final = _verified_item(item, records[item["item_id"]])
        output = destination / (item["item_id"] + ".csv")
        result["output_path"] = str(output)
        items.append(result)
        payload[output] = raw
        header = item["header"]
        if item["item_id"] == "review-closure":
            passed = header.index("passed")
            count = sum(row[passed] == "true" for row in middle)
            observations.update(
                latest_review_total=len(middle),
                latest_review_passed=count,
                latest_review_unresolved=len(middle) - count,
            )
        elif item["item_id"] == "windows-regression-list":
            project, path = header.index("project"), header.index("test_path")
            observations.update(
                unique_test_files=len({(r[project], r[path]) for r in final}),
                selection_records=len(final),
            )
    # Recheck preparation immediately before publication, after all batch evidence.
    _preparation(root, trusted_manifest_sha256)
    result = {
        "status": "verified_inventory",
        "destination": str(destination),
        "items": items,
        "observations": observations,
        "release_approval": False,
        "prepared_manifest_sha256": trusted_manifest_sha256,
    }
    _publish(destination, payload, destination / "inventory.json", files._json_bytes(result))
    return result

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.evidence.common import stable_digest
from src.workflow import csv_binding_cache as cache
from src.workflow.csv_intent import bind_csv_intent_reply, build_csv_intent_request

COLUMNS = ["asset_ref", "state", "note"]
MODEL = {"provider": "test-provider", "model": "test-model", "version": "v1"}


def inputs(tmp_path, *, order="dedup_first", value="open"):
    request = build_csv_intent_request("Keep first asset_ref then state equals open", COLUMNS)
    parameters = {"key": "asset_ref", "region_column": "state", "region": value, "order": order}
    binding = bind_csv_intent_reply(json.dumps(parameters), COLUMNS, request=request)
    source = tmp_path / "source.csv"
    source.write_text("asset_ref,state,note\n0007,open,old\n7,closed,new\n")
    return request, binding, source


def store(tmp_path, request, binding, source):
    return cache.store_csv_binding(
        tmp_path / "cache",
        binding,
        request=request,
        columns=COLUMNS,
        model_key=MODEL,
        source=source,
    )


def lookup(tmp_path, request, source, *, model=MODEL, columns=COLUMNS):
    return cache.lookup_csv_binding(
        tmp_path / "cache", request=request, columns=columns, model_key=model, source=source
    )


def test_same_request_reuses_parameters_across_source_bytes_and_reads_new_digest(tmp_path):
    request, binding, source = inputs(tmp_path)
    saved = store(tmp_path, request, binding, source)
    assert saved["status"] == "stored"
    other = tmp_path / "next.csv"
    other.write_text("asset_ref,state,note\n0018,closed,next\n18,open,other\n")
    result = lookup(tmp_path, request, other)
    assert result["status"] == "hit" and result["binding"] == binding
    assert result["preflight"]["source_sha256"] == hashlib.sha256(other.read_bytes()).hexdigest()
    assert result["preflight"]["source_sha256"] != saved["preflight"]["source_sha256"]
    (entry,) = (tmp_path / "cache").glob("*.json")
    record = json.loads(entry.read_text())
    assert set(record) == {"schema", "key", "created_at", "parameters", "sha256"}
    assert record["parameters"] == binding["parameters"]
    assert request["user_prompt"] not in entry.read_text()
    assert "usage" not in record and "confirmation" not in record
    assert stat.S_IMODE(entry.stat().st_mode) == 0o600
    assert stat.S_IMODE(entry.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("field", ["provider", "model", "version"])
def test_explicit_model_identity_changes_miss(field, tmp_path):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    changed = lookup(tmp_path, request, source, model=dict(MODEL, **{field: "changed"}))
    assert changed["status"] == "miss"


def test_goal_columns_and_renderer_revision_changes_do_not_reuse(tmp_path, monkeypatch):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    changed = build_csv_intent_request("Filter before dedup instead", COLUMNS)
    assert lookup(tmp_path, changed, source)["status"] == "miss"
    with pytest.raises(ValueError):
        lookup(tmp_path, request, source, columns=COLUMNS[::-1])
    reordered = build_csv_intent_request(
        "Keep first asset_ref then state equals open",
        COLUMNS[::-1],
    )
    assert lookup(tmp_path, reordered, source, columns=COLUMNS[::-1])["status"] == "miss"
    monkeypatch.setattr(cache, "_RENDERER_REVISION", "new-renderer")
    assert lookup(tmp_path, request, source)["status"] == "miss"


@pytest.mark.parametrize(
    "order,rows,accepted",
    [
        ("dedup_first", ",closed,bad\n7,open,good\n", False),
        ("filter_first", ",closed,excluded\n7,open,good\n", True),
        ("filter_first", " ,open,bad\n7,closed,excluded\n", False),
    ],
)
def test_preflight_checks_only_rows_reaching_dedup(order, rows, accepted, tmp_path):
    request, binding, source = inputs(tmp_path, order=order)
    source.write_text("asset_ref,state,note\n" + rows)
    if accepted:
        assert cache.preflight_csv_intent_binding(binding, request, COLUMNS, source)["passed"]
    else:
        with pytest.raises(ValueError, match="key"):
            cache.preflight_csv_intent_binding(binding, request, COLUMNS, source)
        with pytest.raises(ValueError):
            store(tmp_path, request, binding, source)
        assert not list((tmp_path / "cache").glob("*.json"))


def test_empty_filter_value_is_literal_and_header_only_source_is_valid(tmp_path):
    request, binding, source = inputs(tmp_path, order="filter_first", value="")
    source.write_text("asset_ref,state,note\n,closed,excluded\n007,,kept\n")
    preflight = cache.preflight_csv_intent_binding(binding, request, COLUMNS, source)
    assert preflight["eligible_key_rows"] == 1
    source.write_text("asset_ref,state,note\n")
    assert cache.preflight_csv_intent_binding(binding, request, COLUMNS, source)["row_count"] == 0


def test_cache_hit_with_invalid_source_is_rejected_without_plan(tmp_path):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    source.write_text("asset_ref,state,note\n,open,bad\n")
    result = lookup(tmp_path, request, source)
    assert result["status"] == "rejected" and "binding" not in result
    source.write_text("state,asset_ref,note\nopen,7,changed\n")
    assert lookup(tmp_path, request, source)["status"] == "rejected"


def test_unbound_unsupported_or_forged_binding_is_never_stored(tmp_path):
    request, binding, source = inputs(tmp_path)
    unbound = bind_csv_intent_reply(json.dumps(binding["parameters"]), COLUMNS)
    unsupported = bind_csv_intent_reply("null", COLUMNS, request=request)
    for bad in (unbound, unsupported, dict(binding, plan=[])):
        with pytest.raises(ValueError):
            store(tmp_path, request, bad, source)
    assert not list((tmp_path / "cache").glob("*.json"))


@pytest.mark.parametrize(
    "defect",
    [
        "json",
        "key",
        "parameters",
        "null_parameters",
        "future",
        "expired",
        "huge_time",
    ],
)
def test_invalid_cache_entries_are_explicit_misses(defect, tmp_path):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    (entry,) = (tmp_path / "cache").glob("*.json")
    record = json.loads(entry.read_text())
    if defect == "json":
        entry.write_text("{")
    else:
        if defect == "key":
            record["key"] = "0" * 64
        elif defect == "parameters":
            record["parameters"]["key"] = "unknown"
        elif defect == "null_parameters":
            record["parameters"] = None
        elif defect == "future":
            record["created_at"] += 1000
        elif defect == "expired":
            record["created_at"] -= 90000
        else:
            record["created_at"] = 10**400
        record["sha256"] = stable_digest({k: v for k, v in record.items() if k != "sha256"})
        entry.write_text(json.dumps(record))
    result = lookup(tmp_path, request, source)
    assert result["status"] == "miss" and result["reason"] is not None


def test_shared_entry_or_directory_is_not_reused(tmp_path):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    (entry,) = (tmp_path / "cache").glob("*.json")
    entry.chmod(0o644)
    assert lookup(tmp_path, request, source)["status"] == "miss"
    entry.parent.chmod(0o755)
    with pytest.raises(ValueError):
        lookup(tmp_path, request, source)


def test_concurrent_stores_publish_complete_private_entries(tmp_path):
    request, binding, source = inputs(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: store(tmp_path, request, binding, source), range(2)))
    assert all(r["status"] == "stored" for r in results)
    assert lookup(tmp_path, request, source)["status"] == "hit"


@pytest.mark.parametrize(
    "model",
    [
        "model-without-provider-or-version",
        {"provider": "p", "model": "m"},
        {"provider": "p", "model": "m", "version": " "},
    ],
)
def test_explicit_model_provider_and_version_are_required(model, tmp_path):
    request, _, source = inputs(tmp_path)
    with pytest.raises(ValueError, match="model_key"):
        lookup(tmp_path, request, source, model=model)


def test_write_failure_keeps_current_preflight_without_inventing_usage(tmp_path, monkeypatch):
    request, binding, source = inputs(tmp_path)

    def failed_publish(*_args):
        raise PermissionError("controlled cache publication failure")

    monkeypatch.setattr(cache.os, "replace", failed_publish)
    result = store(tmp_path, request, binding, source)
    assert result["status"] == "not_stored" and result["reason"] == "write_error"
    assert result["binding"] == binding and result["preflight"]["passed"]
    assert result["usage"] is None and result["model_invoked"] is False
    assert not list((tmp_path / "cache").glob(".binding-*"))


def test_symlink_or_malformed_source_is_rejected(tmp_path):
    request, binding, source = inputs(tmp_path)
    linked = tmp_path / "linked.csv"
    linked.symlink_to(source)
    with pytest.raises((ValueError, OSError)):
        cache.preflight_csv_intent_binding(binding, request, COLUMNS, linked)
    linked_directory = tmp_path / "linked-dir"
    linked_directory.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        cache.preflight_csv_intent_binding(
            binding, request, COLUMNS, linked_directory / source.name
        )
    for content in ("asset_ref,state,note\n7,open\n", "asset_ref,state,state\n7,open,n\n"):
        source.write_text(content)
        with pytest.raises(ValueError):
            cache.preflight_csv_intent_binding(binding, request, COLUMNS, source)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO boundary")
@pytest.mark.parametrize("target", ["entry", "source"])
def test_fifo_entry_or_source_cannot_block(target, tmp_path):
    request, binding, source = inputs(tmp_path)
    store(tmp_path, request, binding, source)
    path = source if target == "source" else next((tmp_path / "cache").glob("*.json"))
    path.unlink()
    os.mkfifo(path, 0o600)
    program = (
        "from pathlib import Path; from src.workflow.csv_binding_cache import lookup_csv_binding\n"
        f"result=lookup_csv_binding(Path({str(tmp_path / 'cache')!r}), request={request!r}, "
        f"columns={COLUMNS!r}, model_key={MODEL!r}, source=Path({str(source)!r}))\n"
        "print(result['status'])"
    )
    run = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True, timeout=2
    )
    assert run.stdout.strip() == ("rejected" if target == "source" else "miss")

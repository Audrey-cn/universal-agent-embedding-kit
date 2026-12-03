from __future__ import annotations

import copy
import hashlib
import json
import os

import pytest

from src.evidence.common import stable_digest
from src.workflow import csv_binding_cache as cache
from src.workflow import csv_intent_flow as flow

COLUMNS = ["id", "state", "note"]
MODEL = {"provider": "fixture", "model": "local-only", "version": "1"}
GOAL = "Filter state equals open first, then keep the first id. Preserve full rows and order."
REPLY = '{"key":"id","region_column":"state","region":"open","order":"filter_first"}'


def prepare(tmp_path, *, text="id,state,note\n1,open,first\n2,closed,second\n", **kwargs):
    source = tmp_path / "source.csv"
    if not source.exists():
        source.write_text(text)
    return flow.prepare_csv_intent(
        kwargs.pop("goal", GOAL),
        kwargs.pop("columns", COLUMNS),
        model_key=kwargs.pop("model_key", MODEL),
        source=source,
        cache_dir=tmp_path / "cache",
        **kwargs,
    )


def complete(prepared, reply=REPLY, **kwargs):
    return flow.complete_csv_intent(
        prepared,
        reply,
        model_key=kwargs.pop("model_key", MODEL),
        request_sha256=kwargs.pop("request_sha256", prepared["request_sha256"]),
        **kwargs,
    )


def test_prepare_complete_reuses_on_new_source_with_fresh_preflight_and_no_approval(tmp_path):
    cold = prepare(tmp_path)
    assert cold["status"] == "needs_planning" and cold["planning_required"]
    assert cold["request"]["profile"] == "full" and cold["binding"] is None
    assert cold["preflight"]["row_count"] == 2
    ready = complete(cold["prepared"])
    assert ready["status"] == "ready" and ready["cache"]["status"] == "stored"
    assert ready["binding"]["request_bound"] is True
    assert ready["binding"]["parameters"] == {
        "key": "id",
        "region_column": "state",
        "region": "open",
        "order": "filter_first",
    }
    assert [s["capability"] for s in ready["binding"]["plan"]] == [
        "tabular.filter",
        "tabular.deduplicate",
    ]
    assert set(ready).isdisjoint({"usage", "model_invoked", "planner_usage", "confirmation_id"})
    assert ready["planning_receipt"] == "caller_owned_unverified"
    source = tmp_path / "source.csv"
    source.write_text("id,state,note\n0007,open,new\n")
    hot = prepare(tmp_path)
    assert hot["status"] == "ready" and hot["planning_required"] is False
    assert hot["prepared"] is None and hot["request"] is None
    assert hot["binding"] == ready["binding"]
    assert hot["preflight"]["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    record = json.loads(next((tmp_path / "cache").glob("*.json")).read_text())
    assert set(record) == {"schema", "key", "created_at", "parameters", "sha256"}
    assert GOAL not in json.dumps(record) and REPLY not in json.dumps(record)


@pytest.mark.parametrize(
    "text",
    [
        "state,id,note\nopen,1,n\n",
        "id,state,note\n1,open\n",
        "id,state,state\n1,open,n\n",
        "",
    ],
)
def test_bad_source_is_rejected_before_any_planning_request(text, tmp_path):
    result = prepare(tmp_path, text=text)
    assert result["status"] == "rejected" and result["planning_required"] is False
    assert result["request"] is result["prepared"] is result["binding"] is None
    assert not list((tmp_path / "cache").glob("*.json"))


def test_unknown_parameters_allow_blank_excluded_key_but_complete_checks_actual_plan(tmp_path):
    cold = prepare(tmp_path, text="id,state,note\n,closed,excluded\n7,open,kept\n")
    assert cold["status"] == "needs_planning"
    assert complete(cold["prepared"])["status"] == "ready"
    other = tmp_path / "other"
    other.mkdir()
    another = prepare(other, text="id,state,note\n,open,bad\n")
    rejected = complete(another["prepared"])
    assert rejected["status"] == "rejected" and rejected["binding"] is None
    assert not list((other / "cache").glob("*.json"))


def test_prepare_source_change_is_explicitly_refused_and_requires_new_prepare(tmp_path):
    cold = prepare(tmp_path)
    (tmp_path / "source.csv").write_text("id,state,note\n9,open,changed\n")
    rejected = complete(cold["prepared"])
    assert rejected["status"] == "rejected" and rejected["reason"] == "source_changed"
    assert rejected["binding"] is None and rejected["planning_required"] is False
    assert not list((tmp_path / "cache").glob("*.json"))
    assert complete(prepare(tmp_path)["prepared"])["status"] == "ready"


@pytest.mark.parametrize("field", ["provider", "model", "version"])
def test_complete_binds_actual_transport_model_identity(field, tmp_path):
    cold = prepare(tmp_path)
    with pytest.raises(ValueError, match="model"):
        complete(cold["prepared"], model_key=dict(MODEL, **{field: "changed"}))
    assert not list((tmp_path / "cache").glob("*.json"))


def test_complete_rejects_wrong_request_digest_and_injected_fake_receipt(tmp_path):
    cold = prepare(tmp_path)
    with pytest.raises(ValueError, match="request"):
        complete(cold["prepared"], request_sha256="0" * 64)
    with pytest.raises(ValueError):
        complete(
            cold["prepared"],
            json.dumps(
                {
                    "reply": json.loads(REPLY),
                    "request_sha256": cold["prepared"]["request_sha256"],
                    "usage": {"total_tokens": 0},
                    "approved": True,
                }
            ),
        )
    bad = dict(cold["prepared"], receipt={"usage": 0, "approved": True})
    with pytest.raises(ValueError, match="prepared"):
        complete(bad)


@pytest.mark.parametrize(
    "field",
    [
        "request",
        "columns",
        "model_key",
        "source",
        "cache_dir",
        "request_sha256",
        "cache_key",
        "source_preflight",
    ],
)
def test_modified_prepared_context_is_never_used(field, tmp_path):
    cold = prepare(tmp_path)
    bad = copy.deepcopy(cold["prepared"])
    bad[field] = None
    with pytest.raises(ValueError, match="prepared"):
        complete(bad)


def test_unsupported_reply_has_no_plan_or_cache_and_no_fabricated_receipt(tmp_path):
    result = complete(prepare(tmp_path)["prepared"], "null")
    assert result["status"] == "unsupported_or_ambiguous"
    assert result["binding"]["plan"] is None and result["cache"] is None
    assert "usage" not in result and "model_invoked" not in result
    assert not list((tmp_path / "cache").glob("*.json"))


@pytest.mark.parametrize("failure", ["publish", "directory"])
def test_cache_write_failure_keeps_valid_current_binding(failure, tmp_path, monkeypatch):
    cold = prepare(tmp_path)

    def fail(*_args, **_kwargs):
        raise PermissionError("controlled write failure")

    monkeypatch.setattr(
        cache.os if failure == "publish" else cache,
        "replace" if failure == "publish" else "_directory",
        fail,
    )
    result = complete(cold["prepared"])
    assert result["status"] == "ready" and result["cache"]["status"] == "not_stored"
    assert result["cache"]["reason"] == "write_error"
    assert result["binding"]["request_bound"] and result["preflight"]["passed"]
    assert "usage" not in result


@pytest.mark.parametrize("change", ["goal", "model", "columns", "expired", "revision"])
def test_prepare_invalidations_require_new_planning(change, tmp_path, monkeypatch):
    complete(prepare(tmp_path)["prepared"])
    kwargs = {}
    if change == "goal":
        kwargs["goal"] = GOAL + " Use the literal open value."
    elif change == "model":
        kwargs["model_key"] = dict(MODEL, version="2")
    elif change == "columns":
        kwargs["columns"] = ["state", "id", "note"]
        (tmp_path / "source.csv").write_text("state,id,note\nopen,1,n\n")
    elif change == "revision":
        monkeypatch.setattr(cache, "_RENDERER_REVISION", "changed")
    else:
        path = next((tmp_path / "cache").glob("*.json"))
        record = json.loads(path.read_text())
        record["created_at"] -= 90000
        record["sha256"] = stable_digest({k: v for k, v in record.items() if k != "sha256"})
        path.write_text(json.dumps(record))
    result = prepare(tmp_path, **kwargs)
    assert result["status"] == "needs_planning" and result["binding"] is None


def test_prepare_bounds_bytes_and_rejects_symlink_without_planning(tmp_path, monkeypatch):
    source = tmp_path / "source.csv"
    target = tmp_path / "target.csv"
    target.write_text("id,state,note\n1,open,n\n")
    source.symlink_to(target)
    assert prepare(tmp_path)["status"] == "rejected"
    source.unlink()
    source.write_bytes(b"id,state,note\n1,open,n\n")
    monkeypatch.setattr(cache, "MAX_CSV_BYTES", 10)
    assert prepare(tmp_path)["status"] == "rejected"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO boundary")
def test_prepare_fifo_source_is_rejected_before_planning(tmp_path):
    os.mkfifo(tmp_path / "source.csv", 0o600)
    assert prepare(tmp_path)["status"] == "rejected"


def test_source_changed_during_complete_store_is_not_published(tmp_path, monkeypatch):
    cold = prepare(tmp_path)
    original = cache.store_csv_binding

    def change_before_store(*args, **kwargs):
        (tmp_path / "source.csv").write_text("id,state,note\n9,open,changed\n")
        return original(*args, **kwargs)

    monkeypatch.setattr(cache, "store_csv_binding", change_before_store)
    result = complete(cold["prepared"])
    assert result["status"] == "rejected" and result["binding"] is None
    assert not list((tmp_path / "cache").glob("*.json"))


def test_prepare_does_not_issue_a_request_whose_prepared_metadata_cli_cannot_load(tmp_path):
    columns = [(str(i) + "x" * 970) for i in range(33)]
    (tmp_path / "source.csv").write_text(",".join(columns) + "\n")
    with pytest.raises(ValueError, match="prepared.*65536"):
        prepare(tmp_path, columns=columns, goal="g" * 4096)


def test_bad_key_on_cache_hit_rejects_without_falling_back_to_planning(tmp_path):
    complete(prepare(tmp_path)["prepared"])
    (tmp_path / "source.csv").write_text("id,state,note\n,open,bad\n")
    result = prepare(tmp_path)
    assert result["status"] == "rejected" and result["request"] is None
    assert result["binding"] is None and result["planning_required"] is False

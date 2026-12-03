import hashlib
import json

import pytest
from click.testing import CliRunner

from src.cli import main
from src.evidence import stable_digest, verify_csv_order_preview

HEADER = ["tenant", "id", "status", "note"]
SOURCE = (
    "tenant,id,status,note\r\n"
    "N,0041,hold,first\r\n"
    "N,7,ok,stable\r\n"
    'N,0041,ok,"later,\nline two"\r\n'
    "S,0041,ok,separate tenant\r\n"
    "N,0041,ok,other note\r\n"
    "N,7,ok,stable\r\n"
    "N,41,ok,separate ID\r\n"
)
A = ["N", "7", "ok", "stable"]
B = ["N", "0041", "ok", "later,\nline two"]
C = ["S", "0041", "ok", "separate tenant"]
D = ["N", "41", "ok", "separate ID"]


def branch(rows):
    return {
        "rows": rows,
        "row_count": len(rows),
        "rows_sha256": stable_digest({"header": HEADER, "rows": rows}),
    }


def evidence(tmp_path, source=SOURCE, left=None, right=None):
    path = tmp_path / "source.csv"
    raw = source.encode()
    path.write_bytes(raw)
    data = {
        "schema": "rpe.csv-order-preview/v1",
        "status": "preview_only",
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "key_columns": ["tenant", "id"],
        "filter_column": "status",
        "filter_value": "ok",
        "header": HEADER,
        "branches": {
            "dedup_then_filter": branch([A, C, D] if left is None else left),
            "filter_then_dedup": branch([A, B, C, D] if right is None else right),
        },
    }
    return data, dict(
        source=path, key_columns=["tenant", "id"], filter_column="status", filter_value="ok"
    )


def test_complete_records_and_clarification_identify_a_composite_key_and_input_position(tmp_path):
    preview, intent = evidence(tmp_path)
    result = verify_csv_order_preview(preview, **intent)
    assert result["evidence_valid"] and result["equivalent_for_this_input"] is False
    assert result["source_row_count"] == 7
    assert result["affected_keys"] == [{"tenant": "N", "id": "0041"}]
    assert result["differences"] == [
        {
            "key": {"tenant": "N", "id": "0041"},
            "first_source_record": {
                "source_data_row": 1,
                "record": dict(zip(HEADER, ["N", "0041", "hold", "first"])),
            },
            "dedup_then_filter": None,
            "filter_then_dedup": {
                "output_data_row": 2,
                "source_data_row": 3,
                "record": dict(zip(HEADER, B)),
            },
        }
    ]
    assert (
        "0041" in result["clarification_question"] and "第 3 条" in result["clarification_question"]
    )


@pytest.mark.parametrize(("body", "decision"), [("", None), ("N,0001,closed,no match\n", True)])
def test_distinguishes_empty_source_from_valid_empty_branch_files(tmp_path, body, decision):
    preview, intent = evidence(tmp_path, ",".join(HEADER) + "\n" + body, [], [])
    result = verify_csv_order_preview(preview, **intent)
    assert result["equivalent_for_this_input"] is decision
    assert result["clarification_question"] is None and result["affected_keys"] == []
    assert ("本批数据" if body else "只有表头") in result["conclusion"]


def test_empty_filter_value_is_exact_and_original_cell_whitespace_is_significant(tmp_path):
    row = ["N", "0041", "", "match"]
    preview, intent = evidence(
        tmp_path, ",".join(HEADER) + "\nN,0041, ,not empty\nN,0041,,match\n", [], [row]
    )
    preview["filter_value"] = intent["filter_value"] = ""
    assert verify_csv_order_preview(preview, **intent)["affected_keys"] == [
        {"tenant": "N", "id": "0041"}
    ]


def test_different_keys_are_reported_in_the_order_the_matching_records_appear(tmp_path):
    a = ["N", "01", "ok", "last"]
    b = ["N", "02", "ok", "earlier"]
    body = "N,01,closed,first\nN,02,closed,first\nN,02,ok,earlier\nN,01,ok,last\n"
    preview, intent = evidence(tmp_path, ",".join(HEADER) + "\n" + body, [], [b, a])
    result = verify_csv_order_preview(preview, **intent)
    assert [k["id"] for k in result["affected_keys"]] == ["02", "01"]
    assert [d["filter_then_dedup"]["source_data_row"] for d in result["differences"]] == [3, 4]


def test_source_size_cannot_exceed_the_preview_contract_limit(tmp_path):
    preview, intent = evidence(tmp_path, ",".join(HEADER) + "\nN,01,closed," + "z" * 65_536, [], [])
    with pytest.raises(ValueError, match="65536"):
        verify_csv_order_preview(preview, **intent)


@pytest.mark.parametrize(
    "invalid",
    [
        "source",
        "schema",
        "status",
        "header",
        "removed_branch",
        "extra_branch",
        "missing_rows",
        "forged_equivalence",
        "reordered",
        "extra_duplicate",
        "checksum",
        "row_count",
        "bool_count",
        "keys_changed",
        "predicate_changed",
        "value_changed",
        "empty_evidence",
    ],
)
def test_tampering_cannot_yield_an_equivalence_claim(tmp_path, invalid):
    preview, intent = evidence(tmp_path)
    right = preview["branches"]["filter_then_dedup"]
    if invalid == "source":
        intent["source"].write_bytes(b"edited")
    elif invalid in ("schema", "status"):
        preview[invalid] = "succeeded"
    elif invalid == "header":
        preview["header"] = HEADER[::-1]
    elif invalid == "removed_branch":
        del preview["branches"]["filter_then_dedup"]
    elif invalid == "extra_branch":
        preview["branches"]["other"] = right
    elif invalid == "missing_rows":
        del right["rows"]
    elif invalid == "forged_equivalence":
        preview["branches"]["filter_then_dedup"] = branch([A, C, D])
    elif invalid == "reordered":
        preview["branches"]["filter_then_dedup"] = branch([A, C, B, D])
    elif invalid == "extra_duplicate":
        preview["branches"]["dedup_then_filter"] = branch([A, C, D, D])
    elif invalid == "checksum":
        right["rows_sha256"] = "a" * 64
    elif invalid == "row_count":
        right["row_count"] += 1
    elif invalid == "bool_count":
        right["row_count"] = True
    elif invalid == "keys_changed":
        preview["key_columns"] = list(reversed(intent["key_columns"]))
    elif invalid == "predicate_changed":
        preview["filter_column"] = "note"
    elif invalid == "value_changed":
        preview["filter_value"] = "ignore"
        preview["branches"] = {key: branch([]) for key in preview["branches"]}
    elif invalid == "empty_evidence":
        preview.clear()
    with pytest.raises(ValueError):
        verify_csv_order_preview(preview, **intent)


@pytest.mark.parametrize(
    "source",
    [
        "tenant,id,status,note\nN, ,closed,x",
        "tenant,id,status,note\nN,1,x",
        "\ufefftenant,id,status,note\n",
        "tenant,id,status, \n",
        "tenant,id,status,id\n",
        "",
    ],
)
def test_out_of_contract_source_is_rejected(tmp_path, source):
    preview, intent = evidence(tmp_path, source, [], [])
    with pytest.raises(ValueError):
        verify_csv_order_preview(preview, **intent)


def test_cli_validates_supplied_intent_and_rejects_duplicate_preview_keys(tmp_path):
    preview, intent = evidence(tmp_path)
    path = tmp_path / "preview.json"
    path.write_text(json.dumps(preview))
    args = [
        "evidence",
        "csv-order-preview",
        "--source",
        str(intent["source"]),
        "--preview",
        str(path),
        "--key-column",
        "tenant",
        "--key",
        "id",
        "--filter-column",
        "status",
        "--filter-value",
        "ok",
    ]
    runner = CliRunner()
    result = runner.invoke(main, args)
    assert result.exit_code == 0 and json.loads(result.stdout)["equivalent_for_this_input"] is False
    path.write_text('{"schema":"bad",' + json.dumps(preview)[1:])
    result = runner.invoke(main, args)
    assert result.exit_code == 1 and not result.stdout and "duplicate" in result.stderr

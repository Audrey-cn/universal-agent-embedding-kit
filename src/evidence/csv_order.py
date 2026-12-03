"""Recompute two RPE preview orders from the caller's original CSV and declared intent."""

from __future__ import annotations

import csv
import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from src.evidence.common import JsonObjectSource, stable_digest
from src.evidence.rpe_csv import _host_view, _read_snapshot, _table

DEDUP_FIRST = "dedup_then_filter"
FILTER_FIRST = "filter_then_dedup"
MAX_SOURCE_BYTES = 65_536


def verify_csv_order_preview(
    preview: JsonObjectSource,
    *,
    source: Path,
    key_columns: Sequence[str],
    filter_column: str,
    filter_value: str,
) -> dict[str, Any]:
    """Validate both complete ordered branch outputs and explain this batch's choice."""
    if (
        not isinstance(key_columns, Sequence)
        or isinstance(key_columns, (bytes, str))
        or not key_columns
        or not all(isinstance(k, str) and k.strip() for k in key_columns)
        or len(set(key_columns)) != len(key_columns)
        or not isinstance(filter_column, str)
        or not filter_column.strip()
        or not isinstance(filter_value, str)
    ):
        raise ValueError(
            "supply distinct key column names, a filter column and an exact text value"
        )
    keys = list(key_columns)
    try:
        document = _host_view(preview)
        raw = _read_snapshot(Path(source), MAX_SOURCE_BYTES)
        if raw.startswith(b"\xef\xbb\xbf"):
            raise ValueError("expected a UTF-8 CSV without a byte order mark")
        header, rows = _table(raw)
    except (OSError, RecursionError, csv.Error) as exc:
        raise ValueError(f"unusable CSV preview evidence: {exc}") from exc
    source_sha = hashlib.sha256(raw).hexdigest()
    if (
        document.get("schema") != "rpe.csv-order-preview/v1"
        or document.get("status") != "preview_only"
    ):
        raise ValueError("expected a completed, read-only RPE CSV order preview")
    if document.get("source_sha256") != source_sha:
        raise ValueError("source SHA-256 differs from the supplied CSV")
    if not all(h.strip() for h in header) or document.get("header") != header:
        raise ValueError("preview header differs from the source or contains a blank column")
    if (
        document.get("key_columns") != keys
        or document.get("filter_column") != filter_column
        or document.get("filter_value") != filter_value
        or not set((*keys, filter_column)).issubset(header)
    ):
        raise ValueError("preview parameters differ from the requested columns or filter value")
    columns = [header.index(k) for k in keys]
    predicate = header.index(filter_column)
    first: dict[tuple[str, ...], int] = {}
    matching: dict[tuple[str, ...], int] = {}
    for index, row in enumerate(rows):
        key = tuple(row[i] for i in columns)
        if not all(value.strip() for value in key):
            raise ValueError(f"blank key in source data row {index + 1}")
        first.setdefault(key, index)
        if row[predicate] == filter_value:
            matching.setdefault(key, index)

    # Both maps retain source order. Indices also distinguish identical physical records.
    positions = {
        DEDUP_FIRST: [i for i in first.values() if rows[i][predicate] == filter_value],
        FILTER_FIRST: list(matching.values()),
    }
    branches = document.get("branches")
    if not isinstance(branches, dict) or branches.keys() != positions.keys():
        raise ValueError("both complete preview branches are required")
    summaries = {}
    for name, indices in positions.items():
        branch = branches[name]
        expected = [list(rows[i]) for i in indices]
        checksum = stable_digest({"header": header, "rows": expected})
        if (
            not isinstance(branch, dict)
            or type(branch.get("row_count")) is not int
            or branch["row_count"] != len(indices)
            or branch.get("rows") != expected
            or branch.get("rows_sha256") != checksum
        ):
            raise ValueError(
                f"{name}: row count, ordered records or rows_sha256 differs from source"
            )
        summaries[name] = {"row_count": len(indices), "rows_sha256": checksum}

    # If the first row matches, it is also the first matching row. A later match
    # contributes one record only in the filter-first branch.
    differences: list[dict[str, Any]] = []
    for rank, (key, matched_index) in enumerate(matching.items(), 1):
        original_index = first[key]
        if original_index == matched_index:
            continue
        differences.append(
            {
                "key": dict(zip(keys, key)),
                "first_source_record": {
                    "source_data_row": original_index + 1,
                    "record": dict(zip(header, rows[original_index])),
                },
                DEDUP_FIRST: None,
                FILTER_FIRST: {
                    "output_data_row": rank,
                    "source_data_row": matched_index + 1,
                    "record": dict(zip(header, rows[matched_index])),
                },
            }
        )
    question = None
    if differences:
        example = differences[0]
        group = "、".join(f"「{k}」为“{v}”" for k, v in example["key"].items())
        first_value = example["first_source_record"]["record"][filter_column]
        row_number = example[FILTER_FIRST]["source_data_row"]
        question = (
            f"是先保留每组的第一条记录，再判断「{filter_column}」是否等于“{filter_value}”，"
            f"还是先筛出符合条件的记录，再保留每组的第一条？例如{group}的这组，"
            f"首条记录的「{filter_column}」是“{first_value}”。前一种选法会略过这组，"
            f"后一种会保留原表第 {row_number} 条数据。"
        )
        conclusion = "两种顺序在本批数据上产生不同记录。"
    elif rows:
        conclusion = "两种顺序在本批数据上产生相同的完整记录及行序。"
    else:
        conclusion = "原表只有表头，没有数据行可供判断。"
    return {
        "schema": "uaek.csv-order-comparison/v1",
        "evidence_valid": True,
        "source_sha256": source_sha,
        "source_row_count": len(rows),
        "header": header,
        "key_columns": keys,
        "filter_column": filter_column,
        "filter_value": filter_value,
        "branches": summaries,
        "equivalent_for_this_input": not differences if rows else None,
        "affected_keys": [d["key"] for d in differences],
        "differences": differences,
        "conclusion": conclusion,
        "clarification_question": question,
    }

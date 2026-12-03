"""Bind explicit business parameters to a bounded two-step CSV template."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.evidence.common import stable_digest
from src.evidence.rpe_csv import DEDUP, FILTER

_PARAMETERS = {"key", "region_column", "region", "order"}
_MAX_METADATA_BYTES = 65_536


def _template() -> dict[str, Any]:
    steps = [
        {"capability": DEDUP, "options": {"key_columns": ["$key"], "keep": "first"}},
        {
            "capability": FILTER,
            "options": {"column": "$region_column", "operator": "equals", "value": "$region"},
        },
    ]
    return {"dedup_first": steps, "filter_first": list(reversed(steps))}


def render_csv_template(
    template: dict[str, Any], parameters: dict[str, str], columns: list[str]
) -> dict[str, Any]:
    """Return a plan after structural checks, without Host qualification or execution."""
    if type(template) is not dict or template != _template():
        raise ValueError("expected the bounded dedup_first and filter_first CSV templates")
    if (
        type(parameters) is not dict
        or set(parameters) != _PARAMETERS
        or any(type(value) is not str for value in parameters.values())
        or parameters["order"] not in ("dedup_first", "filter_first")
    ):
        raise ValueError("expected exactly key, region_column, region and order string parameters")
    if (
        type(columns) is not list
        or not columns
        or any(type(column) is not str or not column.strip() for column in columns)
        or len(columns) != len(set(columns))
    ):
        raise ValueError("columns must be a nonempty list of unique nonempty strings")
    if parameters["key"] not in columns or parameters["region_column"] not in columns:
        raise ValueError("parameter column names must match the supplied columns exactly")
    steps = [
        {"capability": DEDUP, "options": {"key_columns": [parameters["key"]], "keep": "first"}},
        {
            "capability": FILTER,
            "options": {
                "column": parameters["region_column"],
                "operator": "equals",
                "value": parameters["region"],
            },
        },
    ]
    return {
        "schema": "uaek.csv-template-plan/v1",
        "template_sha256": stable_digest(template),
        "parameters_sha256": stable_digest(parameters),
        "columns_sha256": stable_digest(columns),
        "plan": steps if parameters["order"] == "dedup_first" else list(reversed(steps)),
    }


def load_csv_template_metadata(path: Path) -> Any:
    """Read one bounded UTF-8 JSON metadata value with unique object fields."""
    with path.open("rb") as stream:
        raw = stream.read(_MAX_METADATA_BYTES + 1)
    if len(raw) > _MAX_METADATA_BYTES:
        raise ValueError("CSV template metadata exceeds 65536 bytes")

    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate CSV template metadata field")
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid CSV template metadata JSON") from exc

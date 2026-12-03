"""Check a real planner draft against caller intent before requesting Host approval.

This is bounded contract matching, not natural-language task interpretation or
execution authorization. The trusted caller must supply the reviewed next step.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.evidence.common import JsonObjectSource
from src.evidence.rpe_csv import DEDUP, FILTER
from src.evidence.rpe_json import NORMALIZE

_MAX_BYTES = 65_536
_PACKET_FIELDS = {
    "schema",
    "upstream_operation_id",
    "verified_step",
    "remaining",
    "constraints",
    "planning_contract",
}


def _object(source: JsonObjectSource) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate planner metadata field")
        return result

    try:
        if isinstance(source, Mapping):
            raw = json.dumps(dict(source), ensure_ascii=False, allow_nan=False).encode("utf-8")
        else:
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(Path(source), flags), "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError("planner metadata must be a regular file")
                raw = stream.read(_MAX_BYTES + 1)
                after = os.fstat(stream.fileno())
                if (
                    before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise ValueError("planner metadata changed while reading")
        if len(raw) > _MAX_BYTES:
            raise ValueError("planner metadata exceeds 65536 bytes")
        result = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid {value}")),
        )
    except (TypeError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid planner metadata JSON") from exc
    if type(result) is not dict:
        raise ValueError("planner metadata must be an object")
    return result


def _nonblank(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _step(value: dict[str, Any]) -> None:
    if set(value) != {"capability", "options"} or type(value["options"]) is not dict:
        raise ValueError("next step must contain exactly capability and options")
    capability, options = value["capability"], value["options"]
    if capability == DEDUP:
        keys = options.get("key_columns")
        valid = (
            set(options) == {"key_columns", "keep"}
            and type(keys) is list
            and bool(keys)
            and all(_nonblank(k) for k in keys)
            and len(set(keys)) == len(keys)
            and options.get("keep") == "first"
        )
    elif capability == FILTER:
        valid = (
            set(options) == {"column", "operator", "value"}
            and _nonblank(options.get("column"))
            and options.get("operator") == "equals"
            and type(options.get("value")) is str
        )
    elif capability == NORMALIZE:
        valid = set(options) == {"style"} and options["style"] in ("pretty", "minify")
    else:
        raise ValueError("unsupported planner capability")
    if not valid:
        raise ValueError("invalid bounded planner options")


def validate_planner_response(
    packet: JsonObjectSource,
    response: JsonObjectSource,
    *,
    expected_step: JsonObjectSource,
) -> dict[str, Any]:
    """Return the checked three-field draft, or raise before any confirmation.

    Legacy packets remain usable through the old handoff API but are refused by
    this explicit gate until the caller declares ``planning_contract``. Exact
    remaining text is required: semantic equivalence is deliberately not guessed.
    No files are executed, written, confirmed, or approved by this function.
    """
    handoff, draft, expected = _object(packet), _object(response), _object(expected_step)
    if set(handoff) != _PACKET_FIELDS or handoff["schema"] != "uaek.rpe-handoff/v1":
        raise ValueError("explicit uaek.rpe-handoff/v1 planning_contract is required")
    if not _nonblank(handoff["upstream_operation_id"]) or not _nonblank(handoff["remaining"]):
        raise ValueError("handoff operation and remaining goal must be nonempty")
    constraints = handoff["constraints"]
    if type(constraints) is not list or not all(_nonblank(c) for c in constraints):
        raise ValueError("handoff constraints must be a list of nonempty strings")
    upstream = handoff["verified_step"]
    if (
        type(upstream) is not dict
        or set(upstream) != {"capability", "run_id", "output_sha256"}
        or upstream["capability"] not in (DEDUP, FILTER, NORMALIZE)
        or not _nonblank(upstream["run_id"])
        or type(upstream["output_sha256"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", upstream["output_sha256"])
    ):
        raise ValueError("invalid verified upstream metadata")
    contract = handoff["planning_contract"]
    if type(contract) is not dict or set(contract) != {
        "remaining_after_next",
        "terminal_after_next",
    }:
        raise ValueError("invalid planning_contract fields")
    remaining = contract["remaining_after_next"]
    if type(remaining) is not str or (remaining != "" and not remaining.strip()):
        raise ValueError("remaining_after_next must be empty or nonblank text")
    if type(contract["terminal_after_next"]) is not bool or contract["terminal_after_next"] != (
        remaining == ""
    ):
        raise ValueError("terminal_after_next conflicts with remaining_after_next")
    _step(expected)
    if set(draft) != {"capability", "options", "remaining"}:
        raise ValueError("planner response must contain exactly capability, options and remaining")
    _step({k: draft[k] for k in ("capability", "options")})
    if type(draft["remaining"]) is not str or draft["remaining"] != remaining:
        raise ValueError("planner remaining contradicts the explicit planning_contract")
    if {k: draft[k] for k in ("capability", "options")} != expected:
        raise ValueError("planner step differs from the reviewed next step")
    return draft

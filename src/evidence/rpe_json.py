"""Verify a direct RPE json.normalize/v1 receipt and its lossless output bytes."""

from __future__ import annotations

import json
import re
from typing import Any, NoReturn

NORMALIZE = "json.normalize"
MAX_JSON_INPUT_BYTES = 1024 * 1024
MAX_JSON_OUTPUT_BYTES = 16 * 1024 * 1024
_CHECKS = {
    "request_bound",
    "source_unchanged",
    "strict_json",
    "root_type_preserved",
    "raw_tokens_preserved",
    "requested_style",
}
_PLAN_FIELDS = {
    "capability",
    "contract_version",
    "executor_id",
    "executor_revision",
    "verifier_revision",
    "input_path",
    "output_path",
    "input_format",
    "input_sha256",
    "style",
    "constraints",
    "goal",
    "source_ref",
    "session_id",
}
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON member")
    return obj


def _reject_constant(token: str) -> NoReturn:
    raise ValueError(f"invalid JSON constant {token}")


def check_json_receipt(plan: dict, proof: dict, artifact: dict) -> None:
    if (
        set(plan) != _PLAN_FIELDS
        or plan["input_format"] != "json"
        or artifact["format"] != "json"
        or plan["style"] not in ("pretty", "minify")
        or plan["executor_id"] != "builtin/json-normalize"
        or not all(
            re.fullmatch("[0-9a-f]{64}", plan[field])
            for field in ("executor_revision", "verifier_revision")
        )
    ):
        raise ValueError("unsupported json.normalize plan or artifact format")
    actual = artifact["actual_executor"]
    if (
        actual["executor_id"] != plan["executor_id"]
        or actual["plan_sha256"] != proof["plan_sha256"]
        or not re.fullmatch("[0-9a-f]{64}", actual["code_sha256"])
        or actual["kind"] not in ("builtin", "candidate")
        or (actual["kind"] == "builtin" and actual["code_sha256"] != plan["executor_revision"])
    ):
        raise ValueError("JSON publication refers to a different executor or plan")
    constraints = plan["constraints"]
    if (
        not isinstance(constraints, list)
        or not all(c in ("preserve_original", "preserve_order") for c in constraints)
        or sorted(set(constraints)) != constraints
    ):
        raise ValueError("invalid json.normalize plan constraints")
    checks = proof["checks"]
    if (
        not isinstance(checks, dict)
        or not _CHECKS.issubset(checks)
        or not all(passed is True for passed in checks.values())
    ):
        raise ValueError("missing or failed JSON verification checks")
    for field in ("input_bytes", "output_bytes", "root_type"):
        if proof[field] != artifact[field] or type(proof[field]) is not type(artifact[field]):
            raise ValueError("JSON artifact metrics differ from the verification report")


def check_json_normalization(source: bytes, artifact: bytes, style: str, metrics: dict) -> None:
    if any(
        type(metrics[key]) is not int or metrics[key] != len(raw)
        for key, raw in (("input_bytes", source), ("output_bytes", artifact))
    ):
        raise ValueError("JSON byte counts differ from the supplied files")

    # Decode for grammar, then keep each original token's spelling. Re-serializing a
    # Python object would change valid escapes, member order or numeric spellings.
    decoder = json.JSONDecoder(
        parse_int=str,
        parse_float=str,
        parse_constant=_reject_constant,
        object_pairs_hook=_unique_members,
    )
    text = source.decode("utf-8")
    decoder.decode(text)
    token_start = text.lstrip(" \t\r\n")[:1]
    root = {
        "{": "object",
        "[": "array",
        '"': "string",
        "t": "boolean",
        "f": "boolean",
        "n": "null",
    }.get(token_start, "number")
    if metrics["root_type"] != root:
        raise ValueError("JSON root type differs from the source")

    previous = ""
    index = depth = offset = count = 0
    while index < len(text):
        char = text[index]
        if char in " \r\n\t":
            index += 1
            continue
        start = index
        if char in "[]{},:":
            index += 1
        else:
            value, index = decoder.raw_decode(text, start)
            if char == '"' and _SURROGATE.search(value):
                raise ValueError("unpaired surrogate in JSON string")
        token = text[start:index]
        count += 1
        if count > 100_000 or (char in "-0123456789" and len(token) > 256):
            raise ValueError("JSON source exceeds the supported token budget")
        closing = token in ("}", "]")
        if closing:
            depth -= 1
        gap = ""
        if style == "pretty":
            if previous == ":":
                gap = " "
            elif previous in ("{", "[", ",") or closing:
                if not (closing and previous in ("{", "[")):
                    gap = "\n" + "  " * depth
        expected = (gap + token).encode()
        if not artifact.startswith(expected, offset):
            raise ValueError("JSON artifact differs from the approved lossless normalization")
        offset += len(expected)
        if token in ("{", "["):
            depth += 1
            if depth > 64:
                raise ValueError("JSON nesting exceeds the supported depth")
        previous = token
    if artifact[offset:] != b"\n":
        raise ValueError("JSON artifact must end in exactly one line feed")

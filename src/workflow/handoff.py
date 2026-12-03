"""Runtime handoff for fresh planning sessions after a verified RPE operation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.evidence.common import JsonObjectSource
from src.evidence.rpe_csv import verify_rpe_step


def create_rpe_handoff(
    receipt: JsonObjectSource,
    *,
    source: Path,
    artifact: Path,
    remaining: str,
    constraints: list[str] | tuple[str, ...],
    remaining_after_next: str | None = None,
) -> dict[str, Any]:
    """Project verified evidence and caller intent without inferring task completion.

    ``remaining_after_next`` optionally declares the planner's remaining goal after
    its next step. Exactly ``""`` means terminal; nonempty text means more work.
    ``None`` leaves the original packet unchanged. This declares intent only and
    does not validate or execute a planner's response. Call the explicit
    ``planner_response.validate_planner_response`` gate with a reviewed next step
    to check the actual draft before asking the Host for confirmation.
    """
    if not isinstance(remaining, str) or not remaining.strip():
        raise ValueError("remaining must give the next session a nonempty goal")
    if not isinstance(constraints, (list, tuple)) or not all(
        isinstance(value, str) and value.strip() for value in constraints
    ):
        raise ValueError("constraints must be an ordered list of nonempty strings")
    if remaining_after_next is not None and (
        not isinstance(remaining_after_next, str)
        or (remaining_after_next != "" and not remaining_after_next.strip())
    ):
        raise ValueError("remaining_after_next must be empty or nonblank text, or None")

    step = verify_rpe_step(receipt, source=source, artifact=artifact)
    packet = {
        "schema": "uaek.rpe-handoff/v1",
        "upstream_operation_id": step["operation_id"],
        "verified_step": {
            "capability": step["capability"],
            "run_id": step["run_id"],
            "output_sha256": step["output_sha256"],
        },
        "remaining": remaining,
        "constraints": list(constraints),
    }
    if remaining_after_next is not None:
        packet["planning_contract"] = {
            "remaining_after_next": remaining_after_next,
            "terminal_after_next": remaining_after_next == "",
        }
    return packet

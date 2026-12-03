"""Thin Click adapters for machine-readable UAEK evidence contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from src.evidence.baseline import (
    CURRENT_GRADER_VERSION,
    current_task_set_digest,
    validate_external_baseline,
)
from src.evidence.campaign import (
    aggregate_campaign,
    run_campaign,
    validate_campaign_manifest,
)
from src.evidence.cost import aggregate_cost_evidence, validate_cost_ledger
from src.evidence.csv_order import verify_csv_order_preview
from src.evidence.handoff import aggregate_handoffs
from src.evidence.recipe_cost import aggregate_recipe_payback
from src.evidence.rpe_csv import verify_customer_workflow
from src.evidence.session import aggregate_session_evidence, validate_session_artifact


@click.group()
def evidence() -> None:
    """Validate and aggregate UAEK 0.3 evidence artifacts."""


@evidence.command("handoff")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--minimal", multiple=True, help="Assign a recorded attempt ID to minimal context.")
@click.option("--full", multiple=True, help="Assign a recorded attempt ID to full history.")
def handoff(source: Path, minimal: tuple[str, ...], full: tuple[str, ...]) -> None:
    """Summarize recorded two-session trials, stage input tokens, and resumed work."""
    try:
        result = aggregate_handoffs(source, minimal=minimal, full=full)
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(result, "-")


@evidence.command("csv-order-preview")
@click.option("--source", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--preview", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--key-column", "--key", "key_columns", multiple=True, required=True)
@click.option("--filter-column", required=True)
@click.option("--filter-value", required=True, help="Exact text to retain; may be empty.")
def csv_order_preview(**options: Any) -> None:
    """Check both RPE preview branches and explain how the order affects this CSV."""
    try:
        result = verify_csv_order_preview(**options)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(result, "-")


@evidence.command("rpe-csv")
@click.option("--workflow-id", required=True)
@click.option("--source", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--intermediate", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--artifact", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--dedup-receipt", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--filter-receipt", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--key", required=True, help="Exact customer identifier column.")
@click.option("--region-column", required=True)
@click.option("--region", required=True, help="Exact region to retain after deduplication.")
def rpe_csv(**options: Any) -> None:
    """Verify a trusted Host export against the original keep-first, then filter goal.

    Supply an RPE show_task JSON for each operation. Paths inside receipts identify
    the original chain; the three explicit file arguments can be relocated copies.
    The JSON report is printed to stdout. Verification is offline and read-only.
    """
    result = verify_customer_workflow(**options)
    _emit(result, "-")
    if not result["passed"]:
        raise click.exceptions.Exit(1)


@evidence.group("campaign")
def campaign_group() -> None:
    """Manage multi-sample capability campaigns."""


@campaign_group.command("validate")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def campaign_validate(source: str, output: str) -> None:
    """Validate a campaign manifest without executing providers."""

    result = validate_campaign_manifest(source)
    _emit(result, output)
    if not result["valid"]:
        raise click.exceptions.Exit(1)


@campaign_group.command("aggregate")
@click.argument("artifacts", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def campaign_aggregate(artifacts: tuple[str, ...], output: str) -> None:
    """Aggregate campaign artifacts by provider and backend family."""

    _emit(aggregate_campaign(artifacts), output)


@campaign_group.command("run")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, help="Resolve samples without invoking providers.")
@click.option("--resume", is_flag=True, help="Reuse valid matching sample artifacts.")
@click.option("--output", "-o", type=click.Path(), default="-")
def campaign_run(source: str, dry_run: bool, resume: bool, output: str) -> None:
    """Run or resolve every sample in a campaign manifest."""

    _emit(run_campaign(source, dry_run=dry_run, resume=resume), output)


@evidence.group("cost")
def cost_group() -> None:
    """Manage separated warm, mixed, and cold cost evidence."""


@cost_group.command("validate")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def cost_validate(source: str, output: str) -> None:
    result = validate_cost_ledger(source)
    _emit(result, output)
    if not result["valid"]:
        raise click.exceptions.Exit(1)


@cost_group.command("aggregate")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def cost_aggregate(source: str, output: str) -> None:
    _emit(aggregate_cost_evidence(source), output)


@cost_group.command("recipe-payback")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def recipe_payback(source: Path) -> None:
    """Compare a reusable recipe with ad hoc plans on paired tasks."""
    try:
        result = aggregate_recipe_payback(source)
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(result, "-")


@evidence.group("session")
def session_group() -> None:
    """Manage deterministic and live session evidence."""


@session_group.command("validate")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def session_validate(source: str, output: str) -> None:
    result = validate_session_artifact(source)
    _emit(result, output)
    if not result["valid"]:
        raise click.exceptions.Exit(1)


@session_group.command("aggregate")
@click.argument("artifacts", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def session_aggregate(artifacts: tuple[str, ...], output: str) -> None:
    _emit(aggregate_session_evidence(artifacts), output)


@evidence.group("baseline")
def baseline_group() -> None:
    """Manage comparable external baseline evidence."""


@baseline_group.command("validate")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", "-o", type=click.Path(), default="-")
def baseline_validate(source: str, output: str) -> None:
    result = validate_external_baseline(
        source,
        expected_task_digest=current_task_set_digest(),
        expected_grader_version=CURRENT_GRADER_VERSION,
    )
    _emit(result, output)
    if result["status"] in {"invalid", "incompatible"}:
        raise click.exceptions.Exit(1)


def _emit(payload: dict[str, Any], output: str) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if output == "-":
        click.echo(serialized, nl=False)
        return
    output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(serialized, encoding="utf-8")

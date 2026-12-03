# Task cost evidence

`src.evidence.task_cost` joins costs to a business-delivery denominator. It complements
the existing cache-cohort cost evidence and paired recipe ledger; neither older schema
is changed. The API accepts a mapping, JSON filename or `Path`:

```python
from src.evidence.task_cost import aggregate_task_cost, validate_task_cost_ledger

validation = validate_task_cost_ledger("task-cost.json")
summary = aggregate_task_cost("task-cost.json")  # Raises ValueError on invalid evidence.
```

A minimal ledger:

```json
{
  "schema": "uaek.task-cost-ledger/v1",
  "tasks": [
    {"task_id": "invoice", "cohort": "cold", "arm": "recipe", "outcome": "accepted"}
  ],
  "attempts": [
    {
      "attempt_id": "invoice-1",
      "task_id": "invoice",
      "cohort": "cold",
      "arm": "recipe",
      "status": "completed",
      "phase": "execution",
      "parent_attempt_id": null,
      "cost_scope": "exclusive",
      "usage": {
        "input_tokens": 10,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "output_tokens": 2
      },
      "model_calls": 1,
      "elapsed_ns": 1000000,
      "human_seconds": null,
      "measured_cost": null,
      "currency": null
    }
  ]
}
```

Task identity is `(cohort, arm, task_id)`, allowing the same input task in two arms.
Cohorts are `cold`, `mixed` or `warm`; arms are caller-defined nonblank names. Task
outcomes are `accepted`, `failed`, `refused`, `timeout` or `cancelled`. `accepted`
declares that the business result passed independent acceptance; it does not mean
that merely generating a model response succeeded. The ledger validates structure,
not the underlying files or truth of an acceptance declaration. Every accepted task
must have a completed attempt, including any final recovery or local delivery step.

Attempt IDs are globally unique in one ledger. Status must be `completed`, `failed`,
`refused`, `timeout` or `cancelled`; in-progress observations cannot silently enter
a final comparison. Give each work item a nonblank `phase`, such as `setup`,
`planning`, `execution`, `verification`, `maintenance` or `recovery`. Record original
failed attempts alongside recovery, rather than replacing them. Shared setup or
maintenance is charged once at its recorded task; allocate it explicitly before
comparing individual tasks. Group totals include it once.

## Unknown values

All four usage fields, `model_calls`, `elapsed_ns`, `human_seconds` and
`measured_cost` can be null. Omitted cost fields are also unknown, never inferred
to be zero. Counts and nanoseconds must be nonnegative integers; human seconds
and measured money must be finite nonnegative numbers. Model calls equal to zero
do not automatically populate unknown usage fields with zeros. A caller may record
explicit zero usage only when its measurement establishes that no model was invoked.
Each numeric observation is bounded by `2**63 - 1`, including human seconds and
measured money. Larger observations are rejected in validation, so accepted inputs
remain in the supported finite summary range. Group sums can exceed this per-row
limit; counters retain integer sums and per-delivery values remain finite.

Each `groups` entry preserves its cohort and arm. `metrics[field]` reports:

- `observed`: the sum of available charged observations, a lower bound when incomplete.
- `total`: null if any charged observation is missing.
- `unknown_observations`: the number of charged attempts missing this field.
- `per_accepted_task`: complete total divided by unique accepted tasks; null when
  incomplete or when no task was accepted. Failed task costs remain in the numerator.

`observed_usage_total` adds ordinary input, cache read, cache creation and output
once each. `usage_total` and `usage_per_accepted_task` remain null unless all four
fields are complete. Prompt totals and reasoning details are not added again.
This count is not a billing amount. Known money requires an explicit `currency`;
mixed currencies in one cohort/arm are rejected. Missing invoices and human effort
remain unknown, so this summary does not establish lifetime or monetary payback.

## Nested work

`cost_scope` applies to all costs on the row. Use `exclusive` only for the parent's
own work; descendant rows are charged separately. Use `inclusive` only when the
parent's observations already include the descendants, and add
`"covers_attempt_ids": ["child", "grandchild"]` containing **every** descendant
ID exactly once. Aggregation charges that parent and excludes its descendants
from cost sums, while retaining their terminal status and phase counts for audit.
Coverage is an explicit caller declaration, not an inferred relation or independently
attested provider accounting. Cycles, foreign task/arm/cohort parents, unknown
parents and incomplete coverage declarations are rejected.

Known inclusive parent costs must also be at least the known, nonduplicated
descendant lower bound. Additive resources include all exclusive child work and
count an inclusive child once; unknown children still contribute any known costs
below them to this consistency check. For `elapsed_ns`, only the maximum known
child window is required, because child wall intervals may overlap. Decimal money
observations are compared without binary float summation noise. Contradictions
are rejected rather than reporting a smaller complete parent total.

An inclusive parent with missing costs still has unknown totals; excluded child
values do not fill in its partial observation. `charged_attempt_ids` and
`included_in_parent_attempt_ids` make this conservative choice inspectable.
For parallel children, a parent's wall duration differs from the sum of child
durations; callers must define their intended measurement and use consistent scope.

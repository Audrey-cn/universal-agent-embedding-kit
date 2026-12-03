# Paired workflow recipe costs

Use `uaek evidence cost recipe-payback LEDGER.json` to summarize measured setup and repeated workflow costs in monotonic elapsed nanoseconds. Define tasks, arm order, inputs, expected business outputs and charging rules before observing the results. Run both arms on the same task. The recipe arm can bind a retained workflow template; the ad hoc arm composes the plan for that task. The CLI reads the recorded ledger offline.

The `uaek.recipe-payback-ledger/v1` object carries `unit` equal to `elapsed_ns`, a SHA-256 protocol digest, `unmeasured` costs, both `setup` observations and ordered `pairs`. Name the arms `recipe` and `ad_hoc`. Each pair includes a unique task ID, arm order, the SHA-256 of the input, business intent and canonical business reference for each arm. Accepted outputs must carry the matching canonical output hash. The producer is responsible for verifying the actual artifacts and recording all attempts.

Setup stages cover exploration, registration, execution, acceptance, maintenance and rollback. Repeated tasks record planning, execution, acceptance, maintenance and rollback. Each stage carries its status and either the measured integer `elapsed_ns` or a null value with a reason. Use `not_triggered` when the stage never ran. Use `unknown` when its cost is unavailable. Keep failed attempts and their observed costs. Model receipts can carry separate ordinary input, cache read, cache write and output token counts. Missing counters have their own observation counts.

Cumulative savings equal ad hoc time minus recipe time after charging setup once. A nonnegative cumulative difference recovers a positive incremental setup investment for these observed tasks. The summary gives both the first observed crossing and the terminal difference because a later repair or rollback can reverse earlier savings. A failed pair or unknown required cost makes the paired payback conclusion inconclusive. Elapsed seconds, model tokens, currency and historical authoring effort require separate evidence. The existing `cost validate` and `cost aggregate` commands handle token-priced session cohorts separately.

## Bind explicit CSV parameters locally

`uaek workflow-render-csv --template template.json --parameters parameters.json --columns columns.json` validates a bounded two-step template and returns `uaek.csv-template-plan/v1`. The result includes the plan and canonical SHA-256 digests of the template, parameters and columns. The caller supplies the business parameters and operation order. RPE Host reviews and confirms each execution separately.

The template contains the two qualified order variants used by the paired trials.

```json
{
  "dedup_first": [
    {"capability": "tabular.deduplicate", "options": {"key_columns": ["$key"], "keep": "first"}},
    {"capability": "tabular.filter", "options": {"column": "$region_column", "operator": "equals", "value": "$region"}}
  ],
  "filter_first": [
    {"capability": "tabular.filter", "options": {"column": "$region_column", "operator": "equals", "value": "$region"}},
    {"capability": "tabular.deduplicate", "options": {"key_columns": ["$key"], "keep": "first"}}
  ]
}
```

`parameters.json` carries exactly `key`, `region_column`, `region` and `order` as strings. For example, use `{"key":"customer_id","region_column":"region","region":"APAC","order":"filter_first"}` with `columns.json` equal to `["customer_id","region"]`. Column names match exactly, including meaningful whitespace. Blank or duplicate column names are rejected. An empty comparison value is supported, and literal values such as `0007,$key` are preserved. Each input is a UTF-8 JSON file of at most 65,536 bytes with unique object fields. The Python API is `src.workflow.render_csv_template(template, parameters, columns)`.

For a verified local planning path that never invokes a model, a ledger can carry `usage` equal to `{"status":"not_invoked","model_call_count":0,"basis":"verified local template binding"}`. The counter must be the integer zero and the basis must be nonempty. The sentinel carries those three fields. Token counters continue to describe actual model receipts. The aggregate adds `no_model_call_observations` when such observations occur, and historical ledger summaries retain their existing shape.

When column names change, measure the time to detect the stale binding, supply a new mapping and verify a fresh output. Add that time to the affected pair's maintenance stage. For example, if cumulative savings were 10 seconds before a schema change, and the next pair saved 4 seconds in planning and took 6 seconds to repair, the cumulative saving becomes 8 seconds when the other stages take equal time. Preserve earlier observations so the ledger shows when the investment first paid back and whether the latest total still covers it.

Record the start of each timing interval. A timer started after semantic extraction covers binding and subsequent stages. To measure the entire workflow, start before extraction and include setup, failed attempts, repairs and acceptance in the matched comparison.

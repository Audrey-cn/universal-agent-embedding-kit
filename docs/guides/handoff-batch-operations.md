# Observe a real batch

Use the existing [batch CLI](handoff-batch.md) for real work and keep a caller-side
record of each item. The ledger verifies preparation and completion; the caller
retains the Host identity while execution is in flight.

For the recurring engineering inventories, [release-inventory prepare and verify](release-inventory.md)
replace the dated pilot's input/summary scripts with configured current sources.

Before starting a Host, persist item ID, workspace, database, owner and request SHA.
Immediately after start returns, persist the operation ID and current proposal digest.
Compare the exact draft and pinned input SHA before acquiring the current confirmation.
Persist the confirmation ID, run ID and receipt path as each becomes known. A lost start
response needs investigation in the existing Host; do not automatically start again.
Successful execution is followed by complete using the same trusted receipt.

```json
{
  "item_id": "runtime-dependencies",
  "state": "started",
  "workspace": "/work/batch/items/runtime-dependencies/uaek-rpe-...",
  "database": "/work/batch/items/runtime-dependencies/uaek-rpe-.../fresh-host.sqlite",
  "owner": "current-owner",
  "operation_id": "returned-current-operation",
  "request_sha256": "caller-recorded-sha",
  "receipt_path": null
}
```

Record every command's start/end, exit code, stage, item ID and evidence path.
Keep command durations and whole batch elapsed time separate when running concurrently.
Classify events as normal, natural, planned_pause, injected_control or expected_rejection.
Starting a new CLI process normally is not an interruption. A scripted exit and a known
bad-input test remain controls, not natural failure observations.

| Measurement | Recording rule |
| --- | --- |
| Delivery | Original provenance, registered expected result, verified receipt and actual downstream consumption. |
| Natural interruption | Unplanned exit, timeout, response loss or environment incident; record affected item and diagnosis. |
| Recovery success | Only count actual interruption opportunities; if zero, use null. |
| Preparation reuse | Count a real repeated request and verify the same workspace/attempt count, not reused=true alone. |
| Duplicate execution | Independently count successful runs beyond the authorized one per logical step. |
| Script checks | Draft/hash comparisons and trusted confirmation calls; label separately from live agent or human reviews. |
| Human maintenance | Actual human timer intervals; if not timed, use null. |
| Setup and formal operation | Record setup adaptation separately; a clean formal run does not mean zero setup effort. |
| Feature Token | Count actual planner usage if called. An explicit recorded-plan path with no model calls uses zero feature Token; development Codex usage is separate. |
| Savings | Require the same task and a measured comparison. Row filtering or parallel command sums are not Token savings. |

For a release inventory, one batch can collect runtime dependencies, Windows CI test paths and closed review controls as three independent tasks. Keep a snapshot of each input, the expected business result and the approved Host receipt for that task. At batch acceptance, check the three outputs against their snapshots and record which release checklist consumed them. When an interruption or revisit occurs, time it separately from initial delivery.

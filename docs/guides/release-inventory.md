# Repeatable release inventory

`uaek release-inventory` prepares three configured engineering tasks and verifies
their completed evidence. It uses the existing portable bundle and batch APIs;
Host creation, current confirmation and execution remain caller actions.
The commands make no model calls and do not grant product release approval.

The sibling RPE repository provides the optional caller at
`scripts/release_inventory_check.py`: it pins the returned preparation identity,
records separate verification attempts, and requires latest unresolved reviews=0
for its opt-in release gate. See that repository's `docs/release-inventory-check.md`.
The RPE workflow uses an original-workspace self-hosted job; ordinary artifact
download does not relocate a prepared root or batch. Host actions stay with callers.
RPE also provides `scripts/release_inventory_preflight.py`: it only reads pinned
files and probes installed module availability, returning readiness with no gate
pass or release approval. Its separate `inventory-rehearsal.yml` runs preflight
then verification without publication steps. Verification still persists fresh
records and may refresh a ledger; only the preflight is read-only. Regular RPE CI
tests these optional adapters without installing UAEK. Remote runner registration
and dispatch remain deployment prerequisites, not evidence from a local rehearsal.

```json
{
  "schema": "uaek.release-inventory-config/v1",
  "projects": [
    {"id": "core", "pyproject": "checkout/pyproject.toml", "wheel": "artifacts/package.whl"}
  ],
  "workflows": [{"project": "core", "path": "checkout/.github/workflows/ci.yml"}],
  "reviews": [
    {"project": "core", "path": "reviews/latest.json"},
    {"project": "core", "path": "reviews/previous.json"}
  ],
  "runner": "windows-latest"
}
```

Paths resolve relative to this JSON file. Project IDs label the inventory and may
differ from the package name. Supplied wheel Name/Version must match the configured
pyproject; the complete wheel bytes are pinned. This does not prove the wheel was
built from the checkout or validate dependency compatibility. Raw requirement strings
are retained, including equivalent specifier-order differences.

```sh
uaek release-inventory prepare --config inventory-config.json --destination prepared-new
```

The destination must not exist; its parent must exist. The JSON response contains
`manifest_sha256`, `prepared` and three `items`. Keep the returned digest as the
trusted identity for verification. Each item provides source_csv, first_request_path,
expected_step_path, response_path, remaining goal and exact two-step plan.
Sources and requests are snapshotted; no Host, database or approval is created.

| Item | Planned work |
| --- | --- |
| runtime-dependencies | Merge checkout declarations before wheel declarations; keep first project/package, then select runtime. |
| windows-regression-list | Select the configured literal runner, then keep first project/path/selection-expression. Distinct `-k` expressions remain distinct records. |
| review-closure | Reviews are newest-first; keep first project/case, then select passed=true. Unresolved latest controls are still reported. |

For each item, copy its CSV to `source.csv` in a new caller-owned Host workspace and
submit the generated first request unchanged. Review the current proposal and compare
its input SHA to the CSV SHA before confirming/executing. Export the source receipt
and use the item's expected-step/response/remaining with `workflow-bundle-export`.
Use [batch create/prepare](handoff-batch.md) for those bundles, then execute each imported
request under a fresh Host and current confirmation, and record its trusted completion.
Keep the [caller-side Host identity record](handoff-batch-operations.md) throughout.

When exactly the three items are completed:

```sh
uaek release-inventory verify --prepared prepared-new --batch completed-batch \
  --trusted-manifest-sha256 <digest-returned-by-prepare> --destination verified-new
```

Verification checks the current original bytes, prepared snapshots and generated
requests against the pinned manifest, revalidates the batch, binds the first approved
request and both executed plans, and independently recomputes both CSV steps. It
publishes three CSVs and inventory.json only after every item verifies. Observations
include latest review total/passed/unresolved and unique test files/selection records.
A latest passed=false is valid data; verified_inventory does not mean all controls passed.
Batch inspection refreshes UAEK's own ledger; verification does not open Host DBs or
perform approvals/execution.

Repeat prepare in a new directory when sources change; old preparations fail current
verification after any source/config/wheel-byte drift. Existing destinations are
refused and preserved. Repeated new preparations with unchanged inputs produce the
same CSVs; private absolute paths and their manifest digests differ by destination.

The v1 collector supports static project metadata, simple wheel extra markers and
literal GitHub pytest run steps (`pytest` or `python[3] -m pytest`). It preserves quoted
`-k` before or after paths and actual source lines. Dynamic runner/path expressions,
wrapped or combined pytest shell commands, YAML aliases and unsupported structures
are rejected; ordinary echo text is ignored. It does not execute workflows, expand
matrices or run Windows tests. Inputs and aggregate sizes are bounded.

## Resume a shared RPE rehearsal receipt

Use the RPE checkout that provides the machine-readable `--resume-json` option.
Pass the existing receipt and that checkout's coordinator script to UAEK.

```sh
uaek release-inventory resume \
  --receipt ./rehearsal/success.json \
  --rpe-script ../rpe-harness/scripts/inventory_rehearsal.py
```

UAEK invokes the script with the current Python interpreter. When another coordinator
holds the receipt lock, RPE returns exit code 75 and a versioned JSON response with
`status=busy`. UAEK retries that same receipt automatically. The default budget is
8 attempts, including the first call. Waiting starts at 0.5 seconds, doubles after
each busy response, and is capped at 4 seconds per retry. This allows at most
19.5 seconds of deliberate waiting. RPE's own work time is additional. Set
`--max-attempts` (1–32) and `--retry-delay-seconds` (0–4) to adjust the budget.

The command writes a JSON object with `status`, `attempts`, `busy_retries` and
`elapsed_seconds`. On exit 0, `accepted` or `already_accepted` also includes
`receipt_sha256`. UAEK compares that digest with the actual file bytes and checks
that the receipt records `status=passed` and completed cleanup. Exhausting the
lock retry budget returns `busy_exhausted` with exit 75. Ordinary RPE failures,
invalid replies and receipt mismatches return `error` with exit 1 immediately.

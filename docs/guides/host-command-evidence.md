# Evidence for host commands

Use this guide when reviewing an agent that runs commands through a host, VM,
container, remote shell, or terminal wrapper. A transport receipt, an observed
effect, and acceptance of the requested task are separate claims.

For this guide, **unknown** describes an outcome when the available observations
cannot establish what happened. See the [verification framework](../../skills/verification-framework.md)
for the existing verification workflow and its indeterminate result.

## Separate the claims

| Evidence | What it establishes | What still needs checking |
| --- | --- | --- |
| Host receipt: return code, stdout, stderr, timeout or disconnect | What the host transport reported | Whether the intended process ran on the intended target and what it changed |
| Target observations: process identity, output, state readback | The specific effects observed at that time | Whether those effects satisfy the requested behavior and cleanup requirements |
| Acceptance result against explicit criteria | The behavior covered by those criteria | Other targets, untested failure paths, long-running reliability, and later versions |

An error or timeout can arrive after a command has already produced effects.
An exit code of zero also needs task-specific readback. Preserve conflicting
observations instead of replacing them with a single success flag.

## Establish the target and identity

Before a consequential command, match the intended target to an authoritative
inventory using an unambiguous identifier; a display name alone may be ambiguous.
Within the execution context, verify UID, primary GID, supplementary groups,
`HOME`, and working directory against the intended account. A correct username
alone does not establish a complete login identity.

Record the relevant tool/runtime versions and target identity in private evidence.
Use placeholders or sanitized summaries in shared reports. Keep each observation
associated with the target and session that produced it.

## Reconcile uncertain execution before retrying

After an error, disconnect, cancellation, or timeout, inspect the intended
postcondition and relevant process state through a bounded observation. Report
confirmed effects separately from unknown effects. A missing receipt is not
proof that nothing ran; absence of a partial output is not proof of rollback.

Do not blindly replay a mutation. First determine whether the requested effect
already occurred and whether the operation is safe to repeat. If that cannot be
established, retain the unknown outcome and stop dependent mutations. Any retry
requires the host's applicable authorization and a deliberate repeat-safety
decision. This guide does not provide automatic reconciliation or retry control.

## Preserve file evidence at the right layer

| Layer | Record | Limit |
| --- | --- | --- |
| Archived original | Hash of the exact saved report, log, source file, or fixture | Proves the saved bytes; a report hash does not verify its claims |
| Transfer | Completion receipt and complete expected-range coverage, where applicable | Proves the recorded transfer condition; does not supply an independent source digest |
| Content verification | Independently obtained source digest, destination digest, coverage and timing | Matching digests support the checked content only; identify unread or unverified regions |
| Metadata policy | File identity, size, timestamps and their before/after verification window; permitted differences | Content equality does not establish metadata equality or a stable source window |

Retain interrupted, incomplete, malformed, gap, overlap, and metadata-change
cases. Two fixtures can have identical content hashes and different metadata
that makes one a necessary negative case. Preserve earlier unknown or failed
stages even when a later verification succeeds.

## Suggested acceptance cases

These are review criteria, not tests executed by this document. Adapt them to an
authorized, isolated target; inspect any fixture or helper before using it.

| Case | Required observation |
| --- | --- |
| Intended account and target | Identity, groups, `HOME`, and working directory match expectations; ambiguous or mismatched targets are rejected before execution |
| Unicode and literal arguments | Non-ASCII text, spaces, quotes, newlines, empty strings, and shell metacharacters survive argument transport without unintended expansion or side effects |
| Deliberate command failure | The guest/process failure code and stderr remain distinguishable from transport failure; they are not replaced by wrapper success |
| Ctrl-C in a persistent terminal | The intended process stops, the session remains usable if required, and termination and cleanup are observed; sending Ctrl-C alone is insufficient |
| Timeout or lost receipt | Postcondition and process observations distinguish completed, failed, partial, and unknown outcomes; a mutation is not automatically repeated |
| Changed file during verification | The check detects or explicitly leaves unknown a changed identity/metadata window; byte equality alone does not pass the stability criterion |
| Visual behavior behind a structural proxy | Record which layer was checked. Geometry, DOM, compilation, or image-file validity alone does not establish final pixels. Include a known failing case and verify the relevant compositing, depth, ordering, animation, and interaction behavior on the intended renderer and target. |
| User state changes while an operation is pending | Capture the relevant state immediately before the mutation and compare it with readback afterward. Preserve earlier snapshots with their timestamps; do not restore or evaluate against a stale snapshot when the user changed state in the meantime. Visible state and application identity establish only the fields observed, not a complete private-data backup. |
| Target name reused after handoff | Resolve both stable target IDs after the rename and immediately before any cleanup. A successful lookup by name alone leaves the identity unknown. |
| Published artifact | Use a fresh unauthenticated client to retrieve each expected file. Compare the bytes to an independently recorded digest and open the packaged artifact in an isolated profile. |
| Delayed confirmation | In an isolated fixture, replace the staged file after download. Confirm that the host rechecks it before use, rejects the change and leaves the current application running. |
| Restart after an update | Check that postponing or quitting normally does not install. After explicit confirmation, observe a new process, its running version and retained user data. A successful launch request alone proves only dispatch. |

## Report historical and current results separately

For each claim, state its criteria, evidence source, date, environment, outcome,
and scope limit. Label an archived result **historical, not rerun** when it was
only inspected. Label a suggested case **not executed** until current evidence
exists. Keep negative results and cleanup failures beside positive results.
Local fixtures, byte checks, and selected terminal probes establish only the
behavior they cover; they do not establish full host integration or model quality.

Reading an archive is not authorization to execute its scripts. Current
acceptance needs a reviewed procedure and current observations. Follow the
[evidence methodology](../methodology.md) when stating the strength of a result.

## Check a customer CSV workflow exported by RPE

Use `uaek evidence rpe-csv` when the user asked to **keep the first row for each
customer in source order, then retain customers in one region**. A customer
whose first row belongs to another region must be excluded, even if a later row
matches. Identifiers and other cells are compared as exact strings, including
leading zeros. Supply the customer key, region column, and region value from
the user's request independently of the two executed plans.

Export each completed operation's `show_task` JSON from your trusted RPE Host.
The tool also accepts an exported `rpe_show_task` MCP tool result with an inline
`structuredContent` object. Supply the original CSV, the actual first step's
output, and the final CSV. The files may be copied to a different machine.
Recorded plan paths establish which operation consumed the other's output.
The verifier reads only the file paths you supply and recomputes their SHA-256
digests. Running this command requires only UAEK.

```sh
uaek evidence rpe-csv --workflow-id customer-export \
  --source customers.csv --intermediate first-step.csv --artifact regional.csv \
  --dedup-receipt dedup-show.json --filter-receipt filter-show.json \
  --key customer_id --region-column region --region APAC
```

The JSON report on stdout records these separate results.

| Field | Interpretation |
| --- | --- |
| `workflow_id` | Your label for the report. The step IDs and digest chain identify the operations. |
| `steps`, `files_sha256`, `evidence_valid` | Reconstructed execution order, operation/run/confirmation IDs, frozen plan and file hashes, approved machine contract, contract verdict and publication. The approved input/output paths, contract version, constraints and full execution options must match the frozen plan. Missing confirmation, a changed file, or incomplete publication invalidates this chain. |
| `content_chain_valid`, `verified_handoff` | The first checks the recorded paths and file hashes across the two steps. The second also checks that the downstream Host declared the upstream operation ID, run ID and output hash, and that its approved proposal binds that declaration. Older exports with no declaration can pass content and business checks with `verified_handoff=false`. A contradictory declaration fails evidence validation. |
| `business_verdict` | Independent recomputation of the required order, parameters, header, row order and exact cell values. It includes total extra and missing rows, up to 100 examples of each, and the first differing row and cell when present. An incomplete chain leaves `evaluated=false`. |
| `passed`, `errors` | Overall acceptance and input or evidence errors. A fully verified chain can still fail the stated business goal. |

Exit **0** means the evidence and business checks passed. Exit **1** means the report
records invalid evidence, an evaluation error, or a business mismatch. Exit **2**
indicates invalid command-line usage. The verifier reads unsigned Host exports.
Their hashes reveal inconsistent data and bind it to the supplied files. Trust in
the exporting Host, its confirmation records, and the operator who supplied the
exports comes from the host environment. An edited and consistently rehashed
export can be fabricated. The command grants no approval or execution authority. It accepts direct execution
receipts. A successful recovery view has a different receipt shape and produces
`unsupported_recovered_run` because this export cannot establish the original
confirmation through this verifier. A legacy export lacking the approved machine
contract produces `unsupported_missing_machine_contract`.

Supply regular files. Each UTF-8 receipt may be up to 8 MiB with nesting up to
64 levels. Each comma-separated UTF-8 CSV may be up to 16 MiB and one million
cells. Individual fields use the Python CSV reader's field-size limit. A UTF-8 BOM
and quoted cells are supported. Headers must be nonempty and
unique, rows must match the header width, and customer identifiers must be
present. Preserve the original bytes when copying the files.

## Clarify the order before approving a CSV workflow

Give UAEK the original CSV, RPE's read-only preview and the parameters the user
requested. Repeat `--key-column` in the requested order for a composite key.

```sh
uaek evidence csv-order-preview --source customers.csv --preview preview.json \
  --key-column customer_id --filter-column region --filter-value APAC
```

The optional RPE command `rpe-harness preview csv-order` produces this preview
using the same source, key column(s) and filter arguments. UAEK works offline
with a saved preview, including on a machine with only UAEK installed. Supply
a comma-separated UTF-8 source without a BOM, up to 65,536 bytes. UAEK checks
the source SHA-256, independently computes both orders and verifies every
output cell, row position, row count and branch digest. Comparisons use the
exact cell text, preserving leading zeros and whitespace.

When the orders differ, `affected_keys` lists the full keys. For each key,
`differences` shows the first original record and the resulting complete row
under each order. A null branch entry means that order omits the key.
`source_data_row` and `output_data_row` start at one after the header.
`clarification_question` gives a Chinese question with a concrete example.
`equivalent_for_this_input: true` applies only to the supplied CSV. A
header-only source gives `null`; a source containing data with no matches
can give `true` after both empty outputs are verified.

Exit 0 means the supplied preview was verified, including when the two orders
differ. Inconsistent or missing evidence exits 1 and writes an error to stderr.
The Python entry point is `src.evidence.verify_csv_order_preview(preview,
source=..., key_columns=..., filter_column=..., filter_value=...)`. Both
entry points explain a choice before the Host requests approval.

## Prepare the next planning session

After the Host publishes a supported operation, create a JSON packet
for a fresh session. Supply the original input, the published output and their
trusted Host receipt. Give the remaining goal and constraints in the user's
terms. For example, after keeping the first row per customer, run

```sh
uaek workflow-handoff --receipt dedup-show.json --source customers.csv \
  --artifact first-step.csv --remaining 'Keep customers in APAC using region equality.' \
  --constraint preserve_order --constraint preserve_original > next-session.json
```

`create_rpe_handoff(receipt, source=..., artifact=..., remaining=..., constraints=...)`
is available from `src.workflow` for schedulers. The adapter accepts published,
confirmed CSV `tabular.deduplicate` and `tabular.filter` operations, and
`json.normalize/v1` in either `minify` or `pretty` style. It checks the
frozen contract, approval linkage, completion evidence, and the supplied files'
hashes before emitting a packet. A missing receipt or changed file causes a
Python `ValueError` or CLI exit 1 with an error on stderr.

For example, after the Host publishes a minified JSON delivery copy, use
its receipt and the two snapshots to hand a review copy to a fresh session.

```sh
uaek workflow-handoff --receipt minify-show.json --source original.json \
  --artifact delivery.json --remaining 'Create a pretty-printed review copy.' \
  --constraint preserve_original --constraint preserve_order > next-session.json
```

For JSON, the adapter checks the Host's recorded verification of the
frozen style, then independently checks the output bytes against the source
tokens and the style. This preserves member order, string escapes, numeric
spellings and the final line feed. The JSON limits are 1 MiB of input and
16 MiB of output. To inspect one operation's evidence directly, use
`from src.evidence import verify_rpe_step` and call
`verify_rpe_step(receipt, source=..., artifact=...)`.

Pass the packet to the new planning session. The `verified_step` identifies
the completed capability, run ID and published output hash. The new session
drafts the `remaining` work subject to `constraints`. Its trusted Host uses
`upstream_operation_id` with RPE's `--from-operation` to resolve the input,
then obtains a new confirmation for that step. The packet carries planning
state. Only the trusted Host can authorize execution. The final two-step
business check is available through `uaek evidence rpe-csv`.

## Measure two-session handoff trials

Run `uaek evidence handoff SUMMARY.json` to summarize previously recorded
attempts. The command reads a local JSON file and writes its report to stdout.
For a summary containing two attempts named `minimal-first` and `full-first`,
assign each attempt to its recorded condition.

```sh
uaek evidence handoff summary.json --minimal minimal-first --full full-first
```

Use one file per planner host and token accounting convention. Each new file
declares a top-level `planner_host` (for example, `claude-code`) and a
`planner_attempts` object keyed by attempt ID. The optional `input_token_basis`
describes what the host's `usage.input_tokens` counts, including how it treats
cache reads and writes. The report echoes those two metadata fields. For older
files, `codex_attempts` remains accepted with the default host `codex` and
a null basis when unspecified. Supplying both attempt tables is an error.

Each attempt has
an `outcome` and a `calls` array with stage names and optional `usage.input_tokens`.
The stages for a fresh attempt are `session-1` and `session-2`. For an accepted
attempt, the corresponding `cases[ID]` entry must record `passed`,
`evidence_valid`, and `verified_handoff`. A verified negative business verdict
counts as a failure. Missing acceptance evidence and timeouts are inconclusive.

Each new attempt can declare its `condition` as `minimal` or `full`. The CLI
flags assign conditions to older records. Unassigned attempts stay visible.
A `resumes_cli_attempt` points to the attempt that supplied the upstream work.
The report lists that continuation separately. A `retry_of` identifies a fresh
restart, counted in its group and in `linked_restarts`. Multiple usage records
for a stage are counted individually. Only explicit links establish retry
relationships.

Each group reports attempt outcomes, stages with no recorded call, calls missing
usage, and the sum of observed input tokens. `input_tokens` for a stage is null
when observations are incomplete. `observed_input_tokens` is null when there
are no measured values, and 0 when available measurements actually sum to zero.
The command sums each recorded `usage.input_tokens` as supplied. The December 1
Codex experiment counted cached input within that field. For a Claude Code
batch with separately reported cache reads and cache creation, those fields
stay outside the sum. Each report covers its input file only.

For a paired trial, predeclare a `pair_id` identifying the input and replicate,
and a `protocol_id` identifying the shared settings, including model, prompt
revision, tool configuration and timeout budget. One original attempt per
condition with the same pair and protocol IDs contributes one pair. A timeout
stays in that assigned pair with its observed outcome. `conclusive_pair_count`
counts assigned pairs for which both business outcomes are known. A second
matched pair that explicitly restarts the two original attempts appears in
`matched_restart_pairs`, separate from the original assignment denominator.
An infrastructure `setup_error` has an inconclusive business outcome and retains
the usage recorded before interruption. Multiple original
attempts on one side make the pair ambiguous. `matched_pair_denominator` is
null when the file supplies no such comparable pairs. The December 1 archive
has condition assignments, changing settings, and no pair IDs. Its per-group
totals describe those attempts. Estimating reliability, billing or savings
requires additional evidence.

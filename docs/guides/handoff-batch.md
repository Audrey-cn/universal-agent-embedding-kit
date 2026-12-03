# Recoverable portable handoff batches

A batch is a local persistent ledger for independent portable CSV handoffs. It groups
preparation and records verified successful completion. It does not start, approve or
execute RPE tasks, and makes no model calls. Use [portable handoff](portable-handoff.md)
to export each bundle and obtain its SHA256 through a trusted channel first.

For actual task adoption, [record Host identity and operational measurements](handoff-batch-operations.md)
separately from controlled recovery tests.

Create `entries.json`, with unique IDs and explicit local paths:

```json
[
  {"item_id":"warehouse","bundle":"/transfer/warehouse.zip","trusted_sha256":"<64 lowercase hex characters>"},
  {"item_id":"alerts","bundle":"/transfer/alerts.zip","trusted_sha256":"<64 lowercase hex characters>","output_name":"reviewed.csv"}
]
```

The batch path must not exist; its parent must be a real existing directory.

```sh
uaek workflow-batch-create --batch /work/december --entries entries.json
uaek workflow-batch-prepare --batch /work/december
uaek workflow-batch-status --batch /work/december
uaek workflow-batch-prepare --batch /work/december --item-id warehouse
```

The create input is limited to 100 entries and the CLI JSON file to 64 KiB.
Preparing all items continues past individual blocked/uncertain outcomes. Invalid
selection IDs are rejected before any selected item is prepared. JSON results contain
ordered `items`, exact status `counts`, `total` and `all_completed`; prepare also returns
`prepared_items` showing which calls reused evidence and each item's import attempts.
An exit code of zero means the command returned a report; inspect its statuses before
starting any Host task. It does not mean all items succeeded.

| Status | Consumer action |
| --- | --- |
| pending | Prepare this registered item. |
| ready | Review the returned `prepared` request and create one fresh RPE Host task. |
| needs_reconciliation | Inspect the existing workspace and Host task; do not start another. |
| completed | The saved trusted receipt and current bytes verify; skip execution. |
| blocked | Read `error`; restore original evidence before retrying the same item. |

For a ready item, the `prepared` object is the ordinary portable import result: its
`workspace`, `fresh_db`, `request_path`, draft and upstream digest. Submit that request
unchanged to a fresh RPE Host. Before confirming, compare the current Host proposal's
`input_sha256` with `prepared.upstream.artifact_sha256`, review the draft and use the new
current digest/confirmation. Keep the operation ID so you can use Host show/reconcile
after a lost response. Original receipt owner/session/confirmation are historical evidence.

After Host success, export its trusted receipt to a file and record completion:

```sh
uaek workflow-batch-complete --batch /work/december --item-id warehouse --receipt /work/receipt.json
uaek workflow-batch-status --batch /work/december
```

Completion checks the receipt, exact prepared draft, fresh identities, pinned input,
actual output and checked FILTER/DEDUP CSV semantics. A receipt from another workspace
or an output file by itself is not sufficient. A repeated identical completion is safe.
Treat the receipt's provenance as caller trust; checksums do not sign a publisher.

If the preparer process stops, invoke prepare again in a new process. A complete imported
workspace is reverified and reused, including the window after import finished but before
the ledger recorded its return. If only an incomplete directory or multiple candidates
remain, status is `needs_reconciliation`; evidence is preserved for inspection. This
version does not delete or automatically reset those directories.

If Host execution already succeeded but the batch was not marked completed, use the same
Host operation's show/reconcile result and call complete. Do not execute again just to
update the ledger. A durable saved completion receipt can also be adopted after a lost
ledger update. If a database/output exists without that trusted receipt, prepare returns
`needs_reconciliation`. UAEK never opens the Host database to infer permission or outcome.

The ledger is local to its recorded absolute directory and bundles. To transfer work to
another machine, transfer a portable bundle and create a new local batch there. The old
batch and Host databases are not executable checkpoints. Recovered failed-run receipt
protocols and automatic cancellation/retry of uncertain executions are outside this API.

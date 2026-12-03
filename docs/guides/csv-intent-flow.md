# Prepare and complete a reusable CSV intent

`src.workflow.csv_intent_flow` provides two public local steps for the existing
full-profile keep-first plus exact-text equals filter workflow. Neither step
calls a model, executes a plan or approves an operation. Existing request,
binding and cache APIs and CLI commands remain available.

```python
from pathlib import Path
from src.workflow.csv_intent_flow import prepare_csv_intent, complete_csv_intent

model_key = {"provider": "configured-provider", "model": "explicit-model", "version": "v1"}
prepared = prepare_csv_intent(
    "Filter state equal to open first, then keep the first receipt_id. Preserve full rows and order.",
    ["receipt_id", "state", "note"],
    model_key=model_key, source=Path("/absolute/current.csv"),
    cache_dir=Path("/absolute/private/cache"),
)
if prepared["status"] == "needs_planning":
    # Caller sends prepared["request"]["system_prompt"] / ["user_prompt"]
    # through its own transport, retaining its actual receipt and usage ledger.
    # reply_text, actual_model_key and actual_request_digest come from that association.
    ready = complete_csv_intent(
        prepared["prepared"], reply_text,
        model_key=actual_model_key, request_sha256=actual_request_digest,
    )
else:
    ready = prepared
# Only ready["status"] == "ready" provides a usable binding. The Host still
# binds current source bytes, reviews the plan and obtains fresh confirmation.
```

`prepare_csv_intent` first builds the ordinary full request and validates explicit
provider/model/version identity. Before releasing a planning request it checks the
current source using the shared cache CSV reader: regular file, no symlink path
components, nonblocking open, bounded stable bytes, UTF-8, ordered header and row
width, and the existing 16 MiB / one-million-cell bounds. It does not guess the
business key before parameters exist. Blank values in an as-yet unknown key are
therefore not a reason to reject a structurally valid planning input.

The result is:

- `ready`: a cache hit, rebuilt request-bound `binding`, current parameter-aware
  `preflight`, and `planning_required=false`. No prepared object or model request
  is emitted.
- `needs_planning`: an explicit original full `request`, trusted caller-owned
  `prepared` metadata and structural `preflight`, with `planning_required=true`.
  The caller chooses whether and how to invoke its model; nothing retries or
  invokes automatically.
- `rejected`: no binding, prepared metadata or model request; an explicit reason
  explains source failure or source changes observed during prepare. A cached
  binding with an invalid current business key is rejected rather than silently
  sent back to planning.

`complete_csv_intent` accepts the trusted original `prepared` object and actual
reply text, plus the model identity and request digest associated by the caller's
transport. It verifies exact prepared fields, checksum, current implementation,
full original request, ordered columns, cache key, model labels and request
digest. It reopens the prepared source path. Changed bytes or structural metadata
require a new prepare, even if the new file is otherwise valid. Before storing,
the shared binding preflight rechecks the current source digest and actual rows
reaching deduplication, so a source change between those reads also fails.

The reply must be the existing strict four-string object, or JSON `null` for
`unsupported_or_ambiguous`. Unsupported output contains no plan and creates no
cache entry. A cache write failure returns `ready` with a usable current binding
and preflight, plus `cache.status=not_stored` and a reason. Invalid private-cache
configuration remains a rejection. All successful plans still require semantic
qualification and fresh Host approval.

Prepared metadata is limited to 65,536 UTF-8 JSON bytes so the public complete CLI
can read it using the ordinary bounded metadata reader. Inputs exceeding that
combined prepared size fail before a planning request is returned. Save only
`result["prepared"]` for complete, not the whole prepare output. This artifact
contains the original goal/request and should be retained in the caller's trusted
attempt context. Its checksum is damage/mismatch detection, not a signature
against its owner. Arbitrary model-provided metadata cannot replace it.

## Public CLI

```sh
uaek workflow-prepare-csv-intent \
  --goal 'Filter state equal to open first, then keep the first receipt_id.' \
  --columns /absolute/columns.json --model-key /absolute/model.json \
  --source /absolute/current.csv --cache-dir /absolute/private/cache

# Save the returned prepared object in /absolute/prepared.json. The caller
# invokes its selected model and saves only the actual reply text in reply.json.
uaek workflow-complete-csv-intent \
  --prepared /absolute/prepared.json --response /absolute/reply.json \
  --model-key /absolute/actual-model.json --request-sha256 ACTUAL_REQUEST_DIGEST
```

Both commands emit JSON and exit 1 for a structured `rejected` outcome. A valid
planning miss and an unsupported reply exit 0 with explicit statuses; callers
must inspect `status`. Invalid API arguments, tampered metadata or malformed
replies raise `ValueError` (a CLI error with exit 1).

## Transport, accounting and cache boundary

Prepare reports `local_model_invoked=false` only for this local step; the
`planning_required` field separately states whether interpretation remains.
Complete reports `planning_receipt=caller_owned_unverified`. It does not report
aggregate `model_invoked=false`, `not_invoked`, measured zero or reused usage for
the external planning that already happened. It does not accept arbitrary
receipt wrappers in place of strict reply text. Identity labels and digests
establish consistency with the trusted caller context; they do not authenticate
external receipts. Keep actual input, cache-read, cache-creation and output Token
fields in the transport's own ledger.

The private cache retains only normalized parameters, creation time and digests.
Raw reply, goal/request text, usage, source bytes and approval are never cached.
The existing request, ordered-column, model-identity, implementation-revision and
24-hour expiry invalidations apply. Source bytes remain outside the reuse key,
so another CSV with the same goal/columns can reuse parameters after its own
fresh preflight.

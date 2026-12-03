# Reuse full CSV parameters across data files

`src.workflow.csv_binding_cache` reuses a normalized four-field interpretation only when the full original request, ordered columns, explicit model identity and implementation revisions match. It does not call a model or inherit execution approval.

```python
from pathlib import Path
from src.workflow.csv_intent import build_csv_intent_request, bind_csv_intent_reply
from src.workflow.csv_binding_cache import store_csv_binding, lookup_csv_binding

columns = ["asset_ref", "state", "note"]
request = build_csv_intent_request(
    "Keep the first asset_ref, then select state equal to open. Preserve full rows and order.",
    columns,
)
model_key = {"provider": "configured-provider", "model": "explicit-model", "version": "v1"}
binding = bind_csv_intent_reply(
    '{"key":"asset_ref","region_column":"state","region":"open","order":"dedup_first"}',
    columns, request=request,
)
store_csv_binding(
    Path("/absolute/private/cache"), binding,
    request=request, columns=columns, model_key=model_key, source=Path("/absolute/day-1.csv"),
)
result = lookup_csv_binding(
    Path("/absolute/private/cache"), request=request, columns=columns, model_key=model_key,
    source=Path("/absolute/day-2.csv"),
)
```

`model_key` requires exactly nonblank `provider`, `model` and `version` labels. The request must be the trusted original full-profile request; a hash supplied by model output is not accepted as its replacement. Changed goal, column order, model identity, full-request rules, renderer or cache implementation produce a different key. The data-file bytes are deliberately not in the key: they are read and checked each time.

## Current-source preflight

`preflight_csv_intent_binding(binding, request, columns, source)` first reconstructs the canonical full binding and checks its request identity and plan. Unsupported, unbound or altered bindings are rejected.

It then opens a regular UTF-8 CSV without symlinks or blocking on FIFOs, checks descriptor identity/size/times before and after reading, and applies the existing 16 MiB and one-million-cell evidence bounds. The ordered header must equal the original columns. Each row must have the same width.

For `dedup_first`, every data row's key must be nonblank. For `filter_first`, the equality filter is applied first and only surviving rows' keys are checked. An empty filter string is a valid literal. Header-only input is valid. The preflight returns a fresh source SHA-256, row count and number of rows reaching deduplication.

The preflight is a workflow readiness check, not a change to RPE's CSV capability or an independent proof that arbitrary natural language was interpreted correctly. The caller must qualify semantic correctness before storing. Goals must be self-contained with the intended literal filter value; unresolved temporal or source-dependent meaning requires a new reviewed request.

## Outcomes and storage

- `lookup_csv_binding` returns `hit` with a newly rebuilt binding and current-source preflight; `miss` with an explicit reason for missing/invalid/expired entries; or `rejected` with no plan when the current source fails preflight. It never starts a model automatically.
- `store_csv_binding` validates request, canonical binding and source before creating an entry. Invalid source, unsupported intent or missing request association raises `ValueError`. A cache write failure returns `not_stored` with the current binding and preflight retained.
- Cache results report `model_invoked=false` and `usage=null`. No old usage or absent receipt is relabelled as measured zero. The workflow's actual model receipt must remain in its own attempt ledger.

The directory must be user-owned and private, with no group/other permissions or symlink path components. New directories use `0700`, entries `0600`; the parent directory must already exist. Entries are atomically replaced, limited to 65,536 bytes, checksum/schema checked and expire after 24 hours. Concurrent stores publish complete files but do not coalesce simultaneous model requests.

Only normalized `key`, `region_column`, `region` and `order` parameters are retained with creation time and digests. Original goal/request text, model reply, usage, source rows, source digest, Host identity and confirmation are not persisted in the cache. The private directory owner is trusted; checksums are damage detection, not signatures against that owner.

On every execution the Host still binds the current source bytes and obtains a new confirmation. Cache hits authorize no operation. Actual Token reduction is measured from transport receipts over the complete matched task batch, including the first model interpretation and any failures or recovery.

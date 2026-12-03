# Full CSV intent request and binding

`src.workflow.csv_intent` is a model-independent adapter to the existing single-key keep-first plus exact-text equals filter template. It prepares separate system/user messages, strictly decodes a four-string parameter object, and renders a plan for ordinary Host review. It calls no model, reads no business source, confirms nothing and executes nothing.

```python
from src.workflow.csv_intent import build_csv_intent_request, bind_csv_intent_reply

columns = ["receipt_id", "state", "note"]
request = build_csv_intent_request(
    "Select state equal to open, then keep the first receipt_id. Preserve full rows and order.",
    columns,
)
# Send request["system_prompt"] and request["user_prompt"] through the caller's transport.
binding = bind_csv_intent_reply(
    '{"key":"receipt_id","region_column":"state","region":"open","order":"filter_first"}',
    columns, request=request,
)
```

The supported reply is exactly `key`, `region_column`, `region` and `order`, all strings. Column names must exactly match supplied columns. `order` is `dedup_first` or `filter_first`. Literal empty strings, whitespace, leading zeros, commas and newlines in filter values are retained. Duplicate/extra fields, wrong types, non-finite JSON, Markdown fences and invalid UTF-8 values are rejected.

The full goal must describe both supported operations in explicit order. Missing or ambiguous order/columns/value/input, composite keys, keep-last, numeric comparisons, projections and extra actions require JSON `null`; the adapter then returns `unsupported_or_ambiguous` with no parameters or plan. Strict syntax cannot establish arbitrary natural-language correctness by itself.

Use `profile="full"` for CSV intent extraction. The parser rejects any other profile.

## Original-request association

Supply the trusted original `request` to `bind_csv_intent_reply`. It verifies schema, profile, ordered columns/digest and the full current system/user request, then returns `request_sha256` along with renderer digests. Altered or stale requests are rejected; a model's own digest is not proof. The caller remains responsible for associating the model receipt with that request.

Low-level `parse_csv_intent_reply` only decodes syntax. Full binding without a request remains possible but is explicitly marked `request_bound=false`, `request_sha256=null`; such output is not eligible for the [parameter reuse cache](csv-binding-cache.md).

Goals are nonblank UTF-8 text of at most 4,096 bytes. Columns are 1–128 unique nonblank strings, at most 1,024 bytes each and 32,768 JSON bytes in total. Requests and replies fit within 65,536 bytes. Literal spaces in valid column names are not trimmed.

`load_csv_intent_text(path)` reads a regular UTF-8 metadata file up to 65,536 bytes, using nonblocking/nofollow open and a descriptor type check on POSIX. It rejects final symlinks and FIFOs; it is not a general access-control policy.

Token evaluation uses ordinary input, cache read/creation and output from actual transport receipts. A local shorter prompt or output spelling is not a measured Token saving. All returned plans still require current-source checks and fresh Host approval.

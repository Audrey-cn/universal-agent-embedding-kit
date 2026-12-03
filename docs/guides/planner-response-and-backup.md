# Check the actual planning response before confirmation

`create_rpe_handoff` keeps its existing default output. Its optional
`remaining_after_next` is a caller declaration; it does not check a model reply.
The separate response gate checks the reply against that declaration and the
next step reviewed by the caller:

```python
from src.workflow.handoff import create_rpe_handoff
from src.workflow.planner_response import validate_planner_response

packet = create_rpe_handoff(
    receipt,
    source=source,
    artifact=artifact,
    remaining="Filter the published CSV for APAC",
    remaining_after_next="",
    constraints=["preserve_original"],
)
reviewed_step = {
    "capability": "tabular.filter",
    "options": {"column": "region", "operator": "equals", "value": "APAC"},
}
checked_draft = validate_planner_response(
    packet, model_reply_json_path, expected_step=reviewed_step,
)
```

The returned draft has the existing `capability`, `options`, and `remaining`
fields. Both mapping objects and UTF-8 JSON paths are accepted. Metadata is
bounded to 65,536 bytes; duplicate fields, extra fields, invalid types, unsupported
capabilities, and disagreement with the reviewed step or remaining goal are
rejected. Files must be regular files. A packet without an explicit planning
contract is rejected by this gate; it remains supported by the older handoff API.

This version supports the current bounded public draft options: deduplicate by
unique nonblank key columns with `keep="first"`; filter one column with
`operator="equals"` and a string value; normalize JSON to `minify` or `pretty`.
Remaining text must exactly match the caller's declaration. The checker does not
guess that different natural-language statements mean the same thing.

The caller must obtain `expected_step` from a trusted review or independent task
oracle. Feeding the same unchecked model response into both arguments provides
no independent check. A passing response is a planning suggestion, not execution
authorization or proof the task will be complete. Rebuild the handoff from the
current receipt and bytes, then request a fresh RPE Host confirmation. The Host
still checks the actual source, options, output path, and authorization at use.

# Publish and verify standalone SQLite snapshots

```python
from src.workflow.sqlite_archive import archive_sqlite, verify_sqlite_archive

manifest = archive_sqlite(live_database, new_snapshot_path, timeout_seconds=60)
verification = verify_sqlite_archive(manifest)
# After copying only the standalone database to another directory:
verification = verify_sqlite_archive(manifest, snapshot=cold_snapshot_path)
```

The publisher uses SQLite's WAL-aware `Connection.backup`, checks integrity,
normalizes the snapshot to a standalone database, fsyncs it, and publishes with
an exclusive hard link. Existing destinations are never overwritten. The timeout
is checked during SQLite backup progress, not a hard deadline for all filesystem
operations. The implementation has been exercised locally on macOS; other
filesystem/platform durability behavior requires its own qualification.

The manifest includes source main/WAL/SHM observations, snapshot size, SHA-256,
method, and integrity result. A verifier checks the bytes, standalone state, and
integrity against the trusted manifest. It does not authenticate a manifest from
an untrusted sender and does not validate application-level operation IDs or
artifact hashes. Those still need checking against task evidence and files.

Retain the live database and its journals until both the snapshot and business
records are verified. A raw copy of the main database can miss committed WAL
records. A new backup cannot recover an already lost historical WAL.

The controlled tests cover committed writer death before backup, writer death
after backup, uncommitted writer death, a cold directory copy, stale main-only
copy, snapshot substitution, sidecar refusal, and changed handoff artifacts.
They use recorded Host receipts and real SQLite subprocesses, with no model
calls. They do not establish cross-host, long-duration, power-loss, or production
failure rates, and do not repair the historical 3/4 database preservation result.

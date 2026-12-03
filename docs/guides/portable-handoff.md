# Portable verified CSV handoff

`src.workflow.portable_handoff` packages a verified RPE CSV receipt, the explicit
source and published artifact, and a caller-reviewed next FILTER or DEDUP
response. It prepares a new request for a fresh Host. It makes no model calls,
creates no Host or database, and grants no approval.

For several independent handoffs, [recoverable local batches](handoff-batch.md) add
persistent progress, verified workspace reuse after process exit, and successful
receipt reconciliation without repeating Host execution.

The `receipt`, `expected_step`, and `response` arguments are `pathlib.Path`
values, preserving their original JSON bytes. The supplied `source` and
`artifact` paths determine which files are read. Paths embedded in the old
receipt are evidence and are never followed.

```python
from pathlib import Path
from src.workflow.portable_handoff import (
    export_rpe_handoff_bundle, verify_rpe_handoff_bundle, import_rpe_handoff_bundle,
)

published = export_rpe_handoff_bundle(
    Path("handoff.zip"), receipt=Path("receipt.json"), source=Path("source.csv"),
    artifact=Path("published.csv"), remaining="Select APAC rows",
    constraints=["preserve_order", "preserve_original"], remaining_after_next="",
    expected_step=Path("expected-step.json"), response=Path("response.json"),
    # database=Path("old-host.sqlite"),  # optional consistent SQLite backup
)
# Transfer the ZIP and communicate this digest through a trusted channel.
trusted = published["sha256"]
verified = verify_rpe_handoff_bundle(Path("handoff.zip"), trusted_sha256=trusted)
prepared = import_rpe_handoff_bundle(
    Path("handoff.zip"), trusted_sha256=trusted, workspace_parent=Path("existing-parent"),
    output_name="continued.csv",
)
```

For this example, `expected-step.json` contains:

```json
{"capability":"tabular.filter","options":{"column":"region","operator":"equals","value":"APAC"}}
```

`response.json` contains the same `capability` and `options` plus
`"remaining":""`. Empty remaining text declares that this next step is terminal;
nonempty text must exactly match `remaining_after_next`. DEDUP supports
`{"key_columns":["customer_id"],"keep":"first"}` instead. The existing planner
response gate checks the complete response against the reviewed next step.

The CLI exposes the same operations:

```sh
uaek workflow-bundle-export --destination handoff.zip \
  --receipt receipt.json --source source.csv --artifact published.csv \
  --remaining 'Select APAC rows' --remaining-after-next '' \
  --constraint preserve_order --constraint preserve_original \
  --expected-step expected-step.json --response response.json
uaek workflow-bundle-verify --bundle handoff.zip --trusted-sha256 "$TRUSTED_SHA256"
uaek workflow-bundle-import --bundle handoff.zip --trusted-sha256 "$TRUSTED_SHA256" \
  --workspace-parent existing-parent --output-name continued.csv
```

Export refuses an existing destination and publishes a complete archive using an
exclusive hard link. Verify and import require the externally trusted outer
SHA-256. The manifest is a checksum identity, not a signature. A digest obtained
from an untrusted sender does not establish trust in the receipt.

Import creates a unique private `0700` directory below an existing real parent.
The result includes `status="ready_for_fresh_host"`, `workspace`, an absent
`fresh_db` path ending in `fresh-host.sqlite`, `request_path`, `request`, and
`upstream`. Pass the returned request without path edits to a fresh Host using
that workspace, a new database, and a new owner session. The user must inspect
and confirm the new proposal: `confirmation_required=true` and
`approval_inherited=false`. Old proposal digests and confirmations convey no
new authority. Before confirming in the new Host, the caller should compare
its proposal view's bound input SHA-256 with `prepared["upstream"]["artifact_sha256"]`.
Import is a point-in-time preflight; the Host checks its current source again.
The preflight and later confirmation are separate calls, not atomic authorization.
The upstream operation/run and artifact digest are external
evidence links, not native lineage in the new database.

The request is derived entirely from the checked response and current packet.
Its input is `artifact.csv`; its output is the safe ASCII CSV basename chosen by
the caller. Encoding is `utf-8-sig` when the actual artifact begins with a UTF-8
BOM, otherwise `utf-8`. Encoding, delimiter, capability, constraints, and every
execution field are included in the draft's requirement mappings. An unrelated
old receipt draft is never copied. `preflight.json` is written last, after
materialized evidence and the request have been checked. A failure removes only
the newly created workspace.

The bundle has exactly seven flat ZIP_STORED roles: `manifest.json`,
`receipt.json`, `source.csv`, `artifact.csv`, `packet.json`, `expected-step.json`,
and `response.json`. Optional `snapshot.sqlite` and `snapshot-manifest.json`
always occur together, making nine roles. Imported `snapshot.sqlite` is owner-read
only (`0400`) to prevent accidental modification; the new Host database path is
still absent and is not assigned snapshot permissions. SQLite uses the existing consistent
backup and cold integrity verification APIs. It is byte and integrity evidence;
this API does not authenticate RPE SQL rows, migrate an old database, or open an
old database with HostAPI.

Limits are 16 MiB per CSV, 8 MiB for receipt JSON, 64 KiB per other JSON,
64 MiB for SQLite, 128 MiB total payload, and 129 MiB for the outer archive.
Regular bounded files and stable reads are required. Symlink paths, duplicate
JSON fields, duplicate or colliding role names, unexpected roles, links,
directories, devices, encryption, unsupported compression, CRC failures,
truncation, and digest/size changes are rejected. Before ZIP parsing, its fixed
end record must declare 7 or 9 entries and a central directory of at most
16 KiB. Central and local member extra fields must be empty. Member versions
requiring ZIP64 and local size sentinels are rejected, including local ZIP64
under an ordinary end record. This fixed format excludes ZIP64, archive comments,
prepended/trailing data, and multiple disks; it is not a general archive extractor.
Input bytes are captured into
private staging before evidence verification. Output names reject separators,
reserved role names, and Windows device basenames.

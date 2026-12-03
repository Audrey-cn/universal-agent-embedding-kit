# Bind current CSV encoding when calling the Host

The four-field CSV intent plan carries business parameters. The caller must also bind the current file's encoding and delimiter when adapting its steps to a Host operation. Structural source preflight accepts UTF-8 CSV with or without a BOM; that check does not add Host execution options to the semantic plan.

For a UTF-8 CSV with a BOM, include `encoding="utf-8-sig"` and `delimiter=","` in both the execution parameters and the trusted qualification options for each step. Carry the encoding through intermediate outputs. Rebind the actual current source bytes and obtain fresh confirmation for every operation.

The 2026-12-02 coverage trial omitted the encoding option, so two filter-first BOM deliveries were refused before approval. A separate recorded replay explicitly bound the encoding and delivered all eighteen files correctly with independent SQL checks and thirty-six new confirmations. The original failed first attempts remain failed; the replay made no new model call and does not establish a complete Token reduction.

Use [prepare/complete](csv-intent-flow.md) to manage intent/cache state. Keep actual transport receipts in the caller's attempt ledger. When stopping a benchmark, request a stop between calls and drain in-flight calls to their receipts rather than interrupting transport.

## Independent qualification

The subsequent frozen 2026-12-02 qualification used three new synthetic business goals and nine new sources. Both arms delivered all nine files correctly on the first attempt, with thirty-six fresh Host confirmations/runs. The two A interpretations per goal were independent. Including initial planning, model sessions fell from nine to three and observed Token from 6,136 to 2,065 (66.35%). All twelve native model receipts were complete; the old interrupted trial remains unchanged.

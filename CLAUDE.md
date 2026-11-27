# Universal Agent Embedding Kit (UAEK) — Contributor & Agent Guide

Project type: `python` (`>=3.11`). Self-contained repository with no external workspace dependencies.

## Quick Verification

Before opening a PR or committing changes, run the standard verification gate:

```bash
bash scripts/setup.sh --verify
```

Or run checks individually inside your virtual environment:

```bash
ruff check src api mcp tests
mypy src api mcp
python -m pytest -q
```

## MCP Server Integration

UAEK exposes a stdio MCP server (`uaek-mcp`) with 9 tools (`uaek_verify`, `uaek_effort`, `uaek_workflow_create/add_task/execute`, `uaek_memory_add/query/delete/compress`).
See [`docs/guides/mount-recipes.md`](docs/guides/mount-recipes.md) for host configuration recipes (Claude Code, Hermes, or any standard MCP client). Set `UAEK_MCP_IDLE_TIMEOUT=0` when the host manages the server lifecycle.

## Evidence Discipline

- Any new or changed headline metric must declare its rung on the evidence-strength ladder (`①`–`⑤`) and state honest caveats.
- Companion local deterministic execution & approval kernel: [Audrey-cn/rpe-harness](https://github.com/Audrey-cn/rpe-harness).

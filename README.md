<div align="center">

<img src="docs/banner.svg" alt="UAEK — Universal Agent Embedding Kit" width="100%">

<br/>

**Evaluate agent outputs with executable tests. See which tasks passed, what failed and which results are comparable. Use UAEK from the CLI, an HTTP API or MCP.**

<br/>

[![CI](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml)
[![License: MITNC-1.0](https://img.shields.io/badge/license-MITNC--1.0-red.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.3.0.dev1-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-950%2B%20passing-brightgreen.svg)](#status)
[![Ruff](https://img.shields.io/badge/lint-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[Quickstart](#-quickstart) · [Evidence](#-honest-evidence) · [Methodology](#-the-methodology-is-the-product) · [Roadmap](#-roadmap) · [Contributing](CONTRIBUTING.md) · [中文](README.zh.md)

</div>

---

## Why does 9/10 count as a partial result?

In [this recorded Mimo run](benchmarks/results/capability-runs/mimo_code-capability-run.json), nine coding tasks passed and `is_palindrome` timed out after 120 seconds. UAEK keeps the nine passes and marks the run `partial`. A provider needs all ten tasks to count as `graded_live`. Three of the four providers met that threshold.

[Inspect the results locally](#-quickstart) without an API key. The [evidence table](#-honest-evidence) separates observed results from estimates.

<details>
<summary><strong>Origin &amp; Reference Model Background</strong></summary>

UAEK started as a study of what made a frontier agent built on Anthropic's Claude Fable 5 effective (Fable 5 has since been succeeded by Fable 5.1), working from the hypothesis that **much of the advantage came from engineering, not just the model**.

Claude Fable 5 was released on 2026-06-09, temporarily paused for U.S. export-control compliance on 2026-06-12, and restored globally on 2026-07-01. Its current lifecycle status is **Active (legacy)**; Fable 5.1 has succeeded it, and Anthropic's documented commitment means Fable 5 will not be retired before 2027-06-09. Sources: [Redeploying Fable 5](https://www.anthropic.com/news/redeploying-fable-5) and the [Fable 5 model overview](https://platform.claude.com/docs/en/models/fable-5/overview).

</details>

## 🚀 Quickstart

Use Python 3.11 or later. The Bash commands below install the core dependencies from source.

```bash
git clone https://github.com/Audrey-cn/universal-agent-embedding-kit.git
cd universal-agent-embedding-kit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
uaek capability matrix
```

Look for `mimo_code  partial  9/10` and three `graded_live  10/10` rows. The command reads the bundled results locally. It makes no model calls and runs no new evaluations.

- For development, run `bash scripts/setup.sh --verify` to install the `dev` extra and run Ruff, mypy and pytest.
- For sentence-transformers, run `uv sync --locked --extra memory` at the repository root. Add `--extra dev` to keep development tools installed. Reading the matrix requires neither extra nor model weights.
- [CI](.github/workflows/ci.yml) audits the core and all-extras exports of [uv.lock](uv.lock) separately. The pip command above resolves the ranges in [pyproject.toml](pyproject.toml).

**Mount it into your agent:** Claude Code, Hermes, any MCP client, or raw
JSON-RPC — copy a recipe from [docs/guides/mount-recipes.md](docs/guides/mount-recipes.md).

## 🧩 What's inside

| Component | Module | What it does |
|-----------|--------|--------------|
| 🛡️ Universal verification | `src/verify`, `src/adversarial_verification.py` | execution-grounded, **adversarial** (not self-graded) checks |
| 🧠 Adaptive context manager | `src/context_management.py` | relevance filtering + compression vs context rot |
| 🎚️ Effort dispatch | `src/effort` | classify a task → right-size the effort |
| 💰 Cost model | `src/cost_model.py` | cache-aware cost accounting (prompt/KV cache) |
| 🎯 Real-scenario benchmark | `src/scenario_benchmark.py` | multi-dimensional scoring (catches regressions a pass/fail misses) |
| 🔌 Cross-platform capability | `src/capability_matrix.py` | drive + objectively grade real agent platforms |
| 📚 Evidence contracts | `src/evidence` | multi-sample, cost, session, and comparable-baseline validation |
| 🔧 Workflow / memory / skills / harness | `src/workflow`, `src/memory`, `src/skills`, `src/harness` | orchestration primitives |

Exposed three ways: **CLI** (`uaek`), **HTTP API** (`api/`), and **MCP server** (`mcp/`) — mount
recipes for real hosts are in [`docs/guides/mount-recipes.md`](docs/guides/mount-recipes.md). See the
[`0.3 support matrix`](docs/support-matrix.md) for supported versus experimental capabilities.
Vector memory uses the built-in `SimpleBackend` by default.

For local deterministic execution, digest-bound human approval, and atomic cancel-vs-publish enforcement, pair UAEK with its companion execution kernel [**RPE-Harness**](https://github.com/Audrey-cn/rpe-harness).

## 🔬 Honest evidence

Every number below is the result of a deliberate **red-team round** (independent agents trying to prove each metric inflated) followed by **hardening** to a value that survives. Numbers came *down* in that process — that's the point. Each is tagged with its rung on the evidence ladder.

| Dimension | Result | Rung | Honest caveat |
|-----------|--------|:----:|---------------|
| Self-grading cheating rate | naive ~60–71% → **adversarial 0%** (target <10%) | ③ | scoped to this corpus + generator, **not** a proof of impossibility |
| Context utilization | adaptive **0.85** expected acc. @70% util vs naive 0.57 | ③ | live needle test recalled 6/6 @31K tokens — validates retrieval, not the adaptive advantage live |
| Cost reduction | modeled −43% (−49% w/ 1h tier); warm live spot-check **−82%, 92% hit** | ④ partial | warm-only best case; a fully-cold session is modeled **22% more expensive** than baseline |
| Real-scenario benchmark | multi-dimensional; flags a feature-complete-but-**regressing** solution | ③ | 40 scenarios / 38 categories — not yet 100+ live multi-hour sessions |
| Cross-platform matrix | **3/4** providers pass the full graded live suite; partial Mimo evidence retained | ④ partial | full-suite means 10/10 tasks; Mimo's 9/10 evidence is not counted as graded-live success |

<a id="status"></a>**Gates:** tests pass · ruff + mypy clean · global and supported-module coverage floors enforced · audit semantics pass locally. See the [latest `main` CI runs](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml?query=branch%3Amain); fixed run provenance lives in [`VERIFICATION_SCORECARD.md`](VERIFICATION_SCORECARD.md).

The 0.3 credential-free core validates multi-sample campaigns by actual backend family, separates
warm/mixed/cold cost cohorts and deterministic/live sessions, and rejects incomparable baselines.
CI fixtures prove those contracts only. The external thresholds remain open: three real backend
families with at least three samples per task, five real sessions per cost cohort, 100 live
sessions, and an approved comparable baseline.

## 🪜 The methodology is the product

The most reusable thing here isn't a metric — it's the discipline two practices enforce:

- **Evidence-strength ladder** — ① local benchmark → ② stress/adversarial → ③ real data → ④ live measurement → ⑤ external validation. "Improving" a metric means climbing the ladder, **never turning a knob**.
- **Red-team hardening** — before reporting a self-measured number, spawn independent agents to *prove it's inflated*, then harden until it survives.

See [`docs/methodology.md`](docs/methodology.md), the research framing in [`RESEARCH_PROPOSAL.md`](RESEARCH_PROPOSAL.md), and the operating procedure in [`SOP.md`](SOP.md) / [`EXECUTION_MANUAL.md`](EXECUTION_MANUAL.md).

For command execution across host boundaries, see [host-command evidence](docs/guides/host-command-evidence.md) for receipt, outcome, identity, retry, and historical-evidence limits.

## 🗺 Roadmap

Climbing the evidence ladder is the roadmap:

- [x] **0.3 credential-free evidence core** — schemas, validators, aggregation, CLI, audit index, and CI fixtures
- [ ] **Rung ④ → ⑤** — multi-provider / multi-sample live runs; remote-CI evidence beyond a single account
- [ ] **Real-scenario corpus** — grow from 40 deterministic scenarios toward 100+ live, multi-hour sessions
- [ ] **Cost, cold-path** — measure TTL-miss-heavy real sessions, not just warm ones
- [ ] **External baseline** — a reproducible baseline against the reference model (Fable 5, **Active (legacy)**) or a documented substitute
- [x] **Red-team hardening pass** — every headline metric attacked and hardened
- [x] **Source release packaging, CI gate, evidence archive** path

## 🤝 Contributing

[First PR · Test recovery time accounting](CONTRIBUTING.md#first-pr) · [Open starter tasks](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)


PRs and issues are welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md). The one non-negotiable: any metric you add or change must come with its **rung** and an **honest caveat**. Run `bash scripts/setup.sh --verify` (or `ruff check src api mcp tests && mypy src api mcp && pytest --cov=src --cov=api --cov=mcp`) before opening a PR. Security reports: [`SECURITY.md`](SECURITY.md).

## ⚠️ Limitations (read these)

- Benchmarks are **deterministic local models with live spot-checks**, not a large-scale live evaluation. Where a claim is modeled, it says so.
- Live measurements lean on a single dominant provider; multi-provider scaling and **external (rung-⑤) validation are open work**.
- The original reference model (Fable 5) is **Active (legacy)** and will not be retired before 2027-06-09, but this repo has **not yet rerun it as a direct baseline**; comparisons use documented figures and proxy validation, never a fabricated rerun.

## 📄 License

[MITNC-1.0](LICENSE) · [Changelog](CHANGELOG.md) · [中文版](README.zh.md)

I support open research. I oppose [Anthropic’s plan](https://www.anthropic.com/news/expanding-safeguards-ai-research) to block LLM pretraining research on its next public Opus model while exempting its internal research models.

Original work covered by [MITNC-1.0](LICENSE) is source-available. It does not meet the [Open Source Definition](https://opensource.org/osd). Under Section 2(c), independent users may choose their tools for their own non-Anthropic purposes. Section 2 still applies, including its ban on knowingly providing the work to excluded parties. See [scope and exceptions](LICENSE-SCOPE.md) and the [previous MIT license](https://github.com/Audrey-cn/universal-agent-embedding-kit/blob/f5e88b41df2029e0991c75adbaedb98151515f65/LICENSE).

---

## 🤝 Open Collaboration — Fork, Issues & PRs Welcome

This repository is openly developed and actively encourages **Forks, Issues, and Pull Requests**! Whether you want to adapt the kit to your own agent stack, add a new benchmark scenario, challenge a metric with red-team feedback, or submit a fix, jump right in:

- **Fork & build on it** — follow the terms for each file and preserve its notices.
- **Open an [Issue](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues)** — bug reports, new benchmark ideas, real-world session findings, and questions are all welcome.
- **Submit a [Pull Request](https://github.com/Audrey-cn/universal-agent-embedding-kit/pulls)** — small fixes, docs improvements, and new evidence-backed modules are all appreciated.

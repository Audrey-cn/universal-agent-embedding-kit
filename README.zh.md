<div align="center">

<img src="docs/banner.svg" alt="UAEK — Universal Agent Embedding Kit" width="100%">

<br/>

**用可运行的测试评估 Agent 的输出，把通过的任务、失败原因和评测范围放在一起。支持 CLI、HTTP API 和 MCP。**

<br/>

[![CI](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml)
[![License: MITNC-1.0](https://img.shields.io/badge/license-MITNC--1.0-red.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.3.0.dev1-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-950%2B%20passing-brightgreen.svg)](#状态)
[![Ruff](https://img.shields.io/badge/lint-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[快速开始](#-快速开始) · [诚实证据](#-诚实证据) · [方法论](#-方法论才是核心) · [路线图](#-路线图) · [贡献](CONTRIBUTING.md) · [English](README.md)

</div>

---

## 为什么 9/10 只算部分通过？

在[这次 Mimo 的原始记录](benchmarks/results/capability-runs/mimo_code-capability-run.json)里，十道编程题有九道通过，`is_palindrome` 等待 120 秒后超时。UAEK 保留九道题的结果，将本次运行标为 `partial`。只有十道题全部通过才计入 `graded_live`。四个平台中有三个达到这个门槛。

[在本地查看结果](#-快速开始)只需读取仓库里的记录，无需 API 密钥。想知道哪些结论可以推广到真实会话，请看[评测范围与限制](#-诚实证据)。

<details>
<summary><strong>项目起源与参考模型背景</strong></summary>

UAEK 始于对一个基于 Anthropic Claude Fable 5 的前沿 Agent 的研究（Fable 5 现已由 Fable 5.1 接替），出发点是一个假设：**它的竞争力很大程度来自工程架构，而不只是模型本身**。

Claude Fable 5 于 2026-06-09 发布，因美国出口管制于 2026-06-12 暂停开放，并于 2026-07-01 全球恢复。当前生命周期状态为 **Active (legacy)**；Fable 5.1 已接替，且按 Anthropic 的官方承诺，Fable 5 最早 2027-06-09 才会退役。官方来源：[Redeploying Fable 5](https://www.anthropic.com/news/redeploying-fable-5) 与 [Fable 5 model overview](https://platform.claude.com/docs/en/models/fable-5/overview)。

</details>

## 🚀 快速开始

使用 Python 3.11 或更高版本。下面以 Bash 为例，首次安装需下载核心依赖。

```bash
git clone https://github.com/Audrey-cn/universal-agent-embedding-kit.git
cd universal-agent-embedding-kit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
uaek capability matrix
```

输出中应有 `mimo_code  partial  9/10`，其余三行为 `graded_live  10/10`。这条命令汇总仓库中已有的记录，不会调用模型或发起新评测。

- 开发和测试可运行 `bash scripts/setup.sh --verify`，安装 `dev` 依赖并执行 Ruff、mypy 和 pytest。
- 需要 sentence-transformers 时，可在项目根目录运行 `uv sync --locked --extra memory`。需要同时保留开发工具时加上 `--extra dev`。矩阵命令无需模型权重或这些可选依赖。
- [CI 工作流](.github/workflows/ci.yml)分别审计 [uv.lock](uv.lock) 中核心依赖和包含全部可选项的依赖集合。上面的 pip 命令使用 [pyproject.toml](pyproject.toml) 声明的版本范围。

**挂载进你的 Agent:** Claude Code、Hermes、任意 MCP 客户端或裸 JSON-RPC —— 直接复制 [docs/guides/mount-recipes.md](docs/guides/mount-recipes.md) 里的现成配方。要旨:UAEK 是纪律层,大脑仍是宿主模型。

## 🧩 组件概览

| 组件 | 模块 | 作用 |
|------|------|------|
| 🛡️ 通用验证 | `src/verify`, `src/adversarial_verification.py` | 执行级、**对抗性**验证(不自评分数) |
| 🧠 自适应上下文 | `src/context_management.py` | 相关性过滤 + 压缩,对抗上下文腐烂 |
| 🎚️ Effort 调度 | `src/effort` | 分类任务 → 分配合理推理量 |
| 💰 成本模型 | `src/cost_model.py` | Cache 感知的成本核算 |
| 🎯 真实场景基准 | `src/scenario_benchmark.py` | 多维评分,抓 pass/fail 漏掉的回归 |
| 🔌 跨平台能力矩阵 | `src/capability_matrix.py` | 驱动并客观评分真实 Agent 平台 |
| 📚 证据契约 | `src/evidence` | 多样本、成本、会话与可比 baseline 校验 |
| 🔧 工作流 / 记忆 / 技能 / Harness | `src/workflow`, `src/memory`, `src/skills`, `src/harness` | 编排原语 |

三种暴露方式:**CLI**(`uaek`)、**HTTP API**(`api/`)、**MCP 服务器**(`mcp/`)——接入真实宿主的具体配方见 [`docs/guides/mount-recipes.md`](docs/guides/mount-recipes.md)。稳定能力与实验能力的边界见 [`0.3 支持矩阵`](docs/support-matrix.md)。
向量记忆默认使用内置的 `SimpleBackend`。

## 🔬 诚实证据

下表每个数字都经过一轮**红队**(独立 Agent 试图证明它虚高)再**加固**到扛得住的值。这个过程里数字是*往下走*的 —— 这正是重点。每项都标注了它在证据阶梯上的档位。

| 维度 | 结果 | 档位 | 诚实注记 |
|------|------|:----:|----------|
| 自评分作弊率 | naive ~60–71% → **对抗 0%**(目标 <10%) | ③ | 限于此语料 + 生成器,**不是**不可能性证明 |
| 上下文利用率 | 自适应 **0.85** 期望准确率 @70% 利用率 vs naive 0.57 | ③ | live needle 测试 31K tokens 召回 6/6 —— 验证的是检索,不是自适应优势的 live 证明 |
| 成本降低 | 建模 −43%(1h 档 −49%);warm live 抽检 **−82%,命中 92%** | ④ partial | warm-only best case;全冷会话建模结果比 baseline **贵 22%** |
| 真实场景基准 | 多维评分;能标出"功能齐全但**有回归**"的解 | ③ | 40 场景 / 38 类别 —— 还不是 100+ live 多小时会话 |
| 跨平台矩阵 | **3/4** 平台通过全套 graded live 任务;Mimo partial 证据保留 | ④ partial | 全套通过指 10/10;Mimo 的 9/10 证据不计为 graded-live 成功 |

<a id="状态"></a>**门禁:** 测试通过 · ruff + mypy 全绿 · 全局与核心模块覆盖率下限 · 本地 audit 语义门禁通过。最新状态见 [`main` CI 运行记录](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml?query=branch%3Amain)；固定运行出处见 [`VERIFICATION_SCORECARD.md`](VERIFICATION_SCORECARD.md)。

0.3 无凭据核心已经能按真实 backend family 聚合多样本 campaign，分离 warm/mixed/cold
成本 cohort 与 deterministic/live 会话，并拒绝不可比 baseline。CI fixtures 只证明契约，
不是真实 provider 或外部证据。外部门槛仍是：3 个真实 backend family、每任务每 backend
至少 3 个样本、每种成本 cohort 5 个真实会话、100 个 live 会话，以及获批的可比 baseline。

## 🪜 方法论才是核心

这里最可复用的不是某个指标,而是两条实践强制的纪律:

- **证据强度阶梯** —— ① 本地基准 → ② 压力/对抗 → ③ 真实数据 → ④ 实时测量 → ⑤ 外部验证。"提升"一个指标意味着**往阶梯上爬**,**而不是去拧旋钮**。
- **红队硬化** —— 报告一个自测数字前,先派独立 Agent *证明它虚高*,再加固到它扛得住为止。

详见 [`docs/methodology.md`](docs/methodology.md)、研究框架 [`RESEARCH_PROPOSAL.md`](RESEARCH_PROPOSAL.md),以及操作手册 [`SOP.md`](SOP.md) / [`EXECUTION_MANUAL.md`](EXECUTION_MANUAL.md)。

跨宿主执行命令时，参见[宿主命令证据指南](docs/guides/host-command-evidence.md)，区分回执、实际结果、身份、重试与历史证据边界。

## 🗺 路线图

往证据阶梯上爬,就是路线图:

- [x] **0.3 无凭据证据核心** —— schema、校验器、聚合、CLI、audit index 与 CI fixtures
- [ ] **档位 ④ → ⑤** —— 多 provider / 多采样 live 运行;超出单账户的远端 CI 证据
- [ ] **真实场景语料** —— 从 40 个确定性场景扩到 100+ live 多小时会话
- [ ] **成本·冷路径** —— 测 TTL-miss 为主的真实会话,而不只是 warm 会话
- [ ] **外部基线** —— 针对参考模型(Fable 5，**Active (legacy)**)或有记录的替代模型,建立可复现的基线
- [x] **红队硬化轮** —— 每个头条指标都被攻击并加固
- [x] **源码发布包、CI 门禁、证据归档**路径

## 🤝 贡献
[第一次贡献](CONTRIBUTING.md#first-pr) · [可认领任务](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)　失败后重试，未记录的人工时间能否与实测零秒区分？用合成账本补测试，无需模型。


欢迎 PR 和 issue —— 见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。唯一不可破的规矩:任何新增或改动的指标,都必须带上它的**档位**和**诚实注记**。提 PR 前请跑 `bash scripts/setup.sh --verify`(或 `ruff check src api mcp tests scripts && mypy src api mcp && pytest`)。安全问题报告见 [`SECURITY.md`](SECURITY.md)。

## ⚠️ 已知局限(请务必读)

- 基准是**确定性本地模型 + 实时抽检**,不是大规模 live 评测。凡是建模得出的结论都已注明。
- 实时测量主要依赖单一 provider;多 provider 扩展与**外部(档位 ⑤)验证仍是未完成工作**。
- 原始参考模型(Fable 5)当前为 **Active (legacy)**，最早 2027-06-09 才会退役；但本仓库**尚未用它重跑直接基线**。对比使用公开记录数字 + proxy 验证，绝不伪造重跑。

## 📄 许可证

[MITNC-1.0](LICENSE) · [Changelog](CHANGELOG.md) · [English README](README.md)

我支持开放研究，反对 [Anthropic 的这项计划](https://www.anthropic.com/news/expanding-safeguards-ai-research)。它将从下一款公开发布的 Opus 开始，限制用户借助模型开展大语言模型预训练研究，同时豁免内部研究模型。

原创部分按 [MITNC-1.0](LICENSE) 公开源码，适用范围见下文。该许可不符合 [OSI 开源定义](https://opensource.org/osd)。根据第 2(c) 条，独立用户可以为自己与 Anthropic 无关的用途自选工具。第 2 条仍然适用，包括不得在明知对方属于排除对象的情况下向其提供本作品。详见[适用范围与例外](LICENSE-SCOPE.md)及[此前的 MIT 许可](https://github.com/Audrey-cn/universal-agent-embedding-kit/blob/f5e88b41df2029e0991c75adbaedb98151515f65/LICENSE)。

---

## 🤝 开放协作：欢迎 Fork、提 Issue 与 PR

本仓库保持开放心态，非常欢迎各位开发者 **Fork 二次开发、提 Issue 交流或提交 Pull Request**！无论你是想把它嵌入自己的 Agent 技术栈、补充新的基准场景、对现有指标提出红队质疑，还是贡献修复与文档，都非常欢迎：

- **欢迎 Fork** —— 请按各文件适用的许可改造和集成，保留相关声明。
- **欢迎提 [Issue](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues)** —— Bug 反馈、新评测想法、真实会话实测报告与使用疑问都会认真阅读。
- **欢迎提 [PR](https://github.com/Audrey-cn/universal-agent-embedding-kit/pulls)** —— 从细节修复、文档完善到带证据档位的新模块，统统欢迎！

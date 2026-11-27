<div align="center">

<img src="docs/banner.svg" alt="UAEK — Universal Agent Embedding Kit" width="100%">

<br/>

**模型无关、可嵌入的 Agent 增强套件 —— 为任意 Agent 平台补上更强的验证、上下文管理、Effort 调度、记忆与工作流;配套一套基准,只守一条规矩:报告扛得住攻击的数字,而不是好看的数字。**

<br/>

[![CI](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/universal-agent-embedding-kit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.3.0.dev1-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-950%2B%20passing-brightgreen.svg)](#状态)
[![Ruff](https://img.shields.io/badge/lint-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[快速开始](#-快速开始) · [诚实证据](#-诚实证据) · [方法论](#-方法论才是核心) · [路线图](#-路线图) · [贡献](CONTRIBUTING.md) · [English](README.md)

</div>

---

## 🎯 UAEK 适合什么场景？能给你带来什么好处？

当你日常使用 **Claude Code、Hermes、Codex 或自研 MCP/API Agent** 时，很快会遇到三个最现实的痛点：**简单任务也在烧高价推理、长对话越聊越降智、以及模型自己给自己打分总说“已完成”。**

**UAEK** 是一个可嵌入*任意*模型与 Agent 宿主的工程增强层（支持 **CLI**、**HTTP API** 与 **MCP Server** 三种接入方式），直接解决这三个高频问题：

- **💰 省预算（Effort 动态路由 + 缓存感知成本模型）**——不再把最贵、最重的推理砸在简单任务上。UAEK 自动评估任务复杂度匹配合适力度（`src/effort`），并用真实 Prompt/KV Cache 账本核算热/冷成本（`src/cost_model.py`，建模降本 −43% / 热缓存实测抽检 −82%，同时诚实提示纯冷启动可能更贵）。
- **🛡️ 防自评作弊（执行级对抗验证）**——别再问模型“你觉得自己做对了吗？”。UAEK 用独立执行级对抗校验取代模型自评（`src/verify`、`src/adversarial_verification.py`），在基准集上把自评作弊率从 ~60–71% 压到 **0%**。
- **🧠 抗上下文腐烂 + 跨平台客观对比**——长会话按相关性自动筛选压缩上下文，防止精度衰减（`src/context_management.py`）；配套跨平台能力矩阵（`src/capability_matrix.py`）和**证据强度阶梯（`①`–`⑤`）**，所有指标经过红队攻击并摊开说明适用边界。

> **什么时候该用 UAEK？** 当你想 1 分钟给现有 Agent 挂上验证 / 力度路由 / 记忆 / 工作流 MCP 工具、横向对比不同模型与宿主的真实表现，或算清 Prompt Cache 成本账本时直接接入即可。*（如果你还需要本地确定性文件执行与不可绕过的人工审批内核，推荐搭配姊妹项目 [**RPE-Harness**](https://github.com/Audrey-cn/rpe-harness)。）*

<details>
<summary><strong>项目起源与参考模型背景</strong></summary>

UAEK 始于对一个基于 Anthropic Claude Fable 5 的前沿 Agent 的研究（Fable 5 现已由 Fable 5.1 接替），出发点是一个假设：**它的竞争力很大程度来自工程架构，而不只是模型本身**。

Claude Fable 5 于 2026-06-09 发布，因美国出口管制于 2026-06-12 暂停开放，并于 2026-07-01 全球恢复。当前生命周期状态为 **Active (legacy)**；Fable 5.1 已接替，且按 Anthropic 的官方承诺，Fable 5 最早 2027-06-09 才会退役。官方来源：[Redeploying Fable 5](https://www.anthropic.com/news/redeploying-fable-5) 与 [Fable 5 model overview](https://platform.claude.com/docs/en/models/fable-5/overview)。

</details>

## 🚀 快速开始

> 需要 **Python 3.11+**。从源码安装(暂未发布到 PyPI)。

**一行搞定(clone + 虚拟环境 + 安装 + 门禁):**

```bash
git clone https://github.com/Audrey-cn/universal-agent-embedding-kit.git
cd universal-agent-embedding-kit
bash scripts/setup.sh --verify # 创建 .venv、安装依赖、跑 ruff + mypy + 测试
```

**或手动安装:**

```bash
git clone https://github.com/Audrey-cn/universal-agent-embedding-kit.git
cd universal-agent-embedding-kit
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
```

**试一下:**

```bash
uaek --help
uaek benchmark --suite adversarial   # 自评分作弊率证据
uaek capability matrix               # 跨平台真实任务评分矩阵
uaek evidence --help                 # 校验/聚合 0.3 证据契约
uaek audit --output -                # 完整审计报告(JSON 输出到 stdout)
python -m pytest -q                  # 完整测试套件
```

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
向量记忆使用内置 `SimpleBackend`；仅在需要可选的 sentence-transformers 嵌入时安装 `uaek[memory]`。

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

## 🗺️ 路线图

往证据阶梯上爬,就是路线图:

- [x] **0.3 无凭据证据核心** —— schema、校验器、聚合、CLI、audit index 与 CI fixtures
- [ ] **档位 ④ → ⑤** —— 多 provider / 多采样 live 运行;超出单账户的远端 CI 证据
- [ ] **真实场景语料** —— 从 40 个确定性场景扩到 100+ live 多小时会话
- [ ] **成本·冷路径** —— 测 TTL-miss 为主的真实会话,而不只是 warm 会话
- [ ] **外部基线** —— 针对参考模型(Fable 5，**Active (legacy)**)或有记录的替代模型,建立可复现的基线
- [x] **红队硬化轮** —— 每个头条指标都被攻击并加固
- [x] **源码发布包、CI 门禁、证据归档**路径

## 🤝 贡献

欢迎 PR 和 issue —— 见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。唯一不可破的规矩:任何新增或改动的指标,都必须带上它的**档位**和**诚实注记**。提 PR 前请跑 `bash scripts/setup.sh --verify`(或 `ruff check src api mcp tests scripts && mypy src api mcp && pytest`)。安全问题报告见 [`SECURITY.md`](SECURITY.md)。

## ⚠️ 已知局限(请务必读)

- 基准是**确定性本地模型 + 实时抽检**,不是大规模 live 评测。凡是建模得出的结论都已注明。
- 实时测量主要依赖单一 provider;多 provider 扩展与**外部(档位 ⑤)验证仍是未完成工作**。
- 原始参考模型(Fable 5)当前为 **Active (legacy)**，最早 2027-06-09 才会退役；但本仓库**尚未用它重跑直接基线**。对比使用公开记录数字 + proxy 验证，绝不伪造重跑。

## 📄 许可证

[MIT](LICENSE) · [Changelog](CHANGELOG.md) · [English README](README.md)

---

## 🤝 开放协作：欢迎 Fork、提 Issue 与 PR

本仓库保持开放心态，非常欢迎各位开发者 **Fork 二次开发、提 Issue 交流或提交 Pull Request**！无论你是想把它嵌入自己的 Agent 技术栈、补充新的基准场景、对现有指标提出红队质疑，还是贡献修复与文档，都非常欢迎：

- **欢迎 Fork** —— 在 MIT 协议下自由改造、扩展或集成到你自己的工程中。
- **欢迎提 [Issue](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues)** —— Bug 反馈、新评测想法、真实会话实测报告与使用疑问都会认真阅读。
- **欢迎提 [PR](https://github.com/Audrey-cn/universal-agent-embedding-kit/pulls)** —— 从细节修复、文档完善到带证据档位的新模块，统统欢迎！

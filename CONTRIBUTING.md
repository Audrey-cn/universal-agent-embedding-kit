# Contributing to UAEK

Thanks for your interest. UAEK is small and opinionated, and the one thing that
makes it worth existing is its **honesty discipline**. Contributions are welcome
as long as they keep that discipline intact.

## First PR

失败后重试，未记录的人工时间能否与实测零秒区分？用合成账本补测试，无需模型。

Use a fresh Python 3.12 virtual environment. Missing human time must stay unknown even when another attempt has a measured value. Keep these synthetic checks separate from claims about real savings.

[#8 · Distinguish missing recovery time from zero in task cost totals](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues/8) · [All open starter tasks](https://github.com/Audrey-cn/universal-agent-embedding-kit/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)

From the repository root, run the existing tests before editing [tests/unit/test_task_cost.py](tests/unit/test_task_cost.py).

```sh
python -m pip install -e ".[dev]"
python -m pytest -q tests/unit/test_task_cost.py
```

Check for a PR in progress, then add a focused test in a fork. Include the input, expected behavior, command and result in your PR. Use synthetic data and omit credentials and personal paths. English and Chinese are welcome.

## The one non-negotiable rule

> **Every metric you add or change must ship with its rung on the evidence ladder
> and an honest caveat.**

The evidence-strength ladder (see [`docs/methodology.md`](docs/methodology.md)):

| Rung | Strength | Means |
|:----:|----------|-------|
| ① | weakest | deterministic local benchmark |
| ② | | stress / adversarial test |
| ③ | | measured on real data |
| ④ | | live measurement against a real provider |
| ⑤ | strongest | external / third-party validation |

"Improving" a metric means **climbing the ladder** — collecting stronger evidence —
**never turning a knob** to make a local number look better. A number that goes
*down* after a red-team pass is a success, not a regression.

## Development setup

```bash
git clone https://github.com/Audrey-cn/universal-agent-embedding-kit.git
cd universal-agent-embedding-kit
bash scripts/setup.sh --verify # .venv + install + lint + format + mypy + pytest
```

## Before opening a PR

All gates must be green:

```bash
ruff check src api mcp tests scripts
ruff format --check src api mcp tests scripts
mypy src api mcp
pytest -q
```

- Add or update tests for any behavior change.
- If you touch a benchmark or a reported number, update
  [`VERIFICATION_SCORECARD.md`](VERIFICATION_SCORECARD.md) with the new value, its
  rung, and how it was measured.
- Keep claims in `README.md` / `README.zh.md` in sync, and never inflate them.

## Reporting bugs / ideas

Open an issue. For anything security-related, follow [`SECURITY.md`](SECURITY.md)
instead of filing a public issue.

## License

By contributing new original work covered by the [license scope](LICENSE-SCOPE.md),
you agree to license it under [MITNC-1.0](LICENSE). Identify any third-party
material in your PR and keep its original terms and attribution.

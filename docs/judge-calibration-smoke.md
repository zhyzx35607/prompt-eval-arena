# 人工评分校准端到端烟测

2026-12-10 使用仓库真实样本运行 `gpt-6.2-sol`（`Extract Careful`）评测，评测编号为 `2ad4524c-419c-4452-9881-23ee7de80673`，结果文件保存在 `/tmp/prompt-arena-judge-calibration-live/2ad4524c-419c-4452-9881-23ee7de80673.json`。评测生成于 `2026-12-10T11:25:52Z`，包含 `examples/cases/extraction.jsonl` 中的 `invoice-2041` 和 `invoice-4307`；两次模型调用均无 provider error，两个回答都逐字段匹配参考答案，且每条的六项自动检查全部通过。

随后用已保存的真实评测运行校准烟测：

```sh
python3 scripts/smoke_judge_calibration.py \
  /tmp/prompt-arena-judge-calibration-live/2ad4524c-419c-4452-9881-23ee7de80673.json
```

烟测不再调用模型，而是启动本地 HTTP API，逐样本、逐评分标准录入 12 条人工判断。执行代理逐项对照评分标准、模型回答和参考答案，6 项 JSON/字段检查均判为通过；记录中的人工复核备注说明了各项核对结果。这是按人工复核流程执行的评分，不是独立第二位标注。

API 汇总为 `reviewed_count=12`、`agreement_count=12`、`disagreement_count=0`、`agreement_rate=1.0`。分歧筛选返回 0 行；本次真实评测未观察到分歧，没有人为制造分歧。另由 `tests/test_judge_calibration_routes.py` 的真实 HTTP 路由测试覆盖非空分歧筛选，该测试包含一条一致和一条分歧评分。

导出接口返回的 CSV 已逐行逐字段核对并保存为 [`judge-calibration-live-smoke.csv`](judge-calibration-live-smoke.csv)：共 12 行，包含两个样本各自的六项评分标准；提示词版本、标准、输入、参考答案、模型回答、自动判断、人工判断、一致状态、备注和更新时间均可与评测及评分记录复核。

聚焦测试 `python3 -m pytest -q tests/test_judge_calibration_routes.py` 结果为 `1 passed`。烟测脚本还在提交 CSV 前验证评测 ID、模型、仓库样本输入、参考答案、模型回答和自动检查结果。

脱敏检查：归档 CSV 中邮箱、北美电话号码、SSN 和 13–19 位账号格式均未检出。`gitleaks protect --staged --redact` 未发现密钥。

# 人工评分校准端到端烟测

2026-12-10 使用仓库真实样本运行 `gpt-6.2-sol`（`Extract Careful`）评测，评测编号为 `2ad4524c-419c-4452-9881-23ee7de80673`，结果文件保存在 `/tmp/prompt-arena-judge-calibration-live/2ad4524c-419c-4452-9881-23ee7de80673.json`。评测生成于 `2026-12-10T11:25:52Z`，包含 `examples/cases/extraction.jsonl` 中的 `invoice-2041` 和 `invoice-4307`；两次模型调用均无 provider error，两个回答都逐字段匹配参考答案，且每条的六项自动检查全部通过。

随后用已保存的真实评测运行校准烟测：

```sh
python3 scripts/smoke_judge_calibration.py \
  /tmp/prompt-arena-judge-calibration-live/2ad4524c-419c-4452-9881-23ee7de80673.json
```

烟测不再调用模型，而是验证输入确实对应仓库样本，再通过本地 HTTP API 为两条记录录入人工“通过”及逐字段核对备注，读取一致率和分歧明细，并请求 CSV 导出。实际结果为 `PASS`：`annotated=2`、`comparable=2`、`agreed=2`、`disagreement=0`、`agreement_rate=1.0`。本轮没有观察到分歧。导出的 [`judge-calibration-live-smoke.csv`](judge-calibration-live-smoke.csv) 已逐行核对评测编号、模型、样本输入、参考答案、模型回答、自动/人工判断和备注，内容可复核。

聚焦测试 `python3 -m pytest -q tests/test_judge_calibration.py tests/test_judge_calibration_routes.py` 结果为 `3 passed`。

# 失败复盘工作台示例

`saved-results/11111111-2222-4333-8444-555555555555.json` 是一份包含两个失败回答的简短评测结果。原始案例位于 `cases.jsonl`。烟测针对原始输入和 `checks` 创建失败复跑包，评分检查不会被修复数据集中的编辑内容覆盖。

在仓库根目录运行端到端烟测：

```sh
python3 scripts/smoke-failure-workbench.py
```

烟测会在临时目录启动网页 API 和本地 OpenAI 兼容服务，读取已保存的评测及原始案例，核对两条失败回答的输入、输出和逐项评分，创建复跑包并导出 JSONL；随后预览、重新导入数据集，通过 `EvaluationRunner` 启动评测，并验证两条案例均通过。成功时会输出 JSON 摘要，其中 `failed_inputs_answers_and_checks_verified`、`case_pack_export_import_round_trip` 和 `passed_cases` 均为 `2`，以及本次生成的评测编号。整个流程不需要外部模型密钥或模型服务，也不会改写示例文件。

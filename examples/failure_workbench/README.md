# 失败复盘工作台示例

`saved-results/11111111-2222-4333-8444-555555555555.json` 是一份包含两个失败回答的简短评测结果。原始案例位于 `cases.jsonl`。

在仓库根目录运行端到端烟测：

```sh
python3 scripts/smoke-failure-workbench.py
```

烟测会启动网页 API 和本地 OpenAI 兼容服务，根据已保存的评测结果创建针对失败项的修复数据集，下载并重新加载其 JSONL 文件，然后通过 `EvaluationRunner` 运行评测。

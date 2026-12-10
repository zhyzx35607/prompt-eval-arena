# CSV 导入网页流程验证

日期：2026-12-10

## 真实模型浏览器烟测

2026-12-10 使用 Chromium 通过工作台页面运行 `scripts/smoke_dataset_import.py --config examples/openai-compatible.yaml --model gpt-6.2-sol --output .prompt-arena/dataset-import-smoke-r2`。模型配置指向可用的 OpenAI 兼容服务，服务凭据从环境变量读取。原创 CSV 包含 `willow-101`、`willow-102` 两条有效问答，以及一条空问题的 `willow-103`。

烟测通过：浏览器手动映射样本标识、问题和参考答案后，页面预览显示 2 条可导入、1 行失败；两条有效样本均收到非空的 `gpt-6.2-sol` 回答且无调用错误，前端显示“模型调用成功 2/2”。常规评测和数据集记录已保存，结果页重新打开后检查了两条已保存回答、问题和参考答案上下文；失败行 CSV 下载后只包含 `willow-103`。运行摘要位于 `.prompt-arena/dataset-import-smoke-r2/summary.json`，隔离的评测数据保存在同目录下的 `results` 中。烟测产物位于 git 忽略目录，没有纳入版本控制。

## 先前完整测试与构建（2026-12-09）

```text
UV_PROJECT_ENVIRONMENT=/tmp/venv uv run --with pytest pytest -q
71 passed in 38.80s

uv build
Successfully built dist/prompt_arena-1.0.0.tar.gz
Successfully built dist/prompt_arena-1.0.0-py3-none-any.whl
```

## 密钥与差异检查

全仓 gitleaks 扫描报告 3 项，均为 `src/prompt_arena/static/app.js` 中浏览器本地草稿存储键名的误报，没有凭据内容。本轮暂存差异通过 `gitleaks protect --staged --redact`，`git diff --check` 也通过。烟测输出位于 git 忽略目录中，没有纳入版本控制。

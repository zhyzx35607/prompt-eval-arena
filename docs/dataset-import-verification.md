# CSV 导入网页流程验证

日期：2026-12-09

`tests/test_dataset_import.py` 及提示词实验相关测试通过：

```text
/tmp/venv/bin/python -m pytest -vv -s --durations=5 tests/test_dataset_import.py tests/test_prompt_sweeps.py tests/test_prompt_revision.py
5 passed in 6.23s
```

Playwright Chromium 通过真实工作台页面执行了 `scripts/smoke_dataset_import.py`。原创 CSV 包含 `willow-101`、`willow-102` 两道有效问答和一条空问题行。页面预览显示 2 条可导入、1 行失败；导入后运行了 2 道题，下载的失败行 CSV 中保留 `willow-103`，结果页重新打开并查看了两道题的回答和上下文。结果摘要保存在 `.prompt-arena/dataset-import-browser-smoke/summary.json`。

本次浏览器流程使用本机确定性 OpenAI 兼容端点 `local-web-smoke` 返回回答，因此验证覆盖了真实网页上传、预览、导入、运行、失败行下载和结果查看，但不代表外部模型推理成功。使用仓库配置访问外部服务时，默认模型请求返回 HTTP 404（该模型不受当前账户组支持），`/models` 返回 HTTP 403；当前环境没有设置 `OPENAI_MODEL`。获得该服务支持的模型名称后，需要用它重跑 `scripts/smoke_dataset_import.py` 才能验证真实模型推理。

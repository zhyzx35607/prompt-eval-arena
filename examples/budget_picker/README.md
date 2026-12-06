# 预算评估器使用说明

预算评估器根据质量目标和请求预算比较 Prompt Arena 中已保存的评测结果。它使用案例已有的通过与未通过评分、服务提供方返回的令牌用量以及实测请求延迟。为确保分数可比，请在各次评测中使用相同的案例和评分检查项。

## 1. 保存真实评测

使用 `uv sync` 安装项目，然后通过真实模型服务运行内置案例。使用 Ollama 时，请先启动服务并获取示例模型：

```sh
ollama pull llama3.2
uv run prompt-arena run --config examples/ollama.yaml
```

使用 OpenAI 兼容服务时，请导出凭据并运行对应配置：

```sh
export OPENAI_API_KEY=...
uv run prompt-arena run --config examples/openai-compatible.yaml
```

对每种需要比较的模型配置分别运行一次，并保持案例和检查项相同。使用 Ollama 时，可设置 `PROMPT_ARENA_MODEL` 选择其他已安装的模型；使用 OpenAI 兼容配置时，可设置 `OPENAI_MODEL`，必要时还可设置 `OPENAI_BASE_URL`。评测结果默认保存在 `.prompt-arena/results`。这些操作会真实调用模型服务，可能产生费用。较早保存且没有令牌用量数据的评测仍可用于比较质量和延迟，但费用会显示为未知。

## 2. 选择配置

使用同一结果目录启动网页工作台。如果在同一个终端中运行了多个模型，打开工作台时请设置对应的模型变量，以确保页眉显示的配置准确；预算评估器会读取每次评测中保存的模型身份。

```sh
uv run prompt-arena serve --config examples/ollama.yaml
```

在“预算评估器”中选择已保存的评测，设置最低评分和请求预算，也可以按案例标签筛选。请按照字段旁标示的单位填写输入和输出价格。查看符合条件的配置、每 1,000 次代表性请求的预估费用以及实测延迟；选择并导出配置前，可以先检查相关案例。缺少令牌数量或价格时，费用会显示为未知，不会按零计算。

也可以根据已保存的 JSON 文件生成独立报告。请将示例价格替换为服务提供方当前的输入和输出价格，单位为每百万个令牌的美元价格。如果任一价格缺失，或任何案例缺少实测用量，命令会将费用标记为未知：

```sh
mkdir -p artifacts/budget-picker-runs
cp .prompt-arena/results/*.json artifacts/budget-picker-runs/
uv run python -m prompt_eval_arena.budget_picker \
  --runs artifacts/budget-picker-runs --min-score 0.8 --output /tmp/model-choice.html
```

添加 `--input-price-per-million PRICE --output-price-per-million PRICE` 可计算费用。添加 `--request-budget USD` 可要求每 1,000 次请求的预估费用不超过指定预算。

在浏览器中打开 `/tmp/model-choice.html`，查看推荐配置及其对应的案例结果。

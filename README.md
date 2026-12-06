# Prompt Arena

Prompt Arena 是一款本地运行的提示词与模型评测工作台。它可以调用 Ollama 或 OpenAI 兼容接口运行真实回答、检查评测结果，并对隐藏身份的双答案进行盲评。评测结果和盲评会话保存在本机，支持继续评审与导出。

## 安装与快速开始

安装 [uv](https://docs.astral.sh/uv/) 和 [Ollama](https://ollama.com/)，启动 Ollama 后获取示例模型：

```sh
ollama pull llama3.2
```

在仓库根目录安装项目并启动网页工作台：

```sh
uv sync
uv run prompt-arena serve --config examples/ollama.yaml
```

打开 <http://127.0.0.1:8000>。内置的六条发票案例和两个提取模板可以直接用于评测。点击运行后，排行榜按案例通过率和平均响应时间排列；在结果检查区可以逐条查看输入、回答和未通过的检查项。已保存的评测可以重新打开，也可以导出为离线可查看的 HTML。

模型评测会向配置的服务发送真实请求。Prompt Arena 不会生成或模拟模型回答；使用 Ollama 时，需要先启动 Ollama 并下载所选模型。

## 答案盲评

在顶部导航打开“答案盲评”，从已保存评测结果直接创建匿名比较。每道题取相同问题下已有的两份真实回答，随机放在左右两侧。投票前，页面和接口只提供问题、回答与左右标签，不提供模型身份。可以选择左侧更好、右侧更好、两者相当或跳过。投票自动保存，刷新或稍后从“已保存的盲评”继续；所有题目都作出选择后才能揭晓。

揭晓后可以查看各模型的胜、平、负和有效样本量，也能按评测案例标签查看不同问题类型下的偏好，并逐条核对原问题、回答和选择。跳过题目保留在记录中，但不计入模型胜负或样本量。CSV 可导出投票记录。小样本只反映本次题目和评审者的偏好，不代表客观能力排名。

无需密钥或模型服务即可体验完整流程。使用仓库中的原创中文回答集：

```sh
uv run prompt-arena serve --config examples/ollama.yaml
```

打开“答案盲评”，选择“载入中文示例”，再开始盲评。也可在盲评页导入包含 `title` 和 `pairs` 的 JSON 文件，每项包含 `question`、`answer_a`、`model_a`、`answer_b`、`model_b`，并可选填 `question_type`。导入已有答案、投票、揭晓和导出均为本地操作，不会再次调用模型。

旧版“盲审”功能仍可对已保存的多提示词评测，按正确性、实用性和偏好三个维度逐项投票。它使用单独的评测入口和示例数据：

```sh
uv run prompt-arena serve --config examples/blind_judging.yaml
```

在“已保存评测”中选择 2026 年 12 月 3 日的示例结果并进入盲审。完成每个维度的判断后可揭晓身份，并导出投票 JSON 和结果 HTML。

## OpenAI 兼容服务

设置 `OPENAI_API_KEY`，如有需要也可设置 `OPENAI_BASE_URL` 或 `OPENAI_MODEL`，然后启动：

```sh
uv run prompt-arena serve --config examples/openai-compatible.yaml
```

默认地址和模型使用 OpenAI 的聊天补全接口。请通过环境变量提供凭据，不要把密钥写入提交到仓库的配置文件。

Ollama 示例支持 `PROMPT_ARENA_PROVIDER`、`PROMPT_ARENA_BASE_URL`、`PROMPT_ARENA_MODEL`、`PROMPT_ARENA_API_KEY` 和 `PROMPT_ARENA_PORT` 环境变量。默认连接本机 11434 端口上的 Ollama，并在 8000 端口启动网页工作台。

## 自定义案例和模板

`examples/cases/extraction.jsonl` 内置六条发票抽取案例，覆盖不同日期格式、缺少到期日以及小计和税额干扰项。每个非空行是一个 JSON 对象，包含 `id`、输入对象 `input`、可选的参考答案 `expected` 和检查项数组 `checks`。支持 `exact`、`contains`、`regex` 和 `json_parse` 检查，例如：

```json
{"id":"invoice-1","input":{"text":"Invoice A-17 from Cedar, total $39.00"},"expected":{"invoice_number":"A-17"},"checks":[{"type":"json_parse"},{"type":"contains","expected":"A-17"}]}
```

所有检查项均通过时案例才算通过。`expected` 仅供查看，只有 `checks` 会影响评分。`exact` 会先去掉回答首尾空白再比较；`contains` 区分大小写；`regex` 搜索回答文本，可用 `ignore_case: true` 忽略大小写；`json_parse` 要求回答是有效 JSON，因此 Markdown 代码围栏会导致检查失败。

模板是 `examples/templates` 下可复用的 `.txt`、`.md` 或 `.prompt` 文件。`{{text}}` 等占位符读取案例输入中的字段，也支持 `{{customer.name}}` 这样的嵌套路径。占位字段缺失时，程序会在发送模型请求前停止并说明问题。编辑或增删模板后，工作台会在重新读取模板时加载改动。

使用其他数据集时，复制 `examples/ollama.yaml`，将 `cases` 指向 JSONL 文件，并将 `templates_dir` 指向模板目录。相对路径以启动 Prompt Arena 时所在目录为基准。默认结果以 JSON 保存到 `.prompt-arena/results`，HTML 报告为自包含文件。

## 跨轮对话评测

对话评测让多个候选提示词共享相同的用户轮次，同时为每个候选保留独立的系统提示词和助手历史。JSON 文件包含 `turns` 和 `candidates`，每一轮可以使用与常规案例相同的 `exact`、`contains`、`regex` 或 `json_parse` 检查。内置的[偏好与更正示例](examples/conversation_runs/preference_correction.json)会检查提示词能否记住“喜欢安静的早晨”，并遵循用户之后对时间的更正。

使用配置的模型运行支持场景：

```sh
uv run prompt-arena run-conversation --config examples/ollama.yaml \
  --scenario examples/conversation_scenarios/support.yaml \
  --variant 简洁版=examples/conversation_prompts/support_concise.txt \
  --variant 共情版=examples/conversation_prompts/support_empathetic.txt
```

每个提示词候选都会使用独立对话历史。重复传入 `--model` 可让相同提示词与多个配置模型组合运行。命令会输出对话结果编号。在网页工作台的“对话”页面中，也可以选择场景、编辑候选提示词并启动评测。已保存结果会展示并排对话记录、每轮检查、整体分数、测得的响应时间，以及服务端返回的令牌用量；未提供令牌用量的服务会显示为未报告。

场景文件是 `examples/conversation_scenarios` 目录下的 YAML 文件，必须包含唯一的 `id`、`title`、`system_prompt` 和至少一轮对话。每一轮包含 `id`、`user` 消息和一个或多个检查项。默认从该目录读取场景，也可以在配置中用 `conversation_scenarios_dir` 指定其他目录。

需要真实模型服务时，可以通过工作台相同的 HTTP 接口运行对话烟测：

```sh
python scripts/smoke-conversation-scenarios.py --config examples/ollama.yaml
```

脚本会运行两个支持场景的提示词候选，检查后续请求中是否包含此前轮次，并重新读取保存的结果，确认结果页包含模型实际回答。浏览器可用时还会打开 HTML 报告。添加 `--require-token-usage` 可要求服务返回令牌用量；添加 `--headless-open` 可在 Chromium 中打开并检查报告：

```sh
uv run --with playwright python scripts/smoke-conversation-scenarios.py --headless-open
```

指令遵循数据集可通过独立命令运行。重复 `--model` 可比较多个模型；`--judge` 会使用配置模型为每轮增加量表判断，`--judge-model` 可指定单独的评审模型：

```sh
uv run prompt-eval conversations run --config examples/ollama.yaml \
  --dataset examples/conversation_eval/instruction_following.json --model llama3.2 --judge
```

该 JSON 数据集包含有序用户轮次、客观检查、候选系统提示词和可选量表。复制文件即可编写其他评测。每次运行都会保存到配置的结果目录，并可在工作台中重新打开。

## 将回答保存为评测案例

打开已保存评测，在结果检查区选择案例，然后点击回答上的“加入数据集”。编辑器会把该回答作为预期答案并创建精确匹配检查。可编辑输入和预期答案、选择精确匹配/包含/正则/有效 JSON 检查、添加逗号分隔的标签，然后保存。新案例会追加到配置的 JSONL 数据集，并记录原评测来源；也可以从案例列表编辑已有案例。

使用案例列表上方的标签筛选器，可以选择部分案例进行网页评测。命令行也支持从历史结果克隆回答，并运行带标签的子集：

```sh
uv run prompt-arena cases clone-result --config examples/ollama.yaml \
  --evaluation-id 00000000-0000-0000-0000-000000000000 \
  --variant "Extract Concise" --case-id invoice-1 --tag regression
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" --template "Extract Careful" --tag regression
```

将示例评测编号和案例编号替换为实际值。重复传入 `--tag` 可筛选多个标签；默认选择匹配任意标签的案例，使用 `--tag-match all` 则要求案例包含全部所选标签。运行结果会包含评测编号以及选中的案例编号。

## 开发与检查

运行现有代码检查并构建项目：

```sh
uv run --with pytest pytest -q
uv build
```

基线烟测会启动本地免凭据聊天接口，通过工作台 API 创建基线、使用相同案例重新评测、打开比较结果并检查 Markdown 导出：

```sh
PYTHONPATH=src python3 scripts/regression_baseline_smoke.py
```

需要启动应用和真实模型服务时，可以运行完整浏览器流程：

```sh
uv run --with playwright playwright install chromium
uv run --with playwright python scripts/browser_smoke.py
```

答案盲评烟测会启动真实 Web 应用，从首页导航进入，载入免凭据的中文示例，完成投票、刷新续评、揭晓并核对逐题记录与 CSV 导出：

```sh
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/smoke_blind_voting.py
```

旧版盲审也有独立的免凭据浏览器烟测：

```sh
uv run --with playwright python -m prompt_eval_arena.blind_judging.smoke
```

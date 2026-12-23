# Prompt Arena 提示词评测工作台

Prompt Arena 是一款本地运行的提示词与模型评测工作台。它可以调用 Ollama 或 OpenAI 兼容接口运行真实评测、检查逐题评分，并对现有实验中的两组回答进行匿名偏好盲评。评测结果保存在本机，可继续查看、复核和导出。

## 快速入口

- **功能概览**：从下方的功能清单了解评测、对比、复核、重跑和报告能力。
- **安装**：准备 Python 3.10+、`uv`；运行本地模型示例时再安装并启动 Ollama。
- **一键体验（真实 Ollama）**：同步依赖后运行 `uv sync && uv run prompt-arena serve --config examples/ollama.yaml`，访问 `http://127.0.0.1:8000`。
- **离线回放 / 离线报告（无需模型和网络）**：使用仓库中的已保存评测 JSON 生成独立 HTML；报告只读取已有回答和评分，不执行模型推理，生成后可直接断网打开。

## 功能概览

- 用自定义案例和提示词模板运行真实模型评测，并查看逐题评分与响应时间。
- 在同一次评测中让多个提示词版本使用同一批案例，查看候选版本相对基线的逐样本评分变化，并筛出回归项、跳转查看样本详情。
- 按相同样本标识对齐两组已保存实验回答，隐藏模型与实验名称逐题选择偏好，完成后揭晓来源和胜率。
- 在真实实验中逐条并排比较两个提示词版本的回答与自动评分，选择 A 更好、B 更好或持平，保存后继续下一条，并在实验汇总查看人工偏好统计。
- 上传 CSV、JSON、JSONL 或 NDJSON 问答数据，映射问题、期望答案及可选样本标识（CSV 还可映射标签），预览并命名保存数据集；再从导入列表载入评测工作台并启动评测。
- 在实验结果中按模型汇总输入、输出令牌用量和费用估算，并按提示词版本比较成本；导出的实验报告也包含这些信息。
- 对同一模型和问题按多个温度重复生成回答，按温度查看回答、耗时和输出长度分布。
- 在模型选型页对照成功调用数、平均得分、实际耗时和按真实 token 用量估算的费用，并按最低得分、最高耗时与预算筛选。
- 从评测结果页导出独立 HTML 报告，查看实验摘要、主要得分、错误概况和逐题样本；文件可离线打开、筛选、搜索并打印归档。
- 在实验结果页查看提示词能力得分卡，按样本标签汇总综合得分、各维度表现、样本数和代表性失败项；点击维度或样本即可回到真实回答，并把人工评分结论计入统计。
- 在实验结果页按问题类型归类未通过回答，查看各类数量、占比和代表样本，并进入详情复核真实回答、评分与人工结论。
- 在评测结果页自动归纳失败原因，按组查看失败数量和代表案例，并展开核对原始样例与评分；没有失败样本时显示相应提示。
- 从首页已保存评测选择两次运行，或在结果详情跳转至“实验对比”页，并排查看共同样本的基线与候选均分、评分变化及逐题回答差异；案例集合不一致、评分依据缺失或不一致时会说明缺失项和均分计算口径，不修改原始评测结果。可按评分、失败类别或回答文本变化筛选，跳回原样本详情、导出当前差异清单，或下载可离线打开的 HTML 评审报告。
- 在“回归审查”页按降幅定位退步样本，逐字对照基线与候选回答，记录并修改每个样本的失败原因和处理记录，再按筛选结果导出 Markdown。
- 在并排审阅台按样本对照提示词或模型版本的回答与评分，保存复核状态和备注，并导出 CSV。
- 在实验结果、并排审阅和逐样本 A/B 页面为样本新增、修改或删除中文审阅备注，并按“有备注”或备注关键词筛选后重新打开样本。
- 将有争议的样本加入人工复核队列，集中查看真实回答和评分，记录胜者或平局。
- 从已保存评测中挑选一道或多道不满意的题目，或按执行错误和低分筛选样本，只重跑所选题目进行快速试验并对照前后回答；试跑结果单独保存，不替代原始全量评测。
- 从已保存评测按标签、失败类别或评分范围筛选样本，按指定数量预览随机或分层抽样结果，并保存为可继续评测的新数据集。
- 将验证过的提示词版本设为后续评测默认版本，或导出逐题对照报告。
- 保存评测、盲评、对话评测与提示词改写结果，刷新或重新打开后继续查看。

## 新功能简介

现在可以从已保存的评测中按执行错误或低分样本定向重跑，不必重新调用全量案例。使用 `evaluation rerun-failed` 并通过 `--errors`、`--below-score SCORE` 选择样本，必要时用 `--prompt-file` 指定修订后的提示词。两个筛选条件同时提供时按 OR 合并；低分阈值采用严格小于比较；没有命中样本时不会调用模型。重跑结果会独立保存，并保留来源评测、提示词版本和样本编号，方便与原结果逐样例对照。

## 安装与快速开始

### 安装

运行环境需要 Python 3.10 或更高版本。项目使用 `uv` 管理依赖，若要运行本地模型示例，还需要安装并启动 Ollama。评测结果默认保存在本机，不会自动上传到外部服务。

安装 [uv](https://docs.astral.sh/uv/) 和 [Ollama](https://ollama.com/)，启动 Ollama 后获取示例模型：

```sh
ollama pull llama3.2
```

### 一键体验（真实 Ollama）

在仓库根目录先同步依赖，再启动网页工作台：

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv"
uv sync
uv run prompt-arena serve --config examples/ollama.yaml
```

打开 <http://127.0.0.1:8000>。内置的六条发票案例和两个提取模板可以直接用于评测。点击运行后，排行榜按案例通过率和平均响应时间排列；在结果检查区可以逐条查看输入、回答和未通过的检查项。已保存的评测可以重新打开，并从结果页制作和下载离线分享报告。

### 离线回放与离线报告（无需模型和网络）

如果没有 Ollama，或只想检查已经保存的评测，可以用仓库附带的评测 JSON 生成并验证独立 HTML 报告。在依赖和本地 Chromium 已准备好的前提下，下面的烟测不连接模型服务、API key 或外部服务；它会从保存的评测读取内容，检查报告中的筛选、搜索和定位交互：

```sh
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_shareable_report.py \
  --evaluation examples/failure_workbench/saved-results/11111111-2222-4333-8444-555555555555.json
```

烟测生成的单文件 HTML 可在关闭工作台、断开网络后直接用浏览器打开。这里的“离线回放”是查看和导出已保存结果，不会离线重新调用模型；完整的报告内容与手动导出步骤见[导出离线分享报告](#导出离线分享报告)。

### 正式入口

项目的主命令是 `prompt-arena`。在仓库根目录同步依赖后，可使用以下正式入口：

```sh
# 启动网页工作台
uv run prompt-arena serve --config examples/ollama.yaml

# 运行一轮常规评测
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise"

# 按错误或低分样本定向重跑
uv run prompt-arena evaluation rerun-failed \
  --config examples/ollama.yaml \
  --evaluation-id EVALUATION_UUID \
  --variant "Extract Concise" \
  --errors --below-score 0.8
```

其中 `EVALUATION_UUID` 替换为已保存评测的编号。`prompt-eval-arena` 仍可作为兼容入口使用；新的网页、常规评测和失败样本重跑流程建议统一使用 `prompt-arena`。

### 一键运行

安装依赖后，可用一条命令启动本地网页工作台：

```sh
uv sync && uv run prompt-arena serve --config examples/ollama.yaml
```

这条命令需要 Ollama 已安装并运行，且已提前执行 `ollama pull llama3.2`；启动后访问 `http://127.0.0.1:8000`。如果只想验证失败样本重跑流程、不连接外部模型，可运行仓库自带的本地烟测：

```sh
uv sync && uv run python scripts/smoke_arena_failed_case_rerun.py
```

### 最小样例

先用内置发票案例完成一轮评测，再将输出的评测编号用于定向重跑。下面的命令会选择执行错误或得分低于 `0.8` 的样本，并使用 `fixed-prompt.txt` 中的新提示词：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise"

uv run prompt-arena evaluation rerun-failed \
  --config examples/ollama.yaml \
  --evaluation-id EVALUATION_UUID \
  --variant "Extract Concise" \
  --prompt-file fixed-prompt.txt \
  --errors --below-score 0.8
```

`fixed-prompt.txt` 使用 UTF-8 编码，内容格式与普通提示词模板相同。重跑只会执行命中的案例，并生成新的独立评测；原评测不会被覆盖。完整的参数说明、仓库脱敏样例和无命中行为验证见[按错误或低分重跑已保存评测样本](#按错误或低分重跑已保存评测样本)。

## 本地预览提示词请求

在仓库根目录安装项目依赖后，可直接复制运行以下命令预览一条样例请求：

```sh
uv sync --frozen --no-dev
uv run --no-sync prompt-arena preview --config examples/ollama.yaml \
  --template "Extract Concise" --case-id invoice-2041
```

示例使用 `examples/ollama.yaml` 指定的案例文件 `examples/cases/extraction.jsonl` 和模板目录 `examples/templates`；其中，`examples/cases/extraction.jsonl` 含有编号为 `invoice-2041` 的发票样例，`examples/templates/extract_concise.txt` 是名为 `Extract Concise` 的模板。预览仅在本机读取这些文件并组装请求，不需要 API key，不需要启动 Ollama 或其他模型服务，也不会发送网络请求、创建评测结果目录或保存评测记录。

输出中的请求内容示例（为便于阅读，来源路径以仓库内相对路径表示）：

```json
{
  "source": {
    "config": "examples/ollama.yaml",
    "template": "examples/templates/extract_concise.txt",
    "cases": "examples/cases/extraction.jsonl"
  },
  "template_name": "Extract Concise",
  "case_id": "invoice-2041",
  "messages": [
    {
      "order": 1,
      "role": "user",
      "content": "Extract the invoice number, vendor, invoice date, due date, and total due from the text below. Return one JSON object with keys invoice_number, vendor, invoice_date, due_date, and total_due. Use YYYY-MM-DD dates and a number for total_due. Return JSON only; use null when a value is missing.\n\nNorthstar Office Supply\nINVOICE Invoice #: INV-2041\nIssued: November 4, 2026\nPayment due: December 4, 2026\nAmount due: $1,248.50\nPlease remit by the due date.\n"
    }
  ]
}
```

这与其他预览用途不同：网页或 `dataset import --dry-run` 预览的是导入字段和样例，不会展示模型请求；`sweep preview` 展示的是提示词组合、各案例的提示词文本和预计调用次数；失败复盘中的抽样预览则用于检查准备保存为新数据集的样例。这里显示的是单个样例经过模板替换后实际组装的请求消息，不执行评分。该命令仅支持普通单轮样例；多轮对话样例不能用此命令预览。

## 在同一次评测中比较提示词版本

在“提示词评测”的“选择案例和提示词”区域选择一批案例，添加至少两个提示词版本后点击“开始对比评测”。所有版本会使用相同的已选案例；若要单独观察提示词改动的影响，建议让各版本使用同一个模型。评测完成后，在结果页的“提示词版本对比”中选择基线和候选版本，查看汇总及各样本的评分变化。变化量为候选得分减去基线得分，负值表示回归；勾选“仅看回归”可聚焦退步样本，“交换版本”可反转比较方向。点击样本可回到本次评测的对应详情。

也可以从“已保存评测”重新打开结果继续比较。此功能读取同一次评测中已经保存的回答和自动评分，不会再次调用模型或改写评测记录；它与需要分别运行两次实验的“实验对比”不同。

下面的浏览器烟测使用仓库附带的脱敏演示评测 JSON（`examples/blind_judging/3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json`，含两版提示词结果和三条虚构发票样本）检查评分变化、回归筛选、样本详情跳转及原评测保留情况。该文件是演示数据，不是实际模型调用记录。脚本会启动真实应用 HTTP 服务，调用实际评测导入和查询路由，再用 Chromium 打开实际工作台页面；没有 mock 路由或模拟比较实现。此流程不需要外部模型服务，也不会现场调用模型。先安装项目依赖和 Chromium：

```sh
uv sync
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/smoke_prompt_comparison.py
```

烟测成功时会打印 JSON 摘要，其中逐条列出基线 / 候选得分和变化量，并验证三条样本使用相同编号、退步样本可跳转到失败评分项，以及刷新后原评测历史和文件字节均未改变。CI 使用同一烟测命令：`uv run --with playwright python scripts/smoke_prompt_comparison.py`。

## 逐条比较两个提示词的真实回答

1. 对同一数据集运行两个提示词版本。使用内置六条发票样例和 Ollama 时，可先启动 Ollama 并下载 `llama3.2`，再运行：

   ```sh
   uv run prompt-arena run --config examples/ollama.yaml \
     --template "Extract Concise" --template "Extract Careful"
   ```

   只想先审阅三条时，可重复指定样本编号，例如添加 `--case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015`。命令会打印评测编号；结果保存在 `examples/ollama.yaml` 配置的 `.prompt-arena/results/` 目录。

2. 在工作台打开刚保存的实验，或从顶部“并排审阅”入口进入；也可打开 <http://127.0.0.1:8000/side-by-side-review> 并选择该实验及两个不同版本。A、B 的左右位置由所选顺序决定。
3. 每条样本会显示实际输入、可用的参考内容、两版真实回答、已有自动评分和各项评分检查。选择“A 更好”“两者持平”或“B 更好”后，偏好会立即保存，并跳到下一条未审阅样本，页面统计随即更新。
4. 可用样本选择框或“上一条 / 下一条”返回并改判。每个样本在该实验的版本对中只计一票，改判会替换旧结论。页面顶部显示已审数量、A 获选数、B 获选数及持平数；人工偏好也会显示在实验汇总中。刷新审阅页会恢复当前样本和已保存判断。

人工偏好按实验和无序版本对保存在结果目录下的 `.side-by-side-review/`，切换 A、B 的左右顺序仍读取同一组记录。尚未判断的样本不计票。审阅只读取已保存的实验回答，不会重新调用模型，也不会改变已有自动评分。

## 导出离线分享报告

完成评测后，在结果页的“分享报告”区域选择要分享的模型 / 提示词版本，默认选中全部版本。点击“网页查看报告”可在新页面预览，点击“导出独立 HTML 报告”会保存名为 `prompt-arena-<评测编号>-report.html` 的文件。报告包含实验编号、运行时间、样本数、评分口径、数据集与筛选标签（结果中有记录时）、所选模型和提示词版本，以及主要得分、整体通过情况、错误概况和逐题输入、模型回答、检查项评分与响应时间。错误概况按提示词版本汇总失败样本数、请求错误数和失败评分项类型；打开逐题样本可复核具体错误及代表性回答。

在报告的“逐题回答与评分”区域，可按“通过”“未通过”或“未知”筛选结果，也可搜索样本编号、输入内容和模型回答。输入关键词后点击“定位样本”，或按回车键，会展开并滚动到第一个符合条件的样本。页面显示当前筛选结果数量，方便在评审时快速定位。

下载的单个 HTML 文件内含页面样式和筛选脚本，可直接用浏览器打开，无需登录本应用、启动评测工作台、网络连接或第三方服务。重新打开已保存的评测，也可以再次选择模型 / 提示词版本并导出。需要纸质或 PDF 归档时，在报告页面使用浏览器的“打印”功能，并按需选择纸张和方向。

可以用仓库中的已保存实验验证从结果页下载到离线打开的完整流程。烟测会启动工作台，在浏览器中下载报告，再通过禁用网络的独立浏览器上下文打开本地 HTML，并验证内容、筛选和定位交互；未指定输出目录时，文件写入临时目录：

```sh
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_shareable_report.py --evaluation examples/failure_workbench/saved-results/11111111-2222-4333-8444-555555555555.json
```

## 自动查看失败原因分组

在工作台打开一份已保存评测并进入结果页，即可在“失败原因分组”区域查看系统自动归纳的失败回答。每组会显示该原因对应的失败数量和最多 3 个代表案例，便于快速判断本次评测的主要失败模式；展开分组后，可查看代表样例的原始输入、模型回答、评分和完整检查项，也可点击“打开检查回答”跳转到结果页中的原始案例。没有未通过样本时，该区域会提示本次评测没有失败样本。

## 按问题类型查看失败回答

在工作台打开一份已保存评测后，结果页会汇总未通过回答的问题类型，显示各类数量、占全部未通过回答的比例和代表样本。默认类型包括“遗漏要求”“事实错误”“格式错误”“啰嗦”和“拒答”；也可以为样本填写其他类型。每条分类对应一个提示词版本和一道样本，可在结果页添加或修改。

点击某类问题可进入类型详情，逐条查看对应的原始输入、模型真实回答、评分和已有人工复核记录。详情页提供返回原实验的入口。分类记录保存在本机 `.prompt-arena/results/.error-buckets/` 目录中，重启工作台后仍可查看。

## 从失败样本生成下一轮数据集

在实验结果或错误分组详情中点击“生成下一轮数据集”，可把本轮失败样本带入失败复盘页；也可从工作台顶部导航直接打开“失败复盘”，再选择已保存实验。页面默认筛出未通过回答，可按案例、得分、模型和类别缩小范围。勾选要修复的样本，编辑输入和期望答案，选择至少一个失败原因，补充标签和人工备注，再命名并保存数据集。保存后可从数据集列表下载 JSONL，或点击“评测此数据集”载入常规评测页并开始下一轮评测。

生成的数据集沿用项目 JSONL 案例格式，保留原始实验编号、提示词版本、样本编号、模型原回答、失败原因和备注；原样本标签也会一并保留，可继续补充标签。失败样本卡片会显示来源实验、提示词版本、样本编号和是否已加入数据集，数据集列表也会列出来源实验，方便回到原结果复核。新数据集单独保存，不会改写实验结果或原始数据集。完整使用步骤和字段说明见[失败样本数据集使用说明](docs/failure-dataset-usage.md)。

## 将评测失败整理成可复跑测试集

修复数据集适合编辑输入、参考答案、失败原因和复盘备注；原始失败复跑包则保留评测时的原始输入和评分检查项，适合重复验证同一批失败案例。要导出后者，先在仓库根目录启动工作台，并确保已保存的评测结果和原始案例文件位于配置指定的本地存储目录：

```sh
uv run prompt-arena serve --config examples/ollama.yaml
```

1. 打开首页顶部的“失败复盘”，在“已保存的评测”中选择运行并点击“打开评测”。“得分”默认筛选为“存在未通过的检查”；还可按案例、最低得分、模型或类别缩小范围。
2. 逐条检查失败卡片上的“原始输入”“模型回答”、总分及下方逐项检查结果。评分项的通过状态和详情会显示在卡片底部；想查看完整评分标准时，点击来源实验链接回到结果页，或检查导出的 JSONL 中的 `checks`。`expected` 仅供查看，决定评分的是 `checks`。
3. 勾选需要复跑的案例（卡片上的“纳入数据集”复选框），在“保存原始失败复跑包”区域填写名称并点击“保存原始复跑包”，再点击出现的“下载 JSONL”。该复跑包使用原始输入和原始 `checks`，并记录来源实验、原回答和原检查结果；它不会包含上方修复数据集编辑过的输入、参考答案或备注。
4. 返回首页“导入数据集”，选择下载的 JSONL，预览并核对有效样本与失败行，填写名称后点击“确认并保存数据集”。导入预览针对可运行案例字段，不展示复跑来源和原评分详情；请在失败复盘卡片或 JSONL 中核对这些信息。保存后点击“前往工作台设置评测”。
5. 在工作台选择提示词版本，确认导入的案例已选中并配置好可用的模型服务，然后点击“开始对比评测”。新运行会保存为单独评测，可与原始检查项评分对照；导入和保存本身不会调用模型。

仓库示例可在本地完成导出、重导入和重新评测，无需外部模型密钥或网络模型服务：

```sh
python3 scripts/smoke-failure-workbench.py
```

烟测使用本地 OpenAI 兼容测试服务，核对示例评测中 2 条失败样本的输入、回答和逐项评分，往返导出并重新导入 JSONL，再运行评测并确认 2 条均通过。它只使用临时目录，不改写示例结果或数据集。

## 抽取代表性人工复核样本

打开“失败复盘”页，在“代表性样本抽取”中选择已保存评测和提示词版本。可按标签（多个标签用逗号分隔）、失败类别以及最低或最高得分筛选，并设置待复核样本数量。默认随机抽取；需要覆盖各类样本时，选择按标签或失败类别分层抽样。点击“预览抽样”检查样本后，填写新数据集名称并选择“保存为新数据集”。

预览会显示符合条件、计划抽取和实际抽取的样本数量；没有匹配样本时会提示调整筛选条件，且不能保存空数据集。得分筛选范围为 0–1。保存成功后会显示数据集名称和案例数。

抽样结果会保留原样本内容和评测来源标记，并保存为可复用的数据集。保存后可在数据集列表中查看，或点击“评测此数据集”载入工作台，用于下一轮提示词评测。抽样与保存不会改写原评测记录。

## 查看提示词能力得分卡

在工作台打开已保存实验，结果页会显示“提示词能力得分卡”。选择提示词版本后，可查看综合得分、通过率、样本总数、已复核样本数，以及按样本标签汇总的维度得分、通过和失败数量、代表性失败项。多标签样本会同时计入对应维度；没有标签的样本归入“未分类”。

点击维度卡可展开该维度的真实样本并定位到结果页中的回答；样本旁的“查看回答”可直接检查输入、回答和失败评分项。如果样本已归入错误分组，点击分类名称可打开该分组详情。点击“人工复核”会打开评分校准页并定位到当前评测、版本和样本。逐项选择人工“通过”或“未通过”并保存，再使用页面中的返回入口回到得分卡；人工结论会替代对应的自动评分项，并更新综合得分、维度统计和样本状态。尚未复核的项目继续使用自动评分。人工复核队列中的胜者 / 平局结论及审阅状态不参与得分卡统计。此流程复用已保存实验，不会重新调用模型。

每个样本的得分是通过的评分项占该样本评分项总数的比例；综合得分和维度得分分别对相应样本等权平均。通过率统计所有评分项均通过的样本占比，因此不等同于综合得分。运行错误的样本得分为 0；“已复核样本数”统计至少有一项人工评分的样本，不要求该样本的所有评分项都已复核。

例如，`examples/cases/extraction.jsonl` 中的发票案例同时带有 `invoice` 和 `date-variation` 标签。使用 Ollama 运行其中三条样本后，打开该次评测即可查看这两个能力维度：

```sh
uv run prompt-eval-arena run --config examples/ollama.yaml \
  --template "Extract Concise" \
  --case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015
```

运行前请按“安装与快速开始”启动 Ollama 并下载 `llama3.2`。得分卡只汇总已保存的实验、标签和人工评分，不会额外调用模型。

也可用命令行汇总已保存评测中的模型、提示词版本和标签得分，并与基线评测计算变化：

```sh
uv run prompt-arena evaluation tag-summary \
  --config examples/ollama.yaml \
  --evaluation-id CURRENT_EVALUATION_UUID \
  --baseline-id BASELINE_EVALUATION_UUID \
  --tag invoice
```

`--baseline-id` 可省略，也可写作 `--baseline`；`--tag` 和 `--model` 可选。结果以 JSON 输出到终端，也可用 `--output summary.json` 保存。该命令只读取本地已保存评测，不会重新调用模型。

## 用命令行检查已保存评测是否达标

完成一次评测后，可用 `evaluation gate` 检查总体得分和通过率是否达到要求。以下示例先运行内置发票案例，再检查这次运行；运行前请按“安装与快速开始”启动 Ollama 并下载 `llama3.2`：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise"

# 将下面的占位符替换为上一步输出的评测编号
uv run prompt-arena evaluation gate --config examples/ollama.yaml \
  --evaluation-id EVALUATION_UUID \
  --min-score 0.8 --min-pass-rate 0.7
```

两个门槛都使用 0–1 小数表示，例如 `0.8` 是 80%。命令读取该配置结果目录中已保存的评测，不会重新调用模型；先计算每个样本的通过评分项比例，再对所有提示词版本中的样本等权平均得到总体得分，通过率则是通过样本行数占样本总行数的比例。终端会显示评测编号、总体得分、通过率及各自的最低要求；两项指标均达到或等于门槛才算“达标”。

评测有效但未达到任一门槛时，仍会打印指标和“未达标”，并以退出码 `1` 结束，便于在脚本或 CI 中阻止后续步骤；达标时以退出码 `0` 结束。评测编号字符无效时会提示“请提供已保存评测的编号”；找不到对应记录时会提示“找不到已保存的评测：<编号>”。保存记录的 JSON 无法解析或结构 / 评分数据无效时，CLI 会输出相应的中文错误，例如“已保存评测 JSON 格式错误”或“评测结果没有提示词版本”。

## 导出已保存评测的逐题 CSV

完成评测后，可用 `evaluation export --format csv` 导出逐题输入、模型回答与评分明细，供表格工具检查。将下面的占位符替换为 `run` 输出的 `evaluation_id`，并使用与该次运行相同的配置，以读取对应结果目录中的记录：

```sh
EVALUATION_ID='替换为 run 输出的 evaluation_id'
uv run prompt-arena evaluation export --config examples/ollama.yaml \
  --evaluation-id "$EVALUATION_ID" --format csv \
  --output .prompt-arena/evaluation-results.csv
```

命令只读取已保存的评测，不会重新调用模型、重新评分或改写原评测。CSV 文件使用带 BOM 的 UTF-8 编码，便于 Excel 等表格工具识别中文；每个“提示词版本 × 样例”占一条记录，回答或评分说明中的逗号、引号和换行会按标准 CSV 格式保留，因此不能用文本行数统计样例数。终端另行输出 JSON 摘要，包含 `evaluation_id`、`format`、`exported_count` 和 `output`。

CSV 按以下顺序包含字段：

| 字段 | 内容 |
| --- | --- |
| `case_id`、`variant`、`model` | 样例编号、提示词版本名称和模型名称；没有可用值时留空。 |
| `input`、`expected` | 已保存的输入和预期答案；字符串原样保留，对象或数组序列化为 JSON，记录中缺失时回退到样例数据，仍缺失则留空。 |
| `prompt`、`response` | 实际提示词与已保存的模型回答；缺失时留空。 |
| `checks` | 完整评分检查结果的 JSON 数组，保留检查类型、通过状态和明细；未记录时为 `[]`。 |
| `passed`、`error` | 样例通过状态及执行错误；缺失的 `passed` 留空，没有错误时 `error` 为空。 |
| `latency_ms`、`input_tokens`、`output_tokens` | 耗时（毫秒）、输入与输出 token 数；未记录的指标留空。 |
| `score` | 已保存的逐题得分；缺失或为 `null` 时留空，不会根据 `checks` 重新计算。 |
| `explanation` | 优先使用已保存的 `explanation`，即使其为空或为 `null` 也不回退；仅字段缺失时，才将 `checks[].detail` 中非 `null` 的评分说明按换行拼接。没有说明时留空。 |

这与 `dataset export` 或下面的 `evaluation export-failed-cases` 不同：这里导出的是所有版本的逐题评测结果，而不是用于再次运行的数据集。

CSV 端到端烟测使用临时数据集和本地免凭据的 OpenAI 兼容协议服务，通过正式 CLI 完成两版本、两样例的评测，再导出已保存结果；不需要外部模型服务或 API 密钥。在已安装项目依赖的 Python 环境中，从仓库根目录运行：

```sh
python scripts/smoke_eval_run_csv.py
```

脚本核验四条结果记录、字段与源评测一致、UTF-8 BOM、中文及含逗号/引号/换行的文本、缺失字段留空，并确认导出不会新增模型请求或改动源评测。成功时输出包含 `status: "ok"` 的 JSON 摘要；此本地协议服务只验证评测与导出流程，不代表真实模型质量。

## 将已保存评测中的失败样例导出为 JSONL 案例文件

要将评分未通过的样例导出为可复测的 JSONL 案例文件，可使用 `evaluation export-failed-cases`。默认扫描所有提示词版本；使用 `--variant` 可只导出指定版本。请求执行错误默认不纳入；若需一并导出这些案例，添加 `--include-errors`。导出结果会保留案例内容，并记录来源评测、提示词版本、案例编号及已保存的模型回答。该文件可直接交给 `run --cases-file`，不必先导入为命名数据集。

### 通过网页工作台导出失败样例

1. 在仓库根目录启动网页工作台：

   ```sh
   uv run prompt-arena serve --config examples/ollama.yaml
   ```

   打开 `http://127.0.0.1:8000`，在“提示词评测”中使用内置发票案例（`examples/cases/extraction.jsonl`）和 `Extract Concise` 模板（`examples/templates/extract_concise.txt`）开始评测。
   失败数量取决于当前模型的实际回答，不保证一定有失败案例；继续前请确认结果页中所选版本至少有一条判分失败记录或执行错误。若两类都为零，页面没有可下载的案例；可在页面顶部“已保存评测”选择器切换到有失败记录的评测。
2. 打开结果页，在“导出失败案例 JSONL”区域选择要导出的提示词版本，或保留“全部版本”，然后按需选择下载入口：
   - “仅下载判分失败”：只下载模型请求已完成、但评分检查未通过的案例，不包含执行错误。
   - “仅下载执行错误”：只下载模型请求或评测执行阶段出错的案例，不包含只有判分失败的案例。
   - “下载判分失败和执行错误”：合并下载两类案例，并按案例编号去重。

   页面分别统计两类案例；同一案例在不同提示词版本中可能分别判分失败或执行出错，因此可同时计入两类，但合并下载只保留一份原始案例。
3. 如果当前所选版本没有判分失败或执行错误，页面会显示“当前选择没有失败案例”；如果所选下载类型没有可导出的记录，下载状态会显示“没有符合条件的案例可下载。”

三个下载入口下方始终显示复测说明，无论是否存在失败案例：导出的 JSONL 案例文件可直接使用 `run --cases-file` 复测，也可以导入 JSONL 数据集并重新评测。网页下载的 JSONL 是原始案例快照，只包含案例字段，不包含 API key、其他凭据、服务配置、服务器日志或模型请求日志。

将浏览器下载的 JSONL 案例文件保存或移动到 `.prompt-arena/failures.jsonl`（也可以将下面的路径替换为实际下载位置）。修改 `examples/templates/extract_concise.txt` 后，通过原有 `run` 入口指定 `--cases-file` 重跑，以保留导出的案例字段和判分规则：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --cases-file .prompt-arena/failures.jsonl --template "Extract Concise"
```

```sh
uv run prompt-arena evaluation export-failed-cases \
  --config examples/ollama.yaml \
  --evaluation-id EVALUATION_UUID \
  --output .prompt-arena/failures.jsonl
```

网页下载与 CLI 导出是两种替代方式；下面的 CLI 命令不要与前面的网页下载步骤共用同一路径，否则后一次导出会覆盖前一份 JSONL。若要同时保留两份文件，请为 `--output` 指定不同路径。

将 `EVALUATION_UUID` 替换为已保存评测的编号即可运行。需要纳入请求执行错误时，在命令中加入 `--include-errors`。如果评测结果来自较早版本、未保存完整案例内容，可用 `--source-dataset` 指定当时使用的 JSONL 数据集；命令会按案例编号精确匹配，补全原始案例内容。例如在上面的命令中添加 `--source-dataset examples/cases/extraction.jsonl`。该命令只读取已保存评测和可选的源数据集，不会调用模型或修改它们。

导出的 JSONL 可直接交给 `run --cases-file` 复测，保留每个样例原有的 `checks` 判分规则和来源信息；此选项与 `--dataset-id` 互斥，不必先通过 `dataset import` 重建数据集。

这里的流程是“导出失败案例 JSONL、修改模板、再用原有 `run` 入口复测”。如果只想从原评测中筛选错误或低分样本并立即重跑，可改用下一节的 `evaluation rerun-failed`；它直接读取已保存评测，不需要先导出 JSONL，且可用 `--prompt-file` 指定新模板。

如果希望把失败用例另存为可复用的命名数据集，也可以先用 CLI 导入，再通过 `--dataset-id` 运行。注意这不是无损替代：导入只映射 `input`、`expected` 和 `id`，会为每个样例重建一个 `exact` 检查项，并丢弃导出记录中的原有 `checks`、`provenance` 和标签。若要保留导出的判分规则与来源信息，请使用上面的 `--cases-file` 方式。

如果没有符合条件的失败样例，命令仍会创建空 JSONL 文件；终端结果会显示 `exported_count` 为 `0`、`empty_dataset` 为 `true`，并提示“没有符合条件的失败样例，已创建空 JSONL 文件”。

## 按错误或低分重跑已保存评测样本

如果一次已保存评测中只有少数样本调用出错或得分偏低，可用 `evaluation rerun-failed` 按提示词版本筛选并重跑，不必重新运行全量案例。必须指定已保存评测编号和版本名称，并至少提供 `--errors` 或 `--below-score SCORE`。两个筛选条件同时提供时按 **OR** 合并：有调用错误，或得分低于阈值，任一成立即命中。`--below-score` 比较单个样例的评分项通过比例（0–1），不是整份评测的通过率；`0.8` 表示 80%，阈值采用严格小于，恰好 `0.8` 不会命中。执行错误没有可用分数，需用 `--errors` 选择；仅指定 `--below-score` 不会命中它们。命中的记录必须保存完整原始案例快照和至少一个评分项，否则 CLI 无法安全重跑；该命令不支持通过 `--source-dataset` 补全旧记录。没有样本命中时，命令报告 0 条并结束，不调用模型，也不会创建重跑评测。默认沿用源评测保存的提示词；调试修改后的版本时可用 `--prompt-file` 指向新的 UTF-8 提示词模板文件。重跑沿用源评测中的服务类型、模型和温度；服务地址、凭据、超时等仍由当前 `--config` 提供。新模板仍以所选版本名称保存，因此可直接与原运行逐样例比较。

### 使用仓库自带样例

以下流程从仓库自带的脱敏失败评测开始，将其复制到临时结果目录，避免改动示例文件。为使用本地 Ollama，下例只修改副本中的服务类型和模型名，服务地址则由临时配置提供；保存的温度仍为 `0`。先在仓库根目录同步依赖，确保 Ollama 服务正在运行，并下载本地模型：

```sh
uv sync
ollama pull llama3.2

DEMO_DIR="$(mktemp -d)"
mkdir -p "$DEMO_DIR/results"
cp examples/failure_workbench/saved-results/11111111-2222-4333-8444-555555555555.json \
  "$DEMO_DIR/results/"
uv run python - "$DEMO_DIR/results/11111111-2222-4333-8444-555555555555.json" <<'PY'
import json
import sys
from pathlib import Path

evaluation_path = Path(sys.argv[1])
evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
evaluation["provider"] = "ollama"
evaluation["model"] = "llama3.2"
evaluation_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
cat > "$DEMO_DIR/prompt-arena.yaml" <<EOF
cases: "$PWD/examples/failure_workbench/cases.jsonl"
templates_dir: "$PWD/examples/failure_workbench"
storage_dir: "$DEMO_DIR/results"
provider:
  type: ollama
  base_url: http://localhost:11434
  model: llama3.2
  temperature: 0
  timeout: 120
EOF

cat > "$DEMO_DIR/fixed-support-prompt.txt" <<'EOF'
请直接回答问题，并严格满足题目要求的格式：{{input.question}}
EOF

uv run prompt-arena evaluation rerun-failed \
  --config "$DEMO_DIR/prompt-arena.yaml" \
  --evaluation-id 11111111-2222-4333-8444-555555555555 \
  --variant "Support prompt" \
  --prompt-file "$DEMO_DIR/fixed-support-prompt.txt" \
  --errors --below-score 0.8
```

样例评测包含 `Support prompt` 的两个低分样本；`--below-score 0.8` 会命中它们，`--errors` 与低分条件按 OR 合并。运行摘要会报告命中数和预览样本；模型只会收到命中样本的请求。重跑会生成新的评测编号和独立结果，只包含本次重跑子集，不会覆盖原评测。结果保存在 `$DEMO_DIR/results/`，后续命令可用输出的新编号继续查看或比较。

可用一个必然零命中的筛选确认边界行为：样例两条记录都不是调用错误，且得分为 0；由于 `0` 不小于 `0`，严格小于 `0` 不会命中任何记录，因此不会调用 Ollama：

```sh
uv run prompt-arena evaluation rerun-failed \
  --config "$DEMO_DIR/prompt-arena.yaml" \
  --evaluation-id 11111111-2222-4333-8444-555555555555 \
  --variant "Support prompt" \
  --below-score 0
```

新记录会保留来源关联，包括原评测编号、提示词版本和样本编号，便于回溯。将上一步重跑命令输出的新评测编号替换下面的 `RERUN_EVALUATION_UUID`，即可对照原始结果并导出 Markdown 报告：

```sh
uv run prompt-arena evaluation compare \
  --config "$DEMO_DIR/prompt-arena.yaml" \
  --baseline-id 11111111-2222-4333-8444-555555555555 --baseline-variant "Support prompt" \
  --candidate-id RERUN_EVALUATION_UUID --candidate-variant "Support prompt" \
  --format markdown --output "$DEMO_DIR/rerun-comparison.md"
```

比较命令只读取两份已保存结果，不会再次调用模型；由于候选评测仅含重跑子集，未重跑的原样本会作为候选侧缺失项显示。完成后可删除临时目录：`rm -rf "$DEMO_DIR"`。

对自己的评测运行时，将 `--config` 指向对应配置文件，并把 `--evaluation-id` 和 `--variant` 替换为已保存评测的编号和版本名。例如，使用 `examples/ollama.yaml` 时，先用 `uv run prompt-arena run --config examples/ollama.yaml --template "Extract Concise"` 运行评测，再将该命令输出的评测编号和版本名用于 `evaluation rerun-failed`。

### 运行 CLI 重跑烟测

以下烟测从仓库根目录运行。它会在临时目录启动本地可计数的 OpenAI 兼容服务，并通过真实 CLI 创建包含通过、低分和执行错误样本的评测，再仅重跑命中样本。脚本会核对模型请求的样例编号和次数、来源关联、原评测不变、零命中不发请求，并实际执行逐样例对比；不需要 Ollama、外部 API 密钥或真实模型，也不会改动示例文件：

```sh
uv sync
uv run python scripts/smoke_arena_failed_case_rerun.py
```

浏览器下载与重跑另有端到端烟测：它会下载判分失败、执行错误及合并后的 JSONL，经真实 `run --cases-file` 入口复测，并检查无失败案例时不会产生下载，同时覆盖 CLI 和工作台 API 的重跑路径。不需要外部模型服务，但需要项目依赖、Playwright Python 包及与其版本匹配的 Chromium。在仓库根目录将它们安装到同一个 Python 环境并激活后，即可直接运行脚本：

```sh
uv sync
. "${UV_PROJECT_ENVIRONMENT:-.venv}/bin/activate"
uv pip install --python "$VIRTUAL_ENV/bin/python" playwright
python -m playwright install chromium
python scripts/smoke_failed_case_rerun.py
```

若已安装与当前 Playwright 版本匹配的 Chromium，可跳过浏览器安装；若安装时指定了自定义缓存目录，运行脚本前也需将 `PLAYWRIGHT_BROWSERS_PATH` 导出为同一路径。Linux 若缺少浏览器所需系统库，可改用 `python -m playwright install --with-deps chromium` 安装（可能需要管理员权限）。

## 按标签筛选已保存评测结果

标准 JSONL 案例中的 `tags` 是字符串数组，可用来标记能力、来源或问题类型。例如，`examples/cases/extraction.jsonl` 中的案例带有 `invoice`、`date-variation` 等标签。

打开一份已保存评测，进入“检查回答”，即可在“按标签筛选案例”中选择一个或多个标签。可切换“任一标签”或“全部标签”匹配，也可叠加“仅显示未通过项”，快速定位特定能力或问题类型的失败样本。筛选完成后，可按当前结果导出 JSONL 或 CSV。

也可按通过状态和评分范围筛选案例。筛选只影响案例列表；匹配案例仍显示原始输入、模型输出和评分，不会改写已保存评测。没有案例符合条件时，列表会提示“没有符合当前筛选条件的案例”；调整或清除筛选即可继续查看案例。

这些操作只读取评测中保存的标签快照，不会重新调用模型，也不会修改原始数据集或已保存评测。

运行评测时，命令行支持重复传入 `--tag`。默认使用 `--tag-match any`，匹配任一标签；使用 `--tag-match all` 可要求案例同时包含全部标签：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" \
  --tag invoice --tag date-variation \
  --tag-match all
```

也可以将最后一行改为 `--tag-match any`，选择带有任一标签的案例。要汇总已保存评测的标签得分并与基线比较，可使用：

```sh
uv run prompt-arena evaluation tag-summary \
  --config examples/ollama.yaml \
  --evaluation-id EVALUATION_UUID \
  --baseline-id BASELINE_EVALUATION_UUID \
  --tag invoice \
  --output tag-summary.json
```

`--baseline-id` 可省略，或使用别名 `--baseline`；`--model` 可选，用于限定模型。`--tag` 也可重复传入以筛选多个标签。`tag-summary` 同样只读取已保存评测，不会重新运行模型。

## 按业务场景汇总已保存评测

业务场景可以直接复用标准 JSONL 案例已有的 `tags`，不需要另建场景或标签系统。给案例添加一个或多个中文业务标签，例如“发票核验”“付款期限”或“费用合规”；未提供 `tags` 或标签数组为空的案例会归入“未分类”。下面的案例文件可保存为 `.prompt-arena/business-scenarios.jsonl`：

```jsonl
{"id":"invoice-payment-01","input":{"text":"发票号 INV-2041，付款截止日为 2026-12-04，总额 $1,248.50。"},"expected":{"invoice_number":"INV-2041","due_date":"2026-12-04","total_due":1248.5},"checks":[{"type":"json_parse"}],"tags":["发票核验","付款期限"]}
{"id":"invoice-vendor-02","input":{"text":"Cedar & Finch Design，发票 7780-A，金额 USD 389.00。"},"expected":{"vendor":"Cedar & Finch Design","invoice_number":"7780-A","total_due":389.0},"checks":[{"type":"json_parse"}],"tags":["发票核验","供应商信息"]}
{"id":"expense-policy-03","input":{"text":"报销申请附有发票，金额 $72.19，请核对费用记录。"},"expected":{"total_due":72.19},"checks":[{"type":"json_parse"}],"tags":["费用合规","付款期限"]}
{"id":"unclassified-04","input":{"text":"发票号 51B，供应商 Little Mountain Coffee Roasters，总额 $1,020.00。"},"expected":{"invoice_number":"51B","vendor":"Little Mountain Coffee Roasters","total_due":1020.0},"checks":[{"type":"json_parse"}]}
```

使用现有的 `run --cases-file` 入口运行该文件；此例沿用发票抽取模板：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --cases-file .prompt-arena/business-scenarios.jsonl \
  --template "Extract Concise"
```

完成并保存评测后，在结果页的“业务场景与模型汇总”中按模型、提示词版本和业务场景查看得分、通过率及样本计数，也可选择另一份已保存评测作为基线查看变化。同一案例带有多个标签时会分别计入对应场景组；组内通过率以全部案例数为分母，执行错误也计入分母并按未通过统计，同时单独显示判分失败数和执行错误数。展开案例列表并点击案例编号，可回到结果页检查该样本的真实回答；“下载 CSV”可导出当前筛选和基线对比下的汇总。

可用仓库中的离线浏览器烟测验证多业务场景、未分类样本、案例导航和 CSV 导出：

```sh
python scripts/smoke_scenario_scorecard.py
```

该烟测使用本地模拟服务验证流程，不代表线上模型质量。

## 并排审阅评测结果

启动网页工作台后，在顶部导航点击“并排审阅”，或直接打开 <http://127.0.0.1:8000/review-board.html>。选择一份已保存的评测，即可按样本并排查看输入、参考内容、不同提示词或模型版本的回答和评分。可按复核状态筛选，也可选择“仅看有分差”快速定位不同版本评分不一致的样本；列表会显示各版本的分差。审阅台复用现有实验结果，不会重新调用模型。

对需要复核的样本，可保存“待复核”“复核中”或“已复核”状态及人工备注。审阅记录会按评测编号保存在本机的 `.prompt-arena/results/.review-board/` 目录中，刷新页面或再次打开评测后仍可继续审阅。点击 CSV 导出可下载 `review-board-<评测编号>.csv`，其中包含样本编号、输入和参考答案，各版本的回答、通过比例分数及相对首个版本的分差，以及复核状态、备注和更新时间，便于团队共享和后续改进提示词。

## 给样本添加审阅备注

打开已保存的真实评测结果，在逐题检查区、“并排审阅”或“逐样本 A/B”页面查看样本输入、模型回答和评分。可为样本新增中文备注并点击“保存备注”；已有备注可以编辑后保存，也可以点击“删除备注”移除。备注按评测和样本编号保存，同一评测中不同提示词或模型版本共享该样本的备注，不影响人工偏好或复核状态。备注保存在结果目录的 `.review-notes.json` 中，刷新或重启工作台后仍可查看。

在实验结果页的“样本审阅备注”区域，可按“有备注”或“无备注”筛选，也可输入备注关键词后点击“筛选样本”。列表显示匹配样本及备注；点击“打开样本”可直接跳到对应的逐题内容，继续核对回答和评分。“清除筛选”可恢复全部样本，关键词不区分大小写。

## 人工复核争议样本

在实验结果或并排审阅页面发现模型回答接近、自动评分不可信或需要团队判断的样本时，点击“加入复核”，并可填写稍后审阅时需要的备注。已加入的样本及备注会保存在本机结果目录中。

点击工作台顶部的“人工复核”，或打开 <http://127.0.0.1:8000/review-queue.html>，即可集中查看待处理样本。队列会展示原始输入、候选版本的真实回答和已有评分。逐条选择最终胜者或标记平局后，该样本会从待处理列表移出；已完成列表仍保留人工结论。回到原实验结果或重新打开并排审阅页面，可查看该样本的最终结论。整个流程使用已保存的评测数据，不会再次调用模型。

## 用人工评分校准自动评审

先在工作台运行一次评测，或打开一份已有评测；然后点击顶部“评分校准”，或直接打开 <http://127.0.0.1:8000/judge-calibration.html>。选择评测和提示词版本，即可按每项评分标准查看样本输入、模型回答及自动判断，并录入人工通过 / 未通过判断和备注。页面会汇总已评分项的一致率及各评分标准的一致率，并可按全部、分歧、一致或待评分筛选；选择“分歧”可集中复核自动评审标准可能误判的样本。

点击导出可下载当前筛选范围的校准 CSV，供团队复核样本内容、评分标准、自动判断、人工判断和备注。人工记录保存在本机的 `.prompt-arena/results/.judge-calibration/`，按评测编号区分；重新打开校准页会继续显示已录入的结果。校准功能只读取已保存的评测回答，不会再次调用模型。完成抽样后，可依据一致率较低的评分标准和导出的分歧记录修改评审提示词，再运行新评测并重复校准。

## 并排比较两次实验的逐条回答差异

“实验对比”使用同一数据集上已经保存的两次真实评测，帮助确认提示词修改前后的整次运行总分变化，并定位逐条改进、退步、持平和新增 / 移除样本。启动网页工作台后，在顶部点击“实验对比”，或直接打开 <http://127.0.0.1:8000/experiment-compare.html>：

1. 两次评测已经保存在当前工作台时，可直接选择；从其他工作台或归档文件中取得的结果，可先在页面导入已保存的评测 JSON。仓库中的 `examples/regression_baselines/base.json` 和 `candidate.json` 可用于体验完整流程。
2. 分别选择较早的实验和较新的实验。同一实验包含多个提示词版本时，再选择要比较的版本。若两次评测都记录了数据集标识且标识不同，则不能比较；页面按稳定的样本编号（`case_id`）对齐对应回答。
3. 点击“开始对比”，逐条查看对齐后的输入、参考答案、两版模型回答、评分检查项及失败类别。两次实验都运行的样本会并排显示；仅候选实验运行的标记为“新增样本”，仅基线实验运行的标记为“移除样本”，缺失一侧会显示“此实验未运行该样本”且不计分。回答中的新增、删除或改写文字会在对应版本旁高亮；逐样本评分变化按“候选评分 − 基线评分”计算，正数表示候选评分提高，负数表示降低。
4. 页面摘要会并列显示基线运行总分、候选运行总分和总分变化；运行总分分别按两次运行各自的全部有效样本计算，并应用人工评分覆盖。共同样本的基线均分、候选均分及平均评分变化采用另一口径，只统计两侧都运行且评分可比较的样本；平均评分变化为“候选均分 − 基线均分”，不要将两次评测各自的总分与共同样本均分混为一谈。若某共同样本缺少任一侧的评分依据、两侧评分依据不同，或已记录的全局评分指标 / 尺度冲突，该样本标为“不可比较”，不计算评分变化，也不纳入均分；评分依据内容相同但对象键顺序不同仍可比较。没有可比较评分（包括没有共同样本）时，均分和平均变化会显示为暂不可用并附提示。逐条结果会标出改进、退步、持平、新增样本、移除样本或不可比较，并显示两侧回答与评分差异。使用“全部样本”“仅评分变化”“仅失败类别变化”或“仅回答文本变化”筛选清单；点击样本详情入口可回到原实验中的对应样本。
5. 点击“导出当前差异清单”下载与当前筛选一致的 CSV；点击“导出 Markdown”可下载适合分享的报告，报告保留覆盖全体样本的总体摘要，并按当前筛选列出逐条变化，便于团队留存与复核。

页面通过 `/api/experiment-compare` 读取已保存的评测并计算差异，不会重新调用模型。实验对比可以帮助快速定位需要复核的样本，但逐字差异和自动评分仍应结合原始输入及评分标准一起判断。

### 使用 CLI 比较两份已保存评测

无需启动网页，也可以通过 `evaluation compare-runs` 按 `case_id` 逐样本比较两份已保存评测。仓库提供了离线合成样例；命令只读取 `examples/run_comparison/` 中的两份记录，不调用模型，也不改写原始评测：

```sh
uv run prompt-arena evaluation compare-runs \
  --config examples/run_comparison/prompt-arena.yaml \
  --baseline-id 10000000-0000-4000-8000-000000000001 --baseline-variant Baseline \
  --candidate-id 10000000-0000-4000-8000-000000000002 --candidate-variant Candidate \
  --format json
```

结果包含逐样本评分变化、通过状态变化和汇总，并区分改进、退步、持平、不可比较、新增及移除样本。样例有 8 个共同 `case_id`，另各有 1 个仅基线 / 仅候选样本；覆盖改进、退步、持平、持续失败、执行错误后恢复、输入变化、缺少评分依据及评分依据不一致。两份记录使用相同的全局评分配置；缺失或不同的评分依据仅通过对应样本的 `case.checks` 演示。输入变化会单独标记，不会仅因此排除评分比较。以上均为离线合成数据，仅演示比较行为，不代表真实模型质量。

`compare-runs` 将一份基线与一份候选评测按样本配对；`evaluation tag-summary` 则按标签汇总单次已保存评测（也可选择基线计算变化），用途不同。

### 并排比较两次实验并导出离线报告

下面使用脚本内置的“本地合成演示后端（仅验证运行链路）”，不需要 Ollama、API key 或外部模型服务。脚本通过正式 `run` CLI 生成两次评测，再用真实浏览器比较、筛选、下载报告，并在停止工作台服务和断网后打开报告。候选独有样本和安全展示检查所用的不可信回答也通过这两次运行生成，脚本不在评测后追加或改写记录。合成回答只验证本地运行链路，不代表真实模型质量。

在项目根目录运行以下命令。前提是已安装 `uv`，且 Playwright 能找到本机已有的 Chromium；如浏览器装在自定义位置，请沿用安装时的 `PLAYWRIGHT_BROWSERS_PATH`。`--with playwright` 只为 Python 环境提供 Playwright，脚本不会下载或安装浏览器。`--output` 必须指向不存在或为空的目录；再次演示时请更换目录：

```sh
uv run --with playwright python scripts/smoke_offline_comparison_review.py \
  --output .prompt-arena/offline-comparison-demo
```

成功时终端和 `summary.json` 中会显示 `"result": "PASS"`。输出目录保留以下产物：

- `raw-results/`：两次正式 CLI 生成的原始评测，烟测不会修改它们。
- `browser-results/`：通过网页导入的评测副本，内容与原始 CLI 记录一致。
- `prompt-arena-comparison-report.html`：浏览器实际下载的单文件报告；`browser-success.png` 为网页对比截图。
- `summary.json`：检查结果、基线与候选评测编号及产物路径；`config.json` 为重新打开工作台使用的配置。

演示结束会停止临时工作台和合成后端。下面只读取已保存的评测，不需要重新启动合成后端；不要使用此演示配置再次运行评测。若要亲自操作比较和下载，启动一个新的工作台进程：

```sh
uv run prompt-arena serve --config .prompt-arena/offline-comparison-demo/config.json
```

1. 启动命令会打印工作台地址，在该地址后加 `/experiment-compare.html` 打开“实验对比”页。
2. 按 `summary.json` 的 `baseline_evaluation_id` 和 `candidate_evaluation_id` 选择两侧评测，提示词版本分别选择 `Offline Comparison Baseline` 和 `Offline Comparison Candidate`，点击“开始对比”。
3. 核对改进、退步、持平、执行错误和候选独有样本；可调整变化筛选及案例标签，再点击“下载离线评审报告”，阅读提示后确认下载。需要完整样本时，先选择“全部样本”并清空标签筛选。
4. 将下载的 `prompt-arena-comparison-report.html` 直接用浏览器打开。即使关闭工作台并断网，仍可在报告中按改善、退步、不变、不可比较或未匹配类别筛选，核对两侧输入、答案及评分，不会再次调用模型。

**敏感内容提示：**报告会收录下载时筛选命中的用例（包括单侧样本）；异常未匹配记录仅在选择“全部样本”且符合当前标签筛选时收录。其中可能包含原始输入、预期内容或参考答案、模型回复、评分检查项及执行错误等敏感信息。单文件 HTML 不会自动脱敏或加密；下载、转发或分享前请确认授权并按需脱敏，妥善保管文件。报告内的本地筛选只隐藏已导出的条目，不会从文件中删除内容。

### 导出候选新增回归并复跑

要比较真实模型质量，请在相同配置、数据集和样本范围上分别运行基线与候选提示词，并保留两条命令输出的评测编号。以下示例使用配置中的默认数据集；如果使用导入的数据集，两次命令都应指定同一个 `--dataset-id`：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" \
  --case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Careful" \
  --case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015
```

在“实验对比”页选择较早的评测作为基线、较新的评测作为候选，并选择各自对应的提示词版本后点击“开始对比”。同一 `case_id` 上，基线通过而候选评分失败是“通过转失败”（新增评分失败）；基线失败而候选通过是“失败转通过”，不属于新增回归。仅候选存在的记录是“新增样本”，仅基线存在的是“移除样本”，两者都不构成评分状态转变。候选执行错误会与评分失败分开显示。

对齐后，页面的“下载新增回归 JSONL”控件（`#export-new-regressions`）通过 `GET /api/experiment-compare/export-new-regressions.jsonl` 下载可复跑的原始案例。文件包含基线无执行错误且记录为通过、而候选发生可比较评分失败或执行错误的共同样本；导出评分失败时要求基线具备完整评分证据，执行错误则按基线记录的通过状态筛选。失败转通过、单侧样本和评分依据缺失或不一致的“不可比较”样本不会作为评分回归导出。无效或缺失的 `case_id`、重复 `case_id` 会列为未匹配记录，不按行号配对，也不计入对比摘要。

将下载文件传给正式 `run --cases-file` 入口即可复跑。它保留导出案例中的判分规则；将 `new-regressions.jsonl` 替换成浏览器实际下载路径，并按需要使用更新后的提示词版本：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --cases-file new-regressions.jsonl --template "Extract Careful"
```

复跑会保存为一条新评测，不会覆盖候选评测；可在实验对比页把新评测选作候选，再检查修复结果。使用本地演示后端或 smoke fixture 时，这个流程只验证运行、比较、下载和复跑链路，不代表线上模型质量；真实质量判断应使用目标模型服务运行正式评测。

也可以从命令行比较当前配置结果目录中的两次已保存评测。使用评测编号指定基线和候选；以下示例适用于每次评测只有一个提示词版本的情况，多版本评测需分别用 `--baseline-variant` 和 `--candidate-variant` 指定：

```sh
uv run prompt-arena evaluation compare \
  --config examples/ollama.yaml \
  --baseline-id BASELINE_EVALUATION_UUID \
  --candidate-id CANDIDATE_EVALUATION_UUID \
  --format markdown --output comparison.md
```

多版本评测还需指定两侧要比较的提示词版本名称，例如：

```sh
uv run prompt-arena evaluation compare \
  --config examples/ollama.yaml \
  --baseline-id BASELINE_EVALUATION_UUID --baseline-variant Baseline \
  --candidate-id CANDIDATE_EVALUATION_UUID --candidate-variant Candidate \
  --format markdown --output comparison.md
```

将示例中的评测编号和版本名称替换为本机记录中的值。`--format` 可选 `json`、`csv` 或 `markdown`（也可写作 `md`），默认输出 JSON 到终端；指定 `--output` 可保存到文件。命令读取本机已保存的评测，不会重新运行模型。若评测编号无效或记录缺失，CLI 会明确指出基线或候选评测无法找到；若两次运行的数据集标识不一致，比较结果和 Markdown 报告会显示无法比较的原因。

要端到端验证两次已保存评测的网页对比，可运行 `scripts/smoke_eval_run_comparison.py`。它会在临时目录写入 JSONL 案例、提示词模板和配置，启动本地 OpenAI 兼容 fixture，再通过正式 `python -m prompt_arena.cli run` CLI 生成并保存四次评测。随后它使用正式 `python -m prompt_arena.cli evaluation compare` CLI 读取保存的评测，分别核对 JSON、CSV 和 Markdown 输出，并检查无效编号与缺失记录的中文错误。最后启动真实网页读取这些已保存评测，核验总体分数、逐样本改进 / 退步 / 持平、新增 / 移除样本、无共同样本提示、导出结果及原始记录完整性。整个流程使用临时输入和本地模拟服务，不依赖外部模型服务。默认结束后清理临时目录，可通过 `--output DIR` 保留生成评测、网页日志和摘要。

新增的逐用例对比链路冒烟会运行两组正式评测，再启动真实结果页面比较、下载新增回归 JSONL，并通过正式 `run --cases-file` 入口复跑下载结果：

```sh
python scripts/smoke_case_level_run_comparison.py
```

该冒烟使用脚本内明确标记的“本地合成演示后端（仅验证运行链路）”，不依赖外部模型；它只验证 CLI、结果保存、网页比较、下载和复跑流程，不验证线上模型质量。默认将样例、评测结果、命令输出、下载文件和浏览器截图保存在 `$TMPDIR`。

运行前安装 Playwright 并准备 Chromium：

```sh
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/smoke_eval_run_comparison.py
```

该 smoke 的评测回答和评测记录均由正式 `run` CLI 生成，临时 JSON 只提供案例输入。网页对比阶段只读取已保存结果，不会再次调用模型。

如需专门验证两次隔离评测在首页的已保存评测选择器和总分，以及实验对比页的运行总分变化、共同样本均分和逐条改进 / 退步 / 持平，可运行两次评测 smoke：

```sh
uv run --with playwright python scripts/smoke_eval_baseline_compare.py
```

该脚本用本地模拟服务生成评测回答，不需要连接外部模型服务；运行前需安装 Playwright 并准备好 Chromium。

以下冒烟验证会启动真实网页，导入仓库保存的两份评测示例，检查逐条对比、三种变化筛选、原样本详情跳转和当前列表 CSV 导出。它无需外部模型服务，也不会现场调用模型。先安装 Chromium，再运行：

```sh
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers \
  uv run --with playwright python -m playwright install chromium --only-shell
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers \
  uv run --with playwright python scripts/smoke_experiment_compare.py
```

## 审查提示词修改的评分回归

“回归审查”只读取当前工作台已保存的评测，不会调用模型。要审查真实的提示词修改，先按[快速开始](#安装与快速开始)启动 Ollama、下载 `llama3.2` 并启动工作台，然后在仓库根目录用同一配置和同一组样本编号分别运行修改前后的提示词：

```sh
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" \
  --case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Careful" \
  --case-id invoice-2041 --case-id invoice-7780 --case-id invoice-99015
```

命令会各自保存一次评测；保留终端输出的评测编号，之后在页面中辨认对应的基线和候选。两次运行必须使用同一数据集和相同样本编号，才便于逐题比较。若暂时不连接模型，也可用仓库中的脱敏评测演练：`examples/review_notes/baseline.json` 和 `candidate.json`；这两份数据仅供演练，不是本次实际模型输出。

1. 如使用脱敏评测，先打开[实验对比](http://127.0.0.1:8000/experiment-compare.html)，在“导入已保存评测 JSON”中同时选择 `examples/review_notes/baseline.json` 和 `candidate.json`。看到“已导入 2 次实验”即可，无需点击“开始对比”。真实评测已保存在当前工作台时，可直接使用，无需导入。
2. 打开[回归审查](http://127.0.0.1:8000/regression-review.html)（首页顶部“回归审查”或结果页“发起回归审查”），选择修改前的评测作为基线、修改后的评测作为候选，并选择对应的提示词版本；每份评测只有一个版本时会自动选中。
3. 点击“开始审查”，查看按样本编号对齐的状态汇总和逐字回答差异。可用“上一条退步”和“下一条退步”定位退步样本，并结合问题、参考答案、两版回答及评分项核对变化。
4. 在要记录的样本中填写“失败原因”和“处理记录”并保存。失败原因用于说明样本为何退步；处理记录用于补充拟采取或已完成的修复。再次打开审查时可查看并编辑已有记录；不需要记录的样本可留空。示例记录见 `examples/review_notes/sample-review-notes.json`。
5. 将“样本状态”设为“退步”后点击“导出 Markdown”。导出的报告保留完整汇总，明细按当前状态筛选，并包含样本的失败原因和处理记录，便于团队分享与跟进。

两次评测按稳定样本编号（`case_id`）的并集对齐，不会按行号配对。若双方都记录了数据集编号且编号不同，或评分规则不一致，则不能比较。每题得分为布尔检查项的通过比例，变化量为候选得分减去基线得分；只有两侧都有有效且相同的评分依据时，才会判定通过状态和分数变化。缺少样本、请求执行出错、评分项为空或无效时，该题会明确标记为新增、移除或不可比较，不算作质量退步，也不会进入退步筛选。

指定入口的端到端 CLI 冒烟验证会通过正式 `run` 命令生成带有“脱敏本地合成数据”标签的临时评测，再以子进程调用正式 `evaluation compare-samples` 命令并读取 Markdown 报告；合成回答不是实际模型调用记录。该流程覆盖样例乱序、通过转失败、失败转通过、单侧样例、执行错误和两侧评分规则不一致。默认结束后清理临时文件；使用 `--output` 可将案例、配置、两次已保存评测、各条正式 CLI 命令的输出以及 Markdown 报告保留在指定空目录：

```sh
OUTPUT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/prompt-arena-sample-regression.XXXXXX")"
python3 scripts/smoke_eval_run_compare.py --output "$OUTPUT_DIR"
```

### 用命令行导出退步样本并继续迭代

也可用正式 CLI 把两条已保存运行的逐样本对比导出为 Markdown，再按清单修复并复验。比较命令只读取已保存结果，不会重新调用模型或修改原评测，完整流程如下：

1. 从上面两次 `prompt-arena run` 的终端输出，或工作台首页的“已保存评测”中，选取修改前后的评测编号，分别作为基线和候选。确认两次运行使用同一数据集，并记录各自的提示词版本名；`--config` 要指向保存这两条运行的配置。
2. 在仓库根目录运行以下命令，将 `BASELINE_EVALUATION_UUID`、`CANDIDATE_EVALUATION_UUID` 和两侧版本名替换为实际值。示例以“Extract Concise”为基线、“Extract Careful”为候选，用 `--filter regressions-only` 只保留评分退步的样本明细：

   ```sh
   uv run prompt-arena evaluation compare-samples \
     --config examples/ollama.yaml \
     --baseline-id BASELINE_EVALUATION_UUID --baseline-variant "Extract Concise" \
     --candidate-id CANDIDATE_EVALUATION_UUID --candidate-variant "Extract Careful" \
     --filter regressions-only --format markdown --output regressions.md
   ```

3. 查看终端打印的中文摘要，再用 Markdown 阅读器打开当前目录生成的 `regressions.md`，也可执行 `cat regressions.md` 查看。先核对报告中的基线、候选、版本及数据集，再查看全体样本汇总和筛选后的逐题明细。报告同时区分“通过转失败、失败转通过、保持通过、保持失败”和评分趋势；两侧都失败时，即使分数升降，仍是“保持失败”，不能当作通过状态已经修复或退步。
4. 按明细中的样本编号（`case_id`）回到候选评测的逐题结果，结合问题、参考答案、两侧回答和得分定位退步原因，再修改提示词并重跑。若需同时排查缺失样本、执行错误或评分不可比较原因，将命令改为 `--filter all` 并另存报告；执行错误不会计为质量退步。

若要修复候选评测中执行出错或低于指定绝对分数阈值的样本，可按[重跑已保存评测样本](#按错误或低分重跑已保存评测样本)中的流程使用 `evaluation rerun-failed`，通过 `--prompt-file` 指定修改后的模板，并用 `--errors` 或 `--below-score` 选择样本。注意，`--below-score` 按单次评测的得分阈值筛选，不会自动按两次评测的分数变化寻找回归。重跑会保存为新评测，不覆盖原结果；将新评测编号作为候选编号再次运行 `evaluation compare-samples`，即可重新检查回归并导出 Markdown。重跑评测只包含命中的样本，因此原评测中未重跑的样本在对比中会显示为候选侧缺失、无法比较。

评分回归审查页另有一份免模型的浏览器烟测：它通过工作台接口导入合成 JSONL 数据集和两份关联评测，重启本地服务后用 Chromium 读取已保存的结果，检查退步优先排序、上一条和下一条切换，以及筛选后只导出退步样本的 Markdown。先安装 Playwright / Chromium，再运行：

```sh
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers \
  uv run --with playwright python -m playwright install chromium --only-shell
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers \
  uv run --with playwright python examples/regression_review/smoke.py
```

成功时应报告 6 条样本（退步 2、改进 1、持平 1、无法比较 2），且模型请求数为 0。两条“无法比较”分别是候选有回答但缺少评分项、候选缺少该样本。截图、Markdown 导出、服务日志和摘要保存在 `.prompt-arena/regression-review-smoke/`。

### 将失败或退步案例保存为可重复运行的回归集

单次评测只有一份已保存结果时，继续使用上面的“将评测失败整理成可复跑测试集”流程。进入“失败复盘”并选择该评测，在“得分”中保留“存在未通过的检查”，再按案例、得分、模型或类别筛选。勾选失败卡片，在“保存原始失败复跑包”中填写名称并保存，下载 JSONL 后从“导入数据集”导入，再点击“评测此数据集”或按原有工作台流程重新评测。这条路径保留原始输入和 `checks`，适合没有第二份评测时重跑失败样例。原有失败复盘、修复数据集和手动导入流程继续兼容。`regression-suite create` 需要两份已保存评测，不能用单份评测直接创建回归集。

完成基线和候选两次评测并确认退步后，可将退步题目和原始基线评测保存为回归集。将下例的评测编号替换为 `prompt-arena run` 输出的真实编号：

```sh
uv run prompt-arena regression-suite create --config examples/ollama.yaml \
  --name "发票提取回归集" \
  --baseline-id BASELINE_EVALUATION_UUID \
  --candidate-id CANDIDATE_EVALUATION_UUID
```

默认保存两次评测中所有可比较且评分退步的题目；可重复添加 `--case-id 题目编号`，只保存指定的退步题目。若评测包含多个提示词版本，需同时用 `--baseline-variant` 和 `--candidate-variant` 指定版本。创建命令会输出回归集编号，后续用该编号查看或重跑：

```sh
uv run prompt-arena regression-suite list --config examples/ollama.yaml
uv run prompt-arena regression-suite show --config examples/ollama.yaml \
  --suite-id REGRESSION_SUITE_UUID
```

将 `REGRESSION_SUITE_UUID` 替换为创建结果中的 `id`。`list` 列出已保存的回归集；`show` 显示创建时保存的基线、候选及题目快照，以及最近一次重跑结果。要用当前配置中的模型和提示词模板重跑快照中的题目：

```sh
uv run prompt-arena regression-suite run --config examples/ollama.yaml \
  --suite-id REGRESSION_SUITE_UUID --template "Extract Careful"
```

重跑会调用模型；需要时可用 `--model 模型名称` 覆盖配置中的模型。重跑完成后再次执行 `show` 查看记录。结果中的 `latest_run.cases` 按题目列出 `baseline_response`（原基线回答）、`candidate_response`（本次重跑回答）、`baseline_score`、`candidate_score` 和 `score_delta`；评分变化按“候选分数减基线分数”计算，负数表示仍有退步，零表示持平，正数表示改善。`show` 中 `cases` 保存创建回归集时的原始基线和候选回答、评分，可与 `latest_run.cases` 对照查看修复前后的变化。回归集使用创建时保存的题目快照，因此源数据集后续修改不会改变重跑题目。

重跑后每个 `latest_run.cases` 还会写入状态。`score_delta` 小于 0 时为“退步”，等于 0 时为“持平”，大于 0 时为“改进”。评分项缺失或两侧评分依据不兼容时为“无法比较”。创建时的 `cases` 快照和原始评分不会被重跑覆盖，后续可用 `show` 对照状态变化。

只验证回归集 CLI 时，可运行仓库自带的本地烟测：

```sh
python3 scripts/smoke_regression_suite.py
```

脚本使用临时目录和本地 OpenAI 兼容 fixture，自动创建基线与候选评测、保存退步回归集、修改源数据集并用保存的快照重跑，最后检查快照不受源数据修改影响。它不需要外部模型密钥、网络或已启动的模型服务。

## 回答变化实验

在工作台顶部打开“回答变化”，也可直接访问 `http://127.0.0.1:8000/answer-variation.html`。选择配置中的模型，输入同一个问题，并设置两个或三个温度值及每个温度的重复次数。点击运行后，页面会逐条显示真实模型调用进度和生成回答。结果按温度分组，可查看每条回答、请求耗时、输出长度，以及组内耗时和长度统计。

可填写希望回答中出现的短语，页面会统计每组回答的实际命中次数。这个计数仅用于核对短语是否出现，不是回答质量评分。实验参数和结果会保存在本地，刷新后可重新打开；页面支持下载 JSON 完整记录和 CSV 回答明细。

温度值会随请求发送给所选模型服务。若服务或模型不支持温度参数，页面会提示“模型不支持温度参数，请更换模型或服务提供方后重试。”调用真实模型需要先按上文配置并启动模型服务。

要用真实模型验证四次生成、温度分组统计、保存后重开以及 JSON/CSV 导出，可设置 `OPENAI_API_KEY`，兼容服务还可设置 `OPENAI_BASE_URL`，然后运行：

```sh
uv run python scripts/smoke_answer_variation.py --config examples/openai-compatible.yaml
```

冒烟脚本会对两个温度各发送两次真实请求，并核对每条回答、耗时、输出长度、短语命中统计和导出记录。也可用 `--model` 指定服务中支持温度参数的模型。

## 模型选型

打开已有评测，在结果页点击“模型选型”，或直接访问 `http://127.0.0.1:8000/model-value-map.html?evaluation_id=<评测编号>`。模型选型页并列显示各版本的成功调用数、平均得分、成功调用平均耗时和估算费用，可按最低得分、最高耗时与预算筛选，并下载包含评分、价格口径和费用缺失项的 CSV。默认排除含未通过、缺失评分或调用报错的配置；网页取消勾选“排除含未通过 / 缺失评分或报错调用的配置”后可纳入，CLI 则需显式添加 `--include-failures`。此筛选不改变得分分母：平均得分始终按通过题数除以全部评测题数计算。每个版本可填写经确认的输入、输出单价，单位为 USD/百万 tokens。单条费用按“（输入 token × 输入单价 + 输出 token × 输出单价）÷ 1,000,000”计算，使用服务返回的实际用量；缺少任一单价或调用用量时，费用显示为未知。失败调用不计入平均耗时，若失败调用返回了 token 用量，其用量仍计入费用。

可用原创的[模型选型小型评测集](examples/model_value_map/README.md)从真实模型服务运行同一组题目，按步骤核对单题与汇总费用、筛选条件及 CSV 导出。

配置真实服务密钥和两个不同的可用模型后，可运行自动浏览器烟测，检查真实调用用量、费用计算、未知费用处理、筛选和 CSV 下载：

```sh
export OPENAI_API_KEY='你的服务密钥'
# 兼容服务可设置：export OPENAI_BASE_URL='https://服务地址/v1'
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/smoke_model_value_map.py \
  --model-a '模型名称一' --model-b '模型名称二'
```

也可在终端读取同一份已保存评测并导出筛选后的 CSV。完整参数说明见 `uv run prompt-arena value-map --help`。`--prices` 接收按模型名称填写的 JSON 文件，单价单位为美元/百万 tokens：

```sh
EVALUATION_ID='实际评测编号'
uv run prompt-arena value-map --config examples/ollama.yaml \
  --evaluation-id "$EVALUATION_ID" --prices /path/to/model-prices.json \
  --min-score 0.8 --max-latency-ms 1500 --max-cost 0.05 \
  --export /tmp/model-value-map.csv
```

将 `EVALUATION_ID` 设为工作台中真实已保存评测的编号。命令默认排除含未通过或缺失评分、或报错调用的配置；如需纳入这些配置，在命令中添加 `--include-failures`。无论是否纳入，得分分母始终为全部评测题目。

不提供价格文件时，费用和预算筛选所需费用会标记为未知。

也可以从已保存评测生成独立 HTML 预算报告。此命令按最低案例通过率和标签筛选，并使用筛选案例中的平均真实 token 用量估算每 1,000 次请求的费用。若缺少输入或输出单价，或有案例缺少任一方向的用量，费用会显示为未知。设置预算上限后，费用未知的配置不会通过筛选。先查看完整参数说明：

```sh
uv run python -m prompt_eval_arena.budget_picker --help
```

下面的单价只用于说明命令格式，运行时应替换为已确认的当前单价：

```sh
uv run python -m prompt_eval_arena.budget_picker \
  --runs .prompt-arena/results --min-score 0.8 \
  --input-price-per-million 0.25 --output-price-per-million 1.25 \
  --request-budget 2.00 --output /tmp/model-choice.html
```

更多报告示例见[预算评估器使用说明](examples/budget_picker/README.md)。

模型评测会向配置的服务发送真实请求。Prompt Arena 不会生成或模拟模型回答；使用 Ollama 时，需要先启动 Ollama 并下载所选模型。

## 最短提示词改进闭环

打开一份已保存评测，在结果页逐题检查区勾选需要改进的题目（可以只选一道），输入提示词并为新版本命名，然后点击“保存新版本并重跑所选样例”。应用会使用原评测的模型和生成参数，向配置的模型服务只发送所选题目的请求；结果另行保存，原评测不会被覆盖。结果页会并排展示原提示词、新提示词、两版真实回答和评分器检查结果。刷新页面或重新打开原评测后，版本与重跑结果仍可查看。

只选一道样本适合快速试验提示词改动、对照该题的回答和评分；它不会补齐其他样本，也不会更新或替代原始全量评测。验证改动后，可将该版本设为后续评测默认版本，再回到“提示词评测”工作台选择完整数据集并启动一次新的正式评测。也可导出所选题目的 Markdown 前后对照报告。

若要单独排查失败题目，可在结果页的“检查回答”中勾选“仅显示未通过项”，查看回答和失败原因。选择失败的单轮案例后，可点击“重新运行原提示词”，沿用原评测保存的提示词、模型和生成参数；也可在案例提示词面板编辑模板，再点击“用新提示词创建独立评测”。两种方式都只评测当前案例，并将结果保存为带来源追踪的新评测记录，不会覆盖或改写原评测。多轮样例需在多轮评测工作区重新运行。

## 盲评偏好

盲评偏好直接使用已有实验结果。进入 <http://127.0.0.1:8000/blind-preference>，选择两组已保存实验回答及对应的提示词版本。两组回答可以来自同一次或不同次实验。系统按样本标识对齐双方回答，并为每道题随机安排左右位置。

作答阶段只显示题目和左右答案，模型名称、提示词版本和实验来源都会隐藏。逐题选择“左侧更好”“右侧更好”“平局”或“跳过”，判断会保存到盲评会话中。退出或刷新后可打开同一会话继续未完成的题目。所有题目完成判断或跳过后即可揭晓。

揭晓结果会显示左右答案各自对应的模型、提示词版本和实验，列出每题的来源映射及选择，并按实际来源汇总胜场、胜率、平局和跳过数量。由于每题的左右顺序会随机变化，系统会先将选择映射回对应来源，再计算胜率。胜率分母只包含明确选择某一侧的题目，平局与跳过单独统计。结果描述本次样本和评审者的偏好，不代表模型的普遍能力排名。

此流程只读取现有实验回答，不会重新调用模型，也不会运行自动评委。样本和回答须已在所选实验中存在。

## 手动导入的双答案盲评

在仓库根目录启动网页工作台：

```sh
uv run prompt-arena serve --config examples/ollama.yaml
```

打开 <http://127.0.0.1:8000>，点击顶部“盲评”进入 `/blind-review`，也可直接打开 <http://127.0.0.1:8000/blind-review>。现有 Web 服务将 `/blind-review`、`/blind-review/` 和 `/blind-review.html` 映射到同一份内置盲评页面，并提供页面所需的样式、脚本和盲评接口。

在“已有评测结果”中选择一份已完成的评测，点击“从评测创建”。系统只比较同一道题都已得到回答的两个版本，不会重新运行模型，也不会调用自动裁判。创建时会为每题随机安排左右位置并保存顺序；盲评页面只显示题目和回答，不显示模型名称、提供商或版本标识。

逐题选择左侧更好、右侧更好、平局或都不好，并可填写简短理由。投票及投票时填写的理由会自动保存；投票后修改理由时，点击“保存判断与评语”保存更改。刷新页面或稍后从已保存盲评列表重新打开会话即可继续。你可以在完成全部题目之前主动揭晓；揭晓后会结束匿名投票，已判断的题目纳入统计，未判断题目会明确标记且不计入统计。结果页按模型展示获选次数、平局、都不好、落选和胜率，并列出每题的实际模型、答案、判断及理由。CSV 导出保留所有题目（包括尚未判断的题目）和评审状态，也可以导出可离线分享的静态 HTML。

如果暂时没有自己的评测，可以在盲评页点击“载入中文示例”，再点击“开始盲评”，在不配置模型密钥、也不启动模型服务的情况下体验完整流程。也可以导入自备 JSON 答案对；文件需包含 `title` 和 `pairs`，每一项包含 `question`、`answer_a`、`model_a`、`answer_b`、`model_b` 字段。导入答案和评审都无需调用模型服务。

盲评能减少模型名称和左右顺序对判断的影响，但小样本的胜率只描述本次题目与评审者的结果，不代表模型的普遍能力排名。

旧版“盲审”功能仍可对已保存的多提示词评测，按正确性、实用性和偏好三个维度逐项投票。它使用单独的评测入口和示例数据：

```sh
uv run prompt-arena serve --config examples/blind_judging.yaml
```

在“已保存评测”中选择 2026 年 12 月 3 日的示例结果并进入盲审。完成每个维度的判断后可揭晓身份，并导出投票 JSON 和结果 HTML。

## OpenAI 兼容接口

设置 `OPENAI_API_KEY`，如有需要也可设置 `OPENAI_BASE_URL` 或 `OPENAI_MODEL`，然后启动：

```sh
uv run prompt-arena serve --config examples/openai-compatible.yaml
```

默认地址和模型使用 OpenAI 的聊天补全接口。请通过环境变量提供凭据，不要把密钥写入提交到仓库的配置文件。

Ollama 示例支持 `PROMPT_ARENA_PROVIDER`、`PROMPT_ARENA_BASE_URL`、`PROMPT_ARENA_MODEL`、`PROMPT_ARENA_API_KEY` 和 `PROMPT_ARENA_PORT` 环境变量。默认连接本机 11434 端口上的 Ollama，并在 8000 端口启动网页工作台。

## 自定义案例与模板

`examples/cases/extraction.jsonl` 内置六条发票抽取案例，覆盖不同日期格式、缺少到期日以及小计和税额干扰项。标准案例数据集采用 JSONL 格式：每个非空行都是一个独立的 JSON 对象，不要把所有案例再包成一个 JSON 数组。每个案例使用以下字段：

- `id`：必填的非空字符串，作为样本的稳定标识，不能重复。
- `input`：必填的输入对象。常见写法是 `{"text":"..."}`，模板可通过 `{{input.text}}` 读取，也可以放置其他嵌套字段。
- `expected`：可选的参考答案，可以是字符串、对象、数组或数字；它用于结果查看和复核。
- `checks`：必填的非空检查项数组；每个检查项都要有 `type`。支持 `exact`、`contains`、`regex` 和 `json_parse`。
- `tags`：可选的字符串数组，用于按能力、来源或问题类型筛选案例。

例如，下面是一个可以直接放入标准案例 JSONL 文件的完整案例：

```jsonl
{"id":"invoice-1","input":{"text":"Invoice A-17 from Cedar, total $39.00"},"expected":{"invoice_number":"A-17"},"checks":[{"type":"json_parse"},{"type":"contains","expected":"A-17"}],"tags":["invoice"]}
```

所有检查项均通过时案例才算通过。`expected` 仅供查看，只有 `checks` 会影响评分。`exact` 使用检查项中的 `expected`，并先去掉回答首尾空白再比较；`contains` 区分大小写；`regex` 使用检查项中的 `pattern` 搜索回答文本，可用 `ignore_case: true` 忽略大小写；`json_parse` 要求回答是有效 JSON，因此 Markdown 代码围栏会导致检查失败。

网页或命令行的“导入数据集”适合把外部问答文件转换成上述标准案例：例如源文件中的 `question` 会映射到 `input.text`，`reference_answer` 会映射到 `expected`，并自动生成一个 `exact` 检查项。源文件字段名可以不同；`question`、`reference_answer` 只是示例，不是标准案例格式的固定字段。若要保留自定义的 `contains`、`regex` 或多个检查项，请直接按上述标准格式编写 JSONL，或在工作台中编辑案例。

模板是 `examples/templates` 下可复用的 `.txt`、`.md` 或 `.prompt` 文件。`{{text}}` 等占位符读取案例输入中的字段，也支持 `{{customer.name}}` 这样的嵌套路径。占位字段缺失时，程序会在发送模型请求前停止并说明问题。编辑或增删模板后，工作台会在重新读取模板时加载改动。

使用其他数据集时，复制 `examples/ollama.yaml`，将 `cases` 指向 JSONL 文件，并将 `templates_dir` 指向模板目录。相对路径以启动 Prompt Arena 时所在目录为基准。默认结果以 JSON 保存到 `.prompt-arena/results`，HTML 报告为自包含文件。

## 从网页导入数据集并运行评测

启动工作台后，在首页点击“导入数据集”。网页支持 CSV、JSON、JSONL 和 NDJSON 文件：JSON 文件可以是单个对象或对象数组，JSONL/NDJSON 文件的每个非空行必须是一个独立的 JSON 对象。对象字段名或 CSV 列名可按已有数据命名，导入时再映射到“输入”和“期望答案”，并可选映射“样本标识”；CSV 还可选映射标签列。JSONL 示例：

```jsonl
{"sample_id":"willow-101","question":"At the fictional Willow Station, the blue parcel is stored in locker 17. Which locker holds the blue parcel?","reference_answer":"Locker 17"}
{"sample_id":"willow-102","question":"At Willow Station, the noon dispatch leaves at 12:40. What time does the noon dispatch leave?","reference_answer":"12:40"}
```

可直接上传仓库中的 [examples/dataset_import/original_samples.jsonl](examples/dataset_import/original_samples.jsonl) 试用。示例中的 `sample_id` 映射到“样本标识”、`question` 映射到“输入”、`reference_answer` 映射到“期望答案”；未映射样本标识时会按 JSONL 行号自动生成。文件包含两条有效样本和一条空问题样本，便于查看预览、错误原因和问题行下载。问题字段可为文本、对象或数组，期望答案可按 JSON 值填写。也可上传仓库中的 [examples/dataset_import/original_samples.csv](examples/dataset_import/original_samples.csv)：将 `sample_id`、`question`、`reference` 分别映射到样本标识、输入和期望答案；其中空问题样本可用于查看校验错误。

选择文件后，页面会显示可映射字段和样本预览。将已有字段或列映射到必填的“输入”和“期望答案”，并按需映射“样本标识”；CSV 可选映射标签列。字段名相似时页面会给出建议，仍可手动选择。未映射样本标识时会按源文件行号自动生成编号。点击“预览字段映射”后核对字段对应关系、有效样本和失败行，再确认导入。空输入、空期望答案、空或重复样本标识，以及无效记录都会列出行号与原因；可以下载问题行修正后重新导入，其他有效样本仍可继续使用。

保存数据集只会转换并保存样本，不会调用模型。随后在导入数据集列表中选择数据集并载入现有评测工作台；按平常流程选择模型和提示词版本，再启动评测时才会向配置的模型服务发起请求。提示词可用 `{{input.text}}` 插入映射的问题。导入样本会进入常规实验运行流程，实验结果可在结果页查看、复核和导出。一个数据集可以重复载入和评测，每次运行都会保存为常规评测。

导入后立即运行一次评测的完整路径如下：

1. 按[安装与快速开始](#安装与快速开始)启动工作台；使用 Ollama 时先启动 Ollama 并下载配置中的模型。
2. 在首页“导入数据集”区域上传文件，映射“输入”“期望答案”和可选的“样本标识”（CSV 还可映射标签），点击“预览字段映射”确认有效样本和失败行，再填写名称并保存。
3. 在“已导入的数据集”列表点击“载入工作台并评测”。工作台会载入这批样本并回到评测设置区；此时可以选择模型和一个或多个提示词版本。
4. 确认提示词能读取导入的问题（通常使用 `{{input.text}}`），点击“开始评测”或“开始对比评测”。这一步才会调用模型；完成后在结果页查看逐题回答、检查项和汇总得分。

以下浏览器烟测会在真实网页中上传 CSV、预览两条有效样本和一条无效样本、确认导入、载入数据集，并通过现有评测运行器完成评测。烟测使用本地 OpenAI 兼容测试端点返回固定回答，无需外部服务凭据；它还会检查保存的回答和问题行下载。安装 Chromium 后运行：

```sh
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python -m playwright install chromium --only-shell
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_dataset_import.py
```

## 通过命令行导入数据集

CLI 的 `dataset import` 默认把映射成功的样本追加到配置文件 `cases` 指向的 JSONL 数据集中。建议先预览，再正式导入。下面的 JSONL 示例使用 `question` 作为输入、`reference_answer` 作为期望答案、`sample_id` 作为样本编号；这些字段名也可以替换成源文件中的实际字段名。

先预览映射和失败行，不修改目标数据集：

```sh
uv run prompt-arena dataset import examples/dataset_import/original_samples.jsonl \
  --config examples/ollama.yaml \
  --input-field question --expected-field reference_answer --id-field sample_id \
  --dry-run --failures-output .prompt-arena/import-failures.jsonl
```

确认预览结果后，去掉 `--dry-run` 正式追加到配置数据集：

```sh
uv run prompt-arena dataset import examples/dataset_import/original_samples.jsonl \
  --config examples/ollama.yaml \
  --input-field question --expected-field reference_answer --id-field sample_id \
  --failures-output .prompt-arena/import-failures.jsonl
```

如果不想修改配置文件中的默认数据集，可用 `--name` 保存为独立的命名数据集：

```sh
uv run prompt-arena dataset import examples/dataset_import/original_samples.jsonl \
  --config examples/ollama.yaml \
  --input-field question --expected-field reference_answer --id-field sample_id \
  --name "Willow 示例数据集" \
  --failures-output .prompt-arena/import-failures.jsonl
```

正式导入会输出 JSON 摘要，其中的 `dataset_id` 是独立命名数据集的编号；保留这个编号，后续导出时传给 `--dataset-id`。命名数据集也会出现在网页的“已导入的数据集”列表中，可按[导入后立即运行评测](#从网页导入数据集并运行评测)的步骤载入工作台。未使用 `--name` 时，`dataset_id` 为 `null`，有效样本会追加到配置的 `cases` 文件。

CLI 支持顶层为数组的 JSON、JSONL、NDJSON 和 CSV；默认按扩展名判断格式。字段映射使用源文件中的 JSON 属性名或 CSV 列名；`--id-field` 可选，不指定时会按源行号生成样本标识。CSV 还可用 `--tags-field` 映射标签列。`--format` 可显式指定 `json`、`jsonl` 或 `csv`；失败行可输出为 JSONL，CSV 导入也可输出为 CSV。终端输出会列出导入数、失败数和失败原因。

例如，将仓库 CSV 示例中的 `question` 和 `reference` 列映射为输入与期望答案：

```sh
uv run prompt-arena dataset import examples/dataset_import/original_samples.csv \
  --config examples/ollama.yaml \
  --input-field question --expected-field reference --id-field sample_id \
  --dry-run --failures-output .prompt-arena/import-failures.csv
```

`dataset export` 可将配置文件中的数据集导出为 JSONL，保留每道样例的提示词（如有）、输入、预期结果、检查项、标签及其他字段，便于备份、分享或迁移：

```sh
uv run prompt-arena dataset export --config examples/ollama.yaml \
  --output .prompt-arena/cases-export.jsonl
```

命令会输出 JSON 摘要，包含导出数量 `exported_count`、输出文件路径 `output` 和空集标记 `empty_dataset`。案例中已有的 `prompt` 字段及其他字段会原样保留；即使当前评测集为空，也会创建空 JSONL 文件，并明确提示“评测集为空，已创建空 JSONL 文件”。

导出通过 `--name` 创建的独立数据集时，必须提供正式导入输出的 `dataset_id`：

```sh
DATASET_ID='替换为正式导入输出中的 dataset_id'
uv run prompt-arena dataset export --config examples/ollama.yaml \
  --dataset-id "$DATASET_ID" \
  --output .prompt-arena/willow-export.jsonl
```

不提供 `--dataset-id` 时，命令导出的是配置文件 `cases` 指向的默认数据集；导出的每一行都是标准案例 JSONL 对象。

## 图片题与视觉模型对比

在“提示词评测”页点击“新建案例”，填写问题、预期答案和评分检查项，并选择 PNG、JPEG 或 WebP 图片。图片会预览并与案例一起写入 JSONL 数据集，编辑时可以更换或移除；每题最多一张图片，文件上限为 8 MiB。问题写入案例的 `input.text`，可在提示词中通过 `{{input.text}}` 引用。

图片题会附带原图和提示词一起发送给模型。OpenAI 兼容服务通过 `image_url` 传图，Ollama 通过 `images` 传图。部署使用自定义模型名时，在配置文件的 `provider` 下设置图片模型白名单，模型名需要与服务中的名称完全一致：

```yaml
provider:
  type: openai-compatible
  base_url: ${OPENAI_BASE_URL:-https://api.openai.com/v1}
  api_key: ${OPENAI_API_KEY}
  model: ${OPENAI_MODEL:-gpt-4o}
  vision_models:
    - gpt-4o
    - gpt-4.1
```

标准模型名和 Prompt Arena 内置的获准模型可直接识别。自定义部署则应列出真实支持图片输入的模型；未列出的模型无法对图片题启动评测。为每个提示词版本填写模型名称，即可在一次实验中比较多个视觉模型。评测会保留各版本的模型、题目图片和回答，重新打开结果仍可查看原图；导出的独立 HTML 报告也包含图片和问题。

要验证本地图片上传和真实视觉模型请求，可设置 `OPENAI_API_KEY`，按服务需要设置 `OPENAI_BASE_URL`，并运行仓库附带的视觉题冒烟脚本。脚本通过工作台上传图片、比较配置的视觉模型并检查实际请求携带原图，最终重新打开保存的题目及答案：

```sh
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python -m playwright install chromium --only-shell
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_vision_cases.py --config examples/vision_cases/arena.yaml
```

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

## 连续追问评测

在工作台选择“多轮对话”，可从现有评测集打开或新建多轮样例，为所有模型设置共同系统提示，并按顺序编辑用户消息。内置样例覆盖修改要求、指代追问和格式保持。选择一个或多个模型后即可运行，每个模型会带上自己此前的实际回答继续对话。

结果按轮并排显示各模型的回答、请求用量和上下文。每条回答可单独标记通过或未通过并添加备注，人工记录会在保存后重开时保留。点击“导出对话记录 JSON”可下载完整对话和人工复核内容。

## 将回答保存为评测案例

打开已保存评测，在结果检查区选择案例，然后点击回答上的“加入数据集”。编辑器会把该回答作为预期答案并创建精确匹配检查。可编辑输入和预期答案、选择精确匹配/包含/正则/有效 JSON 检查、添加逗号分隔的标签，然后保存。新案例会追加到配置的 JSONL 数据集，并记录原评测来源；也可以从案例列表编辑已有案例或添加标签。直接编辑标准 JSONL 时，可将标签写入案例的 `tags` 字符串数组；导入 CSV 时则可映射标签列。

在“提示词评测”的案例列表上方使用“按标签筛选”，即可选择带有指定标签的案例进行网页评测。选择多个标签时，默认保留包含任一所选标签的案例。评测完成后，在结果页“检查回答”中逐案例查看输入、参考答案、模型回答和评分检查项，核对筛选出的样本表现。

命令行也支持从历史结果克隆回答，并运行带标签的子集：

```sh
uv run prompt-arena cases clone-result --config examples/ollama.yaml \
  --evaluation-id 00000000-0000-0000-0000-000000000000 \
  --variant "Extract Concise" --case-id invoice-1 --tag regression
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" --template "Extract Careful" --tag regression
```

将示例评测编号和案例编号替换为实际值。重复传入 `--tag` 可筛选多个标签；默认选择匹配任意标签的案例，使用 `--tag-match all` 则要求案例包含全部所选标签。运行结果会包含评测编号以及选中的案例编号。

要对照筛选样本在两次实验中的变化，可打开[实验对比](#并排比较两次实验的逐条回答差异)，选择基线与候选评测。页面按共同样本 ID 对齐输入、参考答案、回答和评分，并可切换“全部样本”“仅评分变化”“仅失败类别变化”或“仅回答文本变化”；“导出当前差异清单”和“导出 Markdown”会按当前筛选结果导出，便于复核与留存。

## 开发与检查

项目需要 Python 3.10 或更高版本和 `uv`；CI 使用 Python 3.11。运行完整测试时由 `uv` 临时提供开发依赖 `pytest`，项目运行依赖由 `uv` 按配置安装。以下评测复验通过正式 CLI、临时案例和本地 OpenAI 兼容协议服务，检查执行器实际生成的结果 JSON、样例数、回答状态及评分明细；不需要外部模型服务、API 密钥、浏览器或预设 `TMPDIR`。脚本会在操作系统默认临时目录创建输入和结果，并输出结果文件的完整路径以供读取。

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv"
uv run --with pytest pytest -q
uv run python scripts/smoke_eval_pytest_recovery.py
uv build
```

复验烟测成功时会输出评测编号、结果 JSON 路径、样例数量、失败状态和评分内容；可按输出路径直接读取 JSON，验证 `case_count`、样例 `passed` 状态及 `checks` 评分明细。结果文件会保留在该临时目录中，若需长期留存可在检查后复制到归档位置。此受控本地协议服务只验证正式 CLI 的评测调用及结果读写流程，不代表真实模型质量；若 `uv` 无法下载依赖，应先恢复 PyPI 网络或配置可用镜像，再重跑相同命令。

A/B 审阅的浏览器冒烟验证会启动真实 Web 应用，通过配置的 OpenAI 兼容服务运行同一数据集的两个提示词版本，再逐条选择 A、B 和持平，检查统计即时更新、改判以及重新打开实验后的记录。先设置 `OPENAI_API_KEY`，按需设置 `OPENAI_BASE_URL` 和 `OPENAI_MODEL`，并安装 Chromium：

```sh
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers uv run --with playwright python -m playwright install chromium --only-shell
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers uv run --with playwright python scripts/smoke_side_by_side_review.py --config examples/openai-compatible.yaml --case-count 3
```

提示词改写功能的端到端烟测会启动临时工作台，通过配置的真实模型服务运行三条基线样例，再在结果页只重跑其中两条，并检查实际请求记录、页面刷新、默认版本和对照报告。先设置 `OPENAI_API_KEY`，兼容服务可同时设置 `OPENAI_BASE_URL`；也可以用 `--model` 指定服务中的模型。安装浏览器并运行烟测：

```sh
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python -m playwright install chromium --only-shell
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_prompt_revision.py --model gpt-6.2-sol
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

盲评烟测启动真实 Web 入口，从主页“盲评”导航进入页面，通过“已有评测结果”创建盲评，检查揭晓前身份隐藏、投票与评语保存、从已保存会话列表继续评审、揭晓后的模型统计、CSV 逐题记录和离线 HTML 报告。使用已保存的真实实验记录验证完整流程：

```sh
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/smoke_blind_review.py \
  --evaluation .prompt-arena/results/评测编号.json \
  --output .prompt-arena/blind-review-real-smoke
```

将输入路径替换为已保存的双版本评测 JSON，两个版本至少有一道共同成功作答的题目。脚本直接复制原记录到临时工作台配置，通过浏览器完成创建、匿名投票、从会话列表继续未完成评审、揭晓和导出。运行后，输出目录保留中文运行摘要 `summary.json`、`blind-review.csv`、`blind-review-report.html` 和临时服务日志。单题评测可验证未开始会话的续评入口，部分投票后的多题续评需使用含多道共同成功题目的评测记录验证。

盲评烟测脚本可直接使用已保存的真实评测记录；具体输入要求见上文。

也可以使用免凭据的中文示例答案，验证提前揭晓和未评审题目不计入统计：

```sh
uv run --with playwright python scripts/smoke_blind_review.py
```

旧版盲审也有独立的免凭据浏览器烟测：

```sh
uv run --with playwright python -m prompt_eval_arena.blind_judging.smoke
```

多轮评测烟测会在工作区内准备临时数据集，使用配置的真实模型运行三轮样例，再通过浏览器检查后续请求包含本模型的前轮回答、结果重开、人工标记和 JSON 导出，最后回归单轮评测入口。先配置 `OPENAI_API_KEY`，兼容服务可设置 `OPENAI_BASE_URL`；也可使用已启动的 Ollama 配置：

```sh
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python -m playwright install chromium
PLAYWRIGHT_BROWSERS_PATH=.prompt-arena/playwright-browsers UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/venv" uv run --with playwright python scripts/smoke_multiturn_cases.py --config examples/openai-compatible.yaml
```

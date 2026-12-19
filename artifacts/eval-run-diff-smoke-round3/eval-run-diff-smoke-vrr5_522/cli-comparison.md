# 实验对比报告

- 数据集：未指定
- 基线：Baseline（模型：offline-eval-run-diff-smoke；实验 ID：54f22c1e-dac9-4269-a57a-ee89baf08ab1）
- 基线评测 ID：54f22c1e-dac9-4269-a57a-ee89baf08ab1
- 候选：Candidate（模型：offline-eval-run-diff-smoke；实验 ID：f458ec6f-6355-447e-bc7d-99f50ab8871d）
- 候选评测 ID：f458ec6f-6355-447e-bc7d-99f50ab8871d

## 总体摘要
- 样本覆盖：共 5 个样本，共同 3 个、候选新增 1 个、候选缺失 1 个。
- 全量运行总分（含人工评分覆盖）：基线运行总分 75，候选运行总分 62.5，总分变化 -12.5。
- 评分变化：按 3 个评分口径一致的共同样本计算：基线均分 66.7，候选均分 50，平均变化 -16.7。
- 对比结果：改进 1 个、退化 1 个、无变化 1 个、不可比较 0 个。
- 通过状态：通过转失败 1 个、失败转通过 1 个、保持通过 0 个、保持失败 1 个。
- 新增失败：1 个。
- 明细筛选：全部样本，列出 5 / 5 个样本。

## 逐样本明细（5）

| 样本编号 | 标签 | 样本关系 | 结果 | 基线评分 | 候选评分 | 评分变化 | 基线状态 | 候选状态 | 通过变化 |
| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |
| regressed-score |  | 共同样本 | 退化 | 100 | 0 | -100 | 通过 | 失败 | 通过转失败 |
| improved-score |  | 共同样本 | 改进 | 50 | 100 | +50 | 失败 | 通过 | 失败转通过 |
| unchanged-score |  | 共同样本 | 无变化 | 50 | 50 | +0 | 失败 | 失败 | 保持失败 |
| baseline-only |  | 候选缺失 | 移除样本 | 100 | — | — | 通过 | — | 仅基线 |
| candidate-only |  | 候选新增 | 新增样本 | — | 100 | — | — | 通过 | 仅候选 |

## 样例输入与回答

| 样本编号 | 基线输入 | 候选输入 | 基线回答 | 候选回答 | 评分可比性/不可比较原因 |
| --- | --- | --- | --- | --- | --- |
| regressed-score | {'text': 'CASE: regressed-score'} | {'text': 'CASE: regressed-score'} | {"result": "good approved"} | {"result": "wrong"} | 评分可比较 |
| improved-score | {'text': 'CASE: improved-score'} | {'text': 'CASE: improved-score'} | {"result": "good"} | {"result": "good approved"} | 评分可比较 |
| unchanged-score | {'text': 'CASE: unchanged-score'} | {'text': 'CASE: unchanged-score'} | {"result": "steady"} | {"result": "steady"} | 评分可比较 |
| baseline-only | {'text': 'CASE: baseline-only'} | —（未运行） | {"result": "baseline-only"} | —（未运行） | 候选未运行该样本 |
| candidate-only | —（未运行） | {'text': 'CASE: candidate-only'} | —（未运行） | {"result": "candidate-only"} | 基线未运行该样本 |

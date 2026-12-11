# 逐条实验对比验证

日期：2026-12-11

## 真实评测输入

使用已保存的两次 `gpt-6.2-sol` OpenAI-compatible 真实模型评测，分别使用 `Extract Concise` 和 `Extract Careful` 提示词；每次包含同一数据集上的 3 条非空回答，模型调用错误为 0。来源元数据位于 `.prompt-arena/experiment-compare-live-r2/source/summary.json`。

| 输入 | 文件 | SHA-256 |
| --- | --- | --- |
| 基线 | `.prompt-arena/experiment-compare-live-r2/source/results/7c90ba4e-5737-475e-a08b-6c8f8bf2fb2b.json` | `5559a7727bd4c21e1fde018b2a49990f395d4acb49d78a2489764c62c254e853` |
| 候选 | `.prompt-arena/experiment-compare-live-r2/source/results/e2b9a1bd-fc84-45bf-b9db-701a8249c674.json` | `0428ceb1d149834283b1d7e8f4a83329fd797847b50a349edf3a2c2789cb4f29` |

## 网页烟测

在仓库根目录执行以下命令，退出码为 **0**：

```bash
python3 scripts/smoke_experiment_compare.py \
  --baseline .prompt-arena/experiment-compare-live-r2/source/results/7c90ba4e-5737-475e-a08b-6c8f8bf2fb2b.json \
  --candidate .prompt-arena/experiment-compare-live-r2/source/results/e2b9a1bd-fc84-45bf-b9db-701a8249c674.json \
  --output .prompt-arena/experiment-compare-live-r3/diagnostic
```

Chromium 从页面文件输入导入两次实验，在空的结果目录中保存并读取记录；逐条核对 3 条样本的输入、两侧回答、差异高亮和评分。每种筛选均核对页面样本顺序和当前 CSV 中的样本、回答、评分及变化状态。

| 筛选 | 页面样本数 | 当前清单 CSV 行数 |
| --- | ---: | ---: |
| 全部 `all` | 3 | 3 |
| 评分变化 `score` | 0 | 0 |
| 失败类别变化 `failure_category` | 0 | 0 |
| 回答变化 `answer` | 1 | 1 |

评分和失败类别均无变化，平均评分差为 0；回答文本变化 1 条。空筛选结果仍成功导出表头。比较卡跳转到对应原始样本、评分卡及报告页均通过，浏览器脚本错误为 0。

摘要保存在 `.prompt-arena/experiment-compare-live-r3/diagnostic/summary.json`，四份导出为该目录下的 `comparison-{all,score,failure_category,answer}.csv`。使用相同真实输入、输出目录改为 `.prompt-arena/experiment-compare-live-r3/diagnose-smoke` 的独立复核也以退出码 0 完成，统计一致。

排查时曾在原始详情页可见性断言处失败，本轮保留该断言并增加页面地址、界面错误和浏览器异常诊断。后续两次完整运行通过，尚未确认首次失败的原因。

## 检查

- `python3 -m pytest -q tests/test_experiment_compare.py tests/test_experiment_compare_routes.py`：3 项通过，覆盖按样本标识对齐、非空差异筛选与导出、中文差异高亮、数据集边界以及导入复用和覆盖冲突。
- 原始评测、回答正文、CSV、摘要及服务日志均保留在 Git 忽略的 `.prompt-arena/` 中；本记录只保存来源路径、哈希和统计。

# 基线回归比较示例

这些已保存评测示例不包含凭据或真实服务数据。候选版本在 `invoice-number` 案例上有所退步，在 `total-due` 案例上有所提升，在 `currency` 案例上则保持不变。在仓库根目录运行命令行比较：

```sh
python -m prompt_eval_arena baseline compare base.json candidate.json --export release-summary.md
```

这些文件采用 Prompt Arena 写入的已保存评测数据结构，其中包含已执行的检查项和案例快照。

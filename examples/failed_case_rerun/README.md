# 失败样本定向重跑示例

这个目录提供一个不依赖外部模型服务的固定评测集，供 `evaluation rerun-failed` 端到端烟测使用。

- `full-pass` 的五个评分项全部通过，得分为 `1.0`。
- `below-score` 的五个评分项中三个通过，得分为 `0.6`。
- `at-threshold` 的五个评分项中四个通过，得分为 `0.8`。
- `provider-error` 的首次模型请求故意失败，结果行只有执行错误，没有评分项。

从仓库根目录运行：

```sh
python scripts/smoke_arena_failed_case_rerun.py
```

烟测会读取本目录的 `cases.jsonl`、`evaluation_rerun_failed_smoke.txt` 和 `arena.yaml`，只为临时 provider 端口、结果目录及失败工作台目录生成配置覆盖。它验证 `--errors --below-score 0.8` 的 OR 筛选、严格小于阈值、源评测不变，以及零命中时不请求模型且不创建新评测记录。

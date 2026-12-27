# 预览并重跑执行错误样本

本目录提供固定合成评测记录，用于本地回放 `evaluation preview-failed` 和 `evaluation rerun-failed --errors`。评测数据为人工构造，不代表真实模型运行或模型效果。

- `evaluation.json` 保存一条模拟执行错误记录和一条正常完成但评分未通过的记录。
- `cases.jsonl` 保存这两条记录的案例快照。
- `arena.yaml` 配置指向本机 Ollama 的重跑环境，结果目录可通过 `PROMPT_ARENA_STORAGE_DIR` 指定。

从仓库根目录同步依赖，将固定记录复制到临时结果目录，再运行预览：

```sh
uv sync
DEMO_DIR="$(mktemp -d)"
mkdir -p "$DEMO_DIR/results"
cp examples/rerun_failed/evaluation.json \
  "$DEMO_DIR/results/10000000-0000-4000-8000-000000000001.json"

PROMPT_ARENA_STORAGE_DIR="$DEMO_DIR/results" \
uv run prompt-arena evaluation preview-failed \
  --config examples/rerun_failed/arena.yaml \
  --evaluation-id 10000000-0000-4000-8000-000000000001 \
  --variant "Support prompt"
```

预览只读本地评测文件，不调用模型。输出应包含 `simulated-provider-error`，不应包含正常完成但低分的 `completed-low-score`。

若要执行重跑，先在本机启动 Ollama 并下载 `llama3.2`，再运行：

```sh
ollama pull llama3.2
PROMPT_ARENA_STORAGE_DIR="$DEMO_DIR/results" \
uv run prompt-arena evaluation rerun-failed \
  --config examples/rerun_failed/arena.yaml \
  --evaluation-id 10000000-0000-4000-8000-000000000001 \
  --variant "Support prompt" \
  --errors
```

这一步只向本机 Ollama 发送错误样本，并把新评测保存到临时目录。原始 JSON 文件不会被改写。完成后可删除临时目录：

```sh
rm -rf "$DEMO_DIR"
```

在仓库根目录运行以下烟测，可以用本地 HTTP 服务回放独立的合成案例，核对预览和重跑发出的请求以及保存的评测结果。

```sh
uv run python scripts/smoke_arena_rerun_failed.py
```

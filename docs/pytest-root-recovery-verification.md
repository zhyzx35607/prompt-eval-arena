# Pytest 根目录恢复与评测失败复验记录

日期：2026-12-18（UTC）

## 结论

本轮只新增验证脚本和测试，不修改生产代码、工作流或锁文件。失败评测样例导出的根因已经由既有提交 `98fbb74019754f4c1c982db3db0a35ed654ba1c8` 修复；本轮新增的 `scripts/smoke_eval_pytest_recovery.py` 与 `tests/test_smoke_eval_pytest_recovery.py` 不重复实现该生产修复，而是补足从仓库外启动正式 CLI 的端到端回归证据。

## 原始红灯与同依赖复现

- 失败 Run：<https://github.com/zhyzx35607/prompt-eval-arena/actions/runs/50350173063>
- 失败 Job：<https://github.com/zhyzx35607/prompt-eval-arena/actions/runs/50350173063/job/155325080568>
- 受检失败提交：`1db15ed7c0ea51345f9ace3ac59896704e92146a`
- 失败测试：`tests/test_cli_export_failed_cases.py::test_export_failed_cases_preserves_snapshot_and_skips_execution_errors`
- 完整同依赖复现日志：`/data/factory-tmp/auto-20261219-prompteval-pytest-root-recovery/pytest-failed-sha-py311-exact.log`
- 复现结果：`1 failed, 202 passed in 51.30s`

完整核心异常为：

```text
E       AssertionError: assert False
E        +  where False = <built-in method startswith of str object at 0x7f300a2e7df0>('failure-')
E        +    where <built-in method startswith of str object at 0x7f300a2e7df0> = 'failed-answer'.startswith

 tests/test_cli_export_failed_cases.py:88:
 assert exported[0]["id"].startswith("failure-")
```

即导出的失败样例 ID 实际为 `failed-answer`，没有使用测试要求的 `failure-` 前缀；同一测试还覆盖保留快照字段和跳过执行错误。

复现环境锁定为：

| 项目 | 版本/值 |
| --- | --- |
| Python | `3.11.18`（`uv run`） |
| uv | `0.13.10` |
| `prompt-arena` | `1.0.0` |
| PyYAML | `6.0.4` |
| pytest | `9.2.0` |
| packaging | `26.4` |
| playwright | `1.66.0` |
| Chromium | revision `1259` |
| `uv.lock` SHA-256 | `824fe2d23ae1ce0c809845207bb3e7ae56527279908cdea73f26365cad0b32db` |

## 修复对应关系

`98fbb74019754f4c1c982db3db0a35ed654ba1c8` 已在生产 CLI 和既有回归测试中修复失败样例导出：生成 `failure-{原始样例 ID}`，保留原始 `input`、`expected`、`checks`、标签与 provenance，并把执行错误区分为 `skipped_without_answer`（同时保留兼容字段 `skipped_without_result`）。该提交对应的成功 CI 不是本次提交的 CI，不能作为本次提交的受检依据。

新增烟测的不可替代价值是验证既有修复之外的运行链路：

1. 从临时工作目录启动脚本，证明脚本通过自身路径恢复仓库根目录，不依赖当前目录。
2. 通过正式 `python -m prompt_arena.cli run` 入口向本地 OpenAI-compatible HTTP 服务发送请求；服务严格校验 `Authorization`、请求路径和样例提示词，并计数真实请求。
3. 读取 CLI 输出与持久化 JSON，交叉核对 evaluation ID、样例数量、样例 ID、回答、`passed` 状态、完整 exact 评分明细和两个通过率字段。
4. 检查 CLI stdout/stderr 与结果文件均不包含 sentinel 凭据，证明 secret 脱敏检查实际执行。
5. 断言 provider 请求数恰为 `1`，并核对服务返回的故意错误答案被正式执行器记录为可评分失败（没有绕过执行器直接构造结果）。

实际补丁文件为：

- `scripts/smoke_eval_pytest_recovery.py`
- `tests/test_smoke_eval_pytest_recovery.py`

## 正式入口本地输出

命令从仓库外临时目录启动测试脚本，脚本内部再调用正式 CLI：

```bash
uv run python /data/factory-workspaces/auto-20261219-prompteval-pytest-root-recovery/scripts/smoke_eval_pytest_recovery.py
```

完整输出日志：`/data/factory-tmp/auto-20261219-prompteval-pytest-root-recovery/pytest-root-recovery-formal-20261218T212436Z.log`

关键输出如下（完整 JSON 保留在上述日志）：

```json
{
  "result": "PASS",
  "evaluation_id": "ef7a8871-8442-49c4-a11c-baceec034f91",
  "result_path": "/data/factory-tmp/auto-20261219-prompteval-pytest-root-recovery/eval-pytest-recovery-smoke-xmhedatl/results/ef7a8871-8442-49c4-a11c-baceec034f91.json",
  "case_count": 1,
  "case_id": "pytest-root-recovery-case",
  "status": "scored_failed_case",
  "passed": false,
  "response": "intentionally incorrect response",
  "scores": [{
    "type": "exact",
    "passed": false,
    "detail": "expected exactly 'expected response'"
  }],
  "pass_rate": 0.0,
  "check_pass_rate": 0.0,
  "provider_requests": 1,
  "secret_check": "PASS",
  "cli_summary.provider_errors": []
}
```

持久化文件已重新读取，文件中的 `id` 与 CLI `evaluation_id` 一致，`case_count` 为 `1`，唯一行的 `case_id`、回答和 exact 评分与 CLI 摘要一致；`error` 为空且 `passed` 为 `false`。因此状态是“正常执行后评分失败”，不是执行器错误，也不是预置结果。

## 测试与工作流复验

在当前补丁提交前，`.github/workflows/ci.yml` 四个 job 的全部原命令已按顺序本地执行通过（未删减测试；浏览器安装仅使用执行环境镜像并在每个浏览器 job 后恢复 `uv.lock`）：

- `test-and-build`：编译检查、5 个数据/请求冒烟、`uv run --with pytest pytest -q`、`uv build`，退出码 `0`。
- `browser-smoke-core`：Chromium 安装及 6 个冒烟，退出码 `0`。
- `browser-smoke-review`：Chromium 安装及 4 个冒烟，退出码 `0`。
- `browser-smoke-reports`：Chromium 安装及 3 个冒烟，退出码 `0`。

该轮完整日志目录：`/data/factory-tmp/auto-20261219-prompteval-pytest-root-recovery/round3-final-20261218T211950Z/`。其中 `metadata.txt` 明确记录 `source_head=4c8363e355146d379022760f4f99633a8dbf3d2a`、锁文件 SHA 和 `result=PASS`；该 `source_head` 是补丁提交前的工作树，因此不冒充最终提交的 CI 结果。

提交全部补丁后必须再次执行同一入口 `/tmp/run_ci_round3_short.sh`，并核对新输出目录 `metadata.txt` 的 `source_head` 与 `git rev-parse HEAD` 完全相等、四个 `exit_code` 均为 `0`、`result=PASS`，以及 `uv.lock` SHA 仍为 `824fe2d23ae1ce0c809845207bb3e7ae56527279908cdea73f26365cad0b32db`。最终报告只引用该提交后复验目录，并将当前提交号与该 `source_head` 绑定。

## 脱敏与工作树约束

已对待提交内容执行脱敏扫描，扫描源仅包含 Git 跟踪文件和本次补丁，不把临时结果、凭据或未脱敏 provider 输出写入仓库。对三项待提交文件执行 `gitleaks detect --no-git --redact --no-banner` 的结果为 `no leaks found`；全仓扫描的四条 `generic-api-key` 命中均来自既有文件（`scripts/smoke_dataset_import_export.py` 与 `src/prompt_arena/static/app.js`），本次补丁未新增命中。脚本使用的 API key 是固定的非真实 sentinel，仅用于验证请求头和泄漏检查；它不代表任何真实服务凭据。提交前后还需确认：

```bash
git diff --check
git status --short
gitleaks detect --no-git --source <临时扫描目录> --redact --no-banner
```

不得提交 `artifacts/case-prompt-trial/case-prompt-trial.png`、临时评测结果、浏览器缓存或任何凭据。

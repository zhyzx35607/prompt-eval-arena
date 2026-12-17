"""通过真实 CLI 导出本地评测样例，并重新读取 JSONL。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
CASES = [
    {
        "id": "export-smoke-1",
        "prompt": "从发票文本中提取金额。",
        "input": {"text": "发票金额是多少？"},
        "expected": "人民币 128.50 元",
        "checks": [{"type": "exact", "expected": "人民币 128.50 元"}],
        "tags": ["发票", "导出验证"],
    },
    {
        "id": "export-smoke-2",
        "prompt": "从订单文本中提取订单号。",
        "input": {"text": "订单号是什么？", "locale": "zh-CN"},
        "expected": {"order_id": "A-2048"},
        "checks": [{"type": "json", "expected": {"order_id": "A-2048"}}],
        "tags": [],
    },
]


def _write_config(config_path: Path, cases_path: Path) -> None:
    config_path.write_text(json.dumps({"cases": str(cases_path)}, ensure_ascii=False), encoding="utf-8")


def _export(config_path: Path, output_path: Path) -> dict[str, object]:
    environment = os.environ.copy()
    source_path = str(ROOT / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        path for path in (source_path, environment.get("PYTHONPATH", "")) if path
    )
    command = [
        sys.executable, "-m", "prompt_arena.cli", "dataset", "export",
        "--config", str(config_path), "--output", str(output_path),
    ]
    result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(f"真实 CLI 导出失败（{result.returncode}）：\n{result.stderr}\n{result.stdout}")
    try:
        summary = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise AssertionError(f"CLI 未输出有效 JSON 摘要：{result.stdout!r}") from error
    if not isinstance(summary, dict):
        raise AssertionError(f"CLI 输出摘要不是 JSON 对象：{summary!r}")
    return summary


def main() -> int:
    temp_root = os.environ.get("TMPDIR")
    with TemporaryDirectory(prefix="prompt-arena-eval-case-export-", dir=temp_root) as directory:
        work = Path(directory)
        config_path = work / "prompt-arena.yaml"
        cases_path = work / "cases.jsonl"
        cases_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in CASES),
            encoding="utf-8",
        )
        _write_config(config_path, cases_path)

        output_path = work / "exports" / "cases.jsonl"
        summary = _export(config_path, output_path)
        if summary.get("exported_count") != len(CASES) or summary.get("empty_dataset") is not False:
            raise AssertionError(f"导出数量或非空状态不符：{summary}")
        if summary.get("output") != str(output_path.resolve()):
            raise AssertionError(f"CLI 报告的文件位置不符：{summary}")
        if summary.get("message") != f"已导出 {len(CASES)} 个评测样例":
            raise AssertionError(f"导出完成提示不符：{summary}")
        exported = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if exported != CASES:
            raise AssertionError(f"JSONL 内容与评测样例不符：{exported}")

        empty_cases_path = work / "empty-cases.jsonl"
        empty_cases_path.write_text("", encoding="utf-8")
        _write_config(config_path, empty_cases_path)
        empty_output_path = work / "exports" / "empty.jsonl"
        empty_summary = _export(config_path, empty_output_path)
        if empty_summary.get("exported_count") != 0 or empty_summary.get("empty_dataset") is not True:
            raise AssertionError(f"空评测集状态不符：{empty_summary}")
        if empty_summary.get("output") != str(empty_output_path.resolve()):
            raise AssertionError(f"空评测集导出位置不符：{empty_summary}")
        if "空" not in str(empty_summary.get("message", "")) or empty_output_path.read_text(encoding="utf-8"):
            raise AssertionError(f"空评测集提示或输出文件不符：{empty_summary}")

        print(json.dumps({
            "export": {
                "exported_count": summary["exported_count"],
                "empty_dataset": summary["empty_dataset"],
                "output": summary["output"],
            },
            "empty_export": {
                "exported_count": empty_summary["exported_count"],
                "empty_dataset": empty_summary["empty_dataset"],
                "output": empty_summary["output"],
                "message": empty_summary["message"],
            },
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

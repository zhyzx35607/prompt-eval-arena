"""Exercise JSONL dataset import, evaluation, and export through the CLI."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml


ROOT = Path(__file__).resolve().parents[1]
CASE_FIXTURE = [
    {
        "id": "dataset-smoke-1",
        "input": "Reply with only this token: SMOKE-ALPHA-71",
        "expected": "SMOKE-ALPHA-71",
    },
    {
        "id": "dataset-smoke-2",
        "input": "Reply with only this token: SMOKE-BRAVO-82",
        "expected": "SMOKE-BRAVO-82",
    },
]
TEMPLATE_NAME = "Dataset Import Export Smoke"


def _provider_config(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, object]:
    configured: dict[str, object] = {}
    if args.config:
        sys.path.insert(0, str(ROOT / "src"))
        try:
            from prompt_arena.server import load_config

            loaded, _ = load_config(args.config.expanduser().resolve())
        except (OSError, ValueError, TypeError) as error:
            parser.error(f"无法读取 --config {args.config}: {error}")
        raw_provider = loaded.get("provider", {})
        if not isinstance(raw_provider, dict):
            parser.error("配置文件中的 provider 必须是对象")
        configured = raw_provider

    provider_type = (
        args.provider
        or configured.get("type")
        or os.environ.get("OPENAI_PROVIDER")
        or ("ollama" if os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_MODEL") else None)
        or "openai-compatible"
    )
    provider_type = str(provider_type).lower().replace("_", "-")
    if provider_type not in {"openai-compatible", "openai", "openai-compat", "ollama"}:
        parser.error(f"不支持的真实 provider 类型：{provider_type}")

    is_ollama = provider_type == "ollama"
    configured_base_url = configured.get("base_url")
    environment_base_url = os.environ.get("OLLAMA_BASE_URL" if is_ollama else "OPENAI_BASE_URL")
    base_url = args.base_url or configured_base_url or environment_base_url
    model = (
        args.model
        or configured.get("model")
        or os.environ.get("OLLAMA_MODEL" if is_ollama else "OPENAI_MODEL")
    )
    api_key = args.api_key or configured.get("api_key") or os.environ.get("OPENAI_API_KEY", "")

    explicitly_configured = bool(args.config or args.provider or args.base_url or args.model)
    environment_configured = bool(
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("OPENAI_BASE_URL")
        or os.environ.get("OPENAI_MODEL")
        or os.environ.get("OLLAMA_BASE_URL")
        or os.environ.get("OLLAMA_MODEL")
    )
    if not explicitly_configured and not environment_configured:
        parser.error(
            "需要可用的真实模型服务。请传入 --config（含 provider 配置），设置 OPENAI_API_KEY，"
            "或配置 OPENAI_BASE_URL/OPENAI_MODEL；Ollama 请设置 OLLAMA_BASE_URL/OLLAMA_MODEL，"
            "也可使用 --provider、--base-url 和 --model。此烟测不会启动模拟模型。"
        )

    if is_ollama:
        if not model:
            parser.error("Ollama 烟测需要在配置中提供 provider.model 或设置 OLLAMA_MODEL/--model")
        base_url = base_url or "http://localhost:11434"
    else:
        model = model or "gpt-4o-mini"
        base_url = base_url or "https://api.openai.com/v1"
        if not api_key and not (args.base_url or configured_base_url or environment_base_url):
            parser.error("OpenAI 兼容真实服务需要 OPENAI_API_KEY，或显式提供无需密钥的自定义 --base-url")

    return {
        "type": provider_type,
        "base_url": str(base_url),
        "model": str(model),
        "api_key": str(api_key),
        "temperature": 0,
        "timeout": args.timeout,
    }


def _command_text(command: list[str]) -> str:
    return shlex.join(command)


def _run_cli(
    command: list[str], environment: dict[str, str], timeout: int,
) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    display_command = _command_text(command)
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else error.stdout or ""
        stderr = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr or ""
        raise RuntimeError(
            f"CLI 子进程超时。\nCommand: {display_command}\n"
            f"stdout:\n{stdout}\nstderr:\n{stderr}"
        ) from None
    if completed.returncode:
        raise RuntimeError(
            f"CLI 子进程失败（退出码 {completed.returncode}）。\nCommand: {display_command}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI 未输出有效 JSON：{error}。\nCommand: {display_command}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        ) from None
    if not isinstance(result, dict):
        raise RuntimeError(
            f"CLI 输出不是 JSON 对象。\nCommand: {display_command}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    return completed, result


def _write_config(path: Path, cases_path: Path, templates_path: Path,
                  storage_path: Path, provider: dict[str, object]) -> None:
    config = {
        "cases": str(cases_path.resolve()),
        "templates_dir": str(templates_path.resolve()),
        "storage_dir": str(storage_path.resolve()),
        "provider": provider,
    }
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="配置文件；读取其中的 provider 设置")
    parser.add_argument("--provider", choices=("openai-compatible", "ollama"), help="覆盖 provider 类型")
    parser.add_argument("--model", help="覆盖 provider.model 或环境中的模型名称")
    parser.add_argument("--base-url", help="覆盖 provider.base_url 或环境中的服务地址")
    parser.add_argument("--api-key", help="覆盖 provider.api_key/OPENAI_API_KEY")
    parser.add_argument("--timeout", type=int, default=180, help="每次模型请求的超时秒数")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout 必须大于 0")

    provider = _provider_config(args, parser)
    environment = os.environ.copy()
    source_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + source_pythonpath if source_pythonpath else ""
    )

    with TemporaryDirectory(prefix="prompt-arena-dataset-import-export-") as temporary:
        work = Path(temporary)
        source_path = work / "source.jsonl"
        source_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in CASE_FIXTURE),
            encoding="utf-8",
        )
        templates_path = work / "templates"
        templates_path.mkdir()
        (templates_path / "dataset-import-export-smoke.txt").write_text(
            "{{input.text}}", encoding="utf-8"
        )
        empty_cases_path = work / "empty-cases.jsonl"
        empty_cases_path.write_text("", encoding="utf-8")
        storage_path = work / "results"
        config_path = work / "prompt-arena.yaml"
        _write_config(config_path, empty_cases_path, templates_path, storage_path, provider)

        import_command = [
            sys.executable, "-m", "prompt_arena.cli", "dataset", "import", str(source_path),
            "--config", str(config_path), "--format", "jsonl", "--input-field", "input",
            "--expected-field", "expected", "--id-field", "id", "--name",
            "CLI dataset import/export smoke",
        ]
        _, imported = _run_cli(import_command, environment, timeout=60)
        expected_ids = [case["id"] for case in CASE_FIXTURE]
        if imported.get("imported_count") != len(CASE_FIXTURE):
            raise AssertionError(f"导入数量不符：{imported}")
        if imported.get("failed_count") != 0 or imported.get("imported_ids") != expected_ids:
            raise AssertionError(f"导入 ID 或失败数量不符：{imported}")
        dataset_id = imported.get("dataset_id")
        if not isinstance(dataset_id, str) or not dataset_id:
            raise AssertionError(f"导入结果缺少 dataset_id：{imported}")

        run_command = [
            sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
            "--dataset-id", dataset_id, "--template", TEMPLATE_NAME,
        ]
        _, run_result = _run_cli(run_command, environment, args.timeout * len(CASE_FIXTURE) * 4 + 30)
        if run_result.get("case_count") != len(CASE_FIXTURE):
            raise AssertionError(f"评测数量不符：{run_result}")
        if run_result.get("selected_case_ids") != expected_ids:
            raise AssertionError(f"评测选择的样本 ID 不符：{run_result}")
        if run_result.get("provider_errors"):
            raise AssertionError(f"模型 provider 报错：{run_result['provider_errors']}")
        evaluation_id = run_result.get("evaluation_id")
        if not isinstance(evaluation_id, str) or not evaluation_id:
            raise AssertionError(f"评测结果缺少 evaluation_id：{run_result}")

        evaluation_path = storage_path / f"{evaluation_id}.json"
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
        if evaluation.get("selected_case_ids") != expected_ids:
            raise AssertionError(f"已保存评测中的样本 ID 不符：{evaluation.get('selected_case_ids')}")
        rows = [row for variant in evaluation.get("variants", []) for row in variant.get("rows", [])]
        if len(rows) != len(CASE_FIXTURE):
            raise AssertionError(f"已保存评测行数不符：应为 {len(CASE_FIXTURE)}，实际为 {len(rows)}")
        invalid_rows = [
            row for row in rows
            if not isinstance(row.get("response"), str) or not row["response"].strip() or row.get("error")
        ]
        if invalid_rows:
            raise AssertionError(f"已保存评测包含空回答或 provider 错误：{invalid_rows}")

        exported_path = work / "exported.jsonl"
        export_command = [
            sys.executable, "-m", "prompt_arena.cli", "dataset", "export", "--config",
            str(config_path), "--dataset-id", dataset_id, "--output", str(exported_path),
        ]
        _, exported = _run_cli(export_command, environment, timeout=60)
        if exported.get("dataset_id") != dataset_id or exported.get("exported_count") != len(CASE_FIXTURE):
            raise AssertionError(f"导出结果的 ID 或数量不符：{exported}")

        try:
            exported_cases = [
                json.loads(line)
                for line in exported_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except json.JSONDecodeError as error:
            raise AssertionError(f"导出的文件不是有效 JSONL：{error}") from None
        if len(exported_cases) != len(CASE_FIXTURE):
            raise AssertionError(f"JSONL 导出行数不符：{len(exported_cases)}")
        expected_by_id = {case["id"]: case for case in CASE_FIXTURE}
        actual_by_id = {case.get("id"): case for case in exported_cases}
        if set(actual_by_id) != set(expected_by_id):
            raise AssertionError(f"导出的样本 ID 不符：{list(actual_by_id)}")
        for case_id, source_case in expected_by_id.items():
            exported_case = actual_by_id[case_id]
            if exported_case.get("input") != {"text": source_case["input"]}:
                raise AssertionError(f"样本 {case_id} 的 input 导出不符：{exported_case.get('input')}")
            if exported_case.get("expected") != source_case["expected"]:
                raise AssertionError(f"样本 {case_id} 的 expected 导出不符：{exported_case.get('expected')}")
            if exported_case.get("checks") != [
                {"type": "exact", "expected": source_case["expected"]}
            ]:
                raise AssertionError(f"样本 {case_id} 的 checks 导出不符：{exported_case.get('checks')}")
            if exported_case.get("tags") != []:
                raise AssertionError(f"样本 {case_id} 的 tags 导出不符：{exported_case.get('tags')}")

        print(json.dumps({
            "dataset_id": dataset_id,
            "evaluation_id": evaluation_id,
            "imported_count": imported["imported_count"],
            "evaluated_case_ids": run_result["selected_case_ids"],
            "exported_count": exported["exported_count"],
            "provider": provider["type"],
            "model": provider["model"],
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

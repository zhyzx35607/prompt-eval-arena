"""通过真实模型调用验证回答变化页面、持久化和导出。"""

import csv
import io
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from statistics import mean, median
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.conversation import ConversationRunner
from prompt_arena.cli import ChineseArgumentParser
from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


def request(base_url: str, path: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    call = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(call, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        body = error.read()
        error.close()
        return error.code, body


def require_model_credentials(provider: dict) -> None:
    kind = str(provider.get("type", "openai-compatible")).lower().replace("_", "-")
    if kind == "ollama" or str(provider.get("api_key", "")).strip():
        return

    hostname = (urlsplit(str(provider.get("base_url", ""))).hostname or "").lower()
    if hostname in {"localhost", "127.0.0.1", "::1"}:
        return
    raise RuntimeError(
        "未通过：没有模型服务凭据。请在配置中填写 provider.api_key，或设置配置引用的环境变量。"
    )


def validate_result(result: dict, experiment_id: str, phrase: str) -> int:
    if result.get("id") != experiment_id:
        raise RuntimeError("重新打开的实验编号与启动时不一致")
    if result.get("status") != "completed":
        errors = [
            answer.get("error", "")
            for group in result.get("groups", [])
            for answer in group.get("answers", [])
            if answer.get("error")
        ]
        if any("模型或服务提供方不支持温度参数" in error for error in errors):
            raise RuntimeError(
                "未通过：模型或服务提供方不支持温度参数。请为此实验选择支持温度设置的模型。"
            )
        raise RuntimeError(f"未通过：模型调用没有全部成功。状态为 {result.get('status')}，错误为 {errors}")

    groups = result.get("groups", [])
    if [group.get("temperature") for group in groups] != [0.2, 0.8]:
        raise RuntimeError("保存的温度分组与请求不一致")

    answer_count = 0
    for group in groups:
        answers = group.get("answers", [])
        if group.get("repetitions") != 2 or len(answers) != 2:
            raise RuntimeError("每个温度分组应保存两条回答")
        statistics = group.get("statistics")
        if not isinstance(statistics, dict):
            raise RuntimeError("实验没有保存分组统计")
        group_latencies = []
        group_lengths = []
        group_hits = 0
        for answer in answers:
            response = answer.get("response")
            latency = answer.get("latency_ms")
            output_length = answer.get("output_length")
            if not isinstance(response, str) or not response.strip():
                raise RuntimeError("实验包含空回答")
            if not isinstance(latency, (int, float)) or latency < 0:
                raise RuntimeError("回答缺少有效耗时")
            if not isinstance(output_length, int) or output_length != len(response):
                raise RuntimeError("回答输出长度与保存文本不一致")
            expected_hit = phrase.casefold() in response.casefold()
            if phrase and answer.get("phrase_hit") is not expected_hit:
                raise RuntimeError("保存的短语命中结果与回答内容不一致")
            group_latencies.append(latency)
            group_lengths.append(output_length)
            group_hits += bool(answer.get("phrase_hit"))
            answer_count += 1
        for field, values in (("latency_ms", group_latencies), ("output_length", group_lengths)):
            actual = statistics.get(field, {})
            expected = {
                "min": min(values),
                "median": round(median(values), 1),
                "max": max(values),
                "average": round(mean(values), 1),
            }
            if actual != expected:
                raise RuntimeError(f"{field} 统计与本组回答记录不一致")
        if phrase and statistics.get("phrase_hit_count") != group_hits:
            raise RuntimeError("分组短语命中次数与实际回答不一致")
    if answer_count != 4:
        raise RuntimeError(f"应保存四条真实回答，实际为 {answer_count} 条")
    return answer_count


def validate_csv_rows(rows: list[dict[str, str]], experiment: dict) -> None:
    expected_rows = []
    for group in experiment.get("groups", []):
        for answer in group.get("answers", []):
            expected_rows.append({
                "experiment_id": experiment["id"],
                "model": experiment["model"],
                "provider": experiment["provider"],
                "question": experiment["question"],
                "phrase": experiment.get("phrase", ""),
                "temperature": group["temperature"],
                "repetition": answer["repetition"],
                "status": answer["status"],
                "response": answer["response"],
                "latency_ms": answer["latency_ms"],
                "output_length": answer["output_length"],
                "phrase_hit": answer["phrase_hit"],
                "error": answer["error"],
            })
    if len(rows) != len(expected_rows):
        raise RuntimeError(f"CSV 应包含 {len(expected_rows)} 条回答，实际为 {len(rows)} 条")
    for index, (row, expected) in enumerate(zip(rows, expected_rows), start=1):
        if any(row.get(key, "") != ("" if value is None else str(value)) for key, value in expected.items()):
            raise RuntimeError(f"CSV 第 {index} 条记录与页面回答、耗时或命中结果不一致")


def main() -> int:
    parser = ChineseArgumentParser(description="通过真实模型调用验证回答变化实验。")
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "examples/openai-compatible.yaml",
        help="模型配置文件，默认使用 examples/openai-compatible.yaml",
    )
    parser.add_argument("--model", help="覆盖配置中的模型名称")
    parser.add_argument(
        "--question",
        default="请用两句话说明，为什么同一个语言模型对同一问题可能给出不同措辞？",
        help="发送给真实模型的问题",
    )
    parser.add_argument("--phrase", default="温度", help="统计各组回答中此短语的实际命中次数")
    parser.add_argument("--wait-timeout", type=int, default=900, help="等待四次真实模型调用完成的秒数")
    args = parser.parse_args()

    config_path = args.config.expanduser().resolve()
    if not config_path.is_file():
        print(f"未通过：找不到模型配置文件 {config_path}", file=sys.stderr)
        return 2

    os.chdir(ROOT)
    try:
        config, _ = load_config(config_path)
        provider = dict(config.get("provider", {}))
        if args.model:
            provider["model"] = args.model.strip()
        if not str(provider.get("model", "")).strip():
            raise RuntimeError("未通过：模型配置缺少 provider.model")
        require_model_credentials(provider)
        config["provider"] = provider

        cases = load_cases(config["cases_path"])
        runner = EvaluationRunner(config, cases, config["storage_path"])
        conversation_runner = ConversationRunner(config, config["storage_path"])
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            create_handler(config, runner, conversation_runner),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            status, body = request(base_url, "/api/answer-variation/models")
            if status != 200:
                raise RuntimeError(f"模型列表接口返回 HTTP {status}: {body.decode('utf-8', 'replace')}")
            models = json.loads(body)
            selected_model = str(provider["model"])
            if selected_model not in {item.get("id") for item in models.get("models", [])}:
                raise RuntimeError(f"当前服务未提供已配置模型 {selected_model}")

            status, body = request(
                base_url,
                "/api/answer-variation/experiments",
                {
                    "question": args.question,
                    "model": selected_model,
                    "phrase": args.phrase,
                    "groups": [
                        {"temperature": 0.2, "repetitions": 2},
                        {"temperature": 0.8, "repetitions": 2},
                    ],
                },
            )
            if status != 201:
                message = body.decode("utf-8", "replace")
                if "模型或服务提供方不支持温度参数" in message:
                    raise RuntimeError(
                        "未通过：模型或服务提供方不支持温度参数。请为此实验选择支持温度设置的模型。"
                    )
                raise RuntimeError(f"启动实验接口返回 HTTP {status}: {message}")
            experiment = json.loads(body)
            experiment_id = experiment["id"]
            deadline = time.monotonic() + args.wait_timeout
            while experiment.get("status") not in {"completed", "completed_with_errors", "interrupted"}:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"实验 {experiment_id} 在 {args.wait_timeout} 秒内未完成")
                time.sleep(0.25)
                status, body = request(
                    base_url, f"/api/answer-variation/experiments/{experiment_id}"
                )
                if status != 200:
                    raise RuntimeError(f"读取实验接口返回 HTTP {status}: {body.decode('utf-8', 'replace')}")
                experiment = json.loads(body)

            answer_count = validate_result(experiment, experiment_id, args.phrase)
            status, reopened_body = request(
                base_url, f"/api/answer-variation/experiments/{experiment_id}"
            )
            if status != 200:
                raise RuntimeError(f"重新打开实验失败，HTTP {status}")
            reopened = json.loads(reopened_body)
            if reopened != experiment:
                raise RuntimeError("重新打开的实验与完成时的结果不一致")

            status, json_body = request(
                base_url, f"/api/answer-variation/experiments/{experiment_id}.json"
            )
            if status != 200 or json.loads(json_body) != reopened:
                raise RuntimeError("JSON 导出与重新打开的实验记录不一致")
            status, csv_body = request(
                base_url, f"/api/answer-variation/experiments/{experiment_id}.csv"
            )
            if status != 200:
                raise RuntimeError(f"CSV 导出返回 HTTP {status}")
            csv_rows = list(csv.DictReader(io.StringIO(csv_body.decode("utf-8-sig"))))
            validate_csv_rows(csv_rows, reopened)

            print(
                f"通过：真实模型 {selected_model} 完成两个温度、每组两次调用，共 {answer_count} 条回答。"
            )
            print(f"实验编号：{experiment_id}")
            print(f"结果目录：{config['storage_path']}")
            print("页面重开、JSON 导出及 CSV 导出均与保存的回答记录一致。")
            return 0
        finally:
            server.shutdown()
            server.server_close()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, URLError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

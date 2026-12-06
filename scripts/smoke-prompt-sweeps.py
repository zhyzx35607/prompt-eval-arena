"""Exercise prompt sweep preview, real model calls, saved results, and promotion."""

import argparse
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


def request_json(url: str, payload: dict | None = None) -> dict | list:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type": "application/json"} if body else {})
    with urlopen(request, timeout=3600) as response:
        return json.loads(response.read())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-config", type=Path,
                        default=os.environ.get("ARENA_PROVIDER_CONFIG"),
                        help="config for a real local or hosted provider")
    parser.add_argument("--case-id", action="append",
                        help="case id to include; repeat to select a smaller smoke dataset")
    parser.add_argument("--tag", action="append", help="case tag to include; repeat to filter by tags")
    args = parser.parse_args()
    if args.provider_config is None:
        parser.error("pass --provider-config or set ARENA_PROVIDER_CONFIG")
    config_path = args.provider_config.resolve()
    if not config_path.is_file():
        parser.error(f"provider config file not found: {config_path}")

    os.chdir(ROOT)
    config, _ = load_config(config_path)
    config["storage_path"] = ROOT / ".prompt-arena" / "prompt-sweep-smoke-results"
    cases = load_cases(config["cases_path"])
    runner = EvaluationRunner(config, cases, config["storage_path"])
    spec_path = ROOT / "examples" / "prompt_sweeps" / "invoice_extraction.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        selection = {"case_ids": args.case_id, "tags": args.tag, "tag_match": "any"}
        preview = request_json(base_url + "/api/prompt-sweeps/preview", spec | selection)
        combinations = preview.get("combinations", [])
        if len(combinations) != 4:
            raise RuntimeError(f"Expected four prompt combinations, got {len(combinations)}")
        expected_calls = preview["case_count"] * len(combinations)
        if preview.get("call_count") != expected_calls:
            raise RuntimeError(f"Preview call count should be {expected_calls}, got {preview.get('call_count')}")
        if any(not combination.get("prompts") for combination in combinations):
            raise RuntimeError("Preview did not include the exact rendered prompts")

        result = request_json(base_url + "/api/prompt-sweeps", spec | selection | {
            "selected_indices": [combination["index"] for combination in combinations],
        })
        evaluation_id = result["id"]
        result_path = config["storage_path"] / f"{evaluation_id}.json"
        if not result_path.is_file():
            raise RuntimeError(f"The evaluator did not save {result_path}")
        reopened = request_json(base_url + f"/api/prompt-sweeps/{evaluation_id}")
        saved = json.loads(result_path.read_text(encoding="utf-8"))
        if reopened != saved:
            raise RuntimeError("Reopened sweep result did not match the saved evaluation")

        prompt_by_combination = {
            combination["name"]: {item["case_id"]: item["prompt"] for item in combination["prompts"]}
            for combination in combinations
        }
        variants = reopened.get("variants", [])
        if len(variants) != 4:
            raise RuntimeError(f"Expected four saved variants, got {len(variants)}")
        scored_rows = 0
        reported_usage = {"input_tokens": 0, "output_tokens": 0}
        measured_usage_rows = 0
        for variant in variants:
            expected_prompts = prompt_by_combination.get(variant["name"])
            if expected_prompts is None:
                raise RuntimeError(f"Saved variant was not in preview: {variant['name']}")
            rows = variant.get("rows", [])
            if len(rows) != reopened.get("case_count") or variant.get("case_count") != len(rows):
                raise RuntimeError(f"{variant['name']} did not save one scored row per case")
            for row in rows:
                if row.get("error") or not row.get("response", "").strip():
                    raise RuntimeError(f"{variant['name']} failed for {row.get('case_id')}: {row.get('error', 'empty answer')}")
                if row.get("prompt") != expected_prompts.get(row["case_id"]):
                    raise RuntimeError(f"Saved prompt attribution changed for {variant['name']} / {row['case_id']}")
                checks = row.get("checks")
                if not isinstance(checks, list) or not checks or any(type(check.get("passed")) is not bool for check in checks):
                    raise RuntimeError(f"{variant['name']} did not save valid score checks for {row['case_id']}")
                if row.get("passed") is not all(check["passed"] for check in checks):
                    raise RuntimeError(f"{variant['name']} saved an inconsistent score for {row['case_id']}")
                usage = [row.get("input_tokens"), row.get("output_tokens")]
                if any(value is not None and type(value) is not int for value in usage):
                    raise RuntimeError(f"{variant['name']} saved invalid token usage for {row['case_id']}")
                if any(value is not None for value in usage):
                    measured_usage_rows += 1
                    for key, value in zip(reported_usage, usage):
                        if value is not None:
                            reported_usage[key] += value
                scored_rows += 1
            passed_cases = sum(row["passed"] for row in rows)
            if variant.get("passed_cases") != passed_cases or variant.get("pass_rate") != round(passed_cases / len(rows), 4):
                raise RuntimeError(f"{variant['name']} saved inconsistent variant score totals")
        if scored_rows != expected_calls:
            raise RuntimeError(f"Expected {expected_calls} scored model calls, got {scored_rows}")

        best_name = reopened["leaderboard"][0]["name"]
        promoted = request_json(base_url + "/api/prompt-sweeps/promote", {
            "evaluation_id": evaluation_id,
            "variant_name": best_name,
        })
        variant = next(item for item in variants if item["name"] == best_name)
        if promoted != {"name": variant["name"], "template": variant["template"]}:
            raise RuntimeError("Promoted variant did not produce the ordinary prompt-editor payload")

        print(json.dumps({
            "evaluation_id": evaluation_id,
            "model": reopened.get("model"),
            "variant_count": len(variants),
            "case_count": reopened.get("case_count"),
            "model_calls": expected_calls,
            "scored_rows": scored_rows,
            "token_usage": reported_usage if measured_usage_rows else None,
            "usage_reported_for_rows": measured_usage_rows,
            "passing_cases": {variant["name"]: variant["passed_cases"] for variant in variants},
            "reopened_saved_result": True,
            "promoted_variant": best_name,
            "result_file": str(result_path),
            "leaderboard": reopened.get("leaderboard"),
        }, ensure_ascii=False, indent=2))
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

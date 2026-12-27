import json
import sys
from uuid import uuid4

import pytest
import yaml

import prompt_arena.cli as cli
from prompt_arena.providers import Provider


def _case(case_id):
    return {
        "id": case_id,
        "input": {"text": f"Question for {case_id}"},
        "expected": "answer",
        "tags": ["rerun-test"],
        "checks": [
            {"type": "exact", "expected": "answer"},
            {"type": "contains", "value": "answer"},
            {"type": "json_parse"},
            {"type": "non_empty"},
        ],
    }


def _row(case, passed_check_count, *, error=None):
    checks = [] if error else [
        {"type": check["type"], "passed": index < passed_check_count}
        for index, check in enumerate(case["checks"])
    ]
    row = {
        "case_id": case["id"],
        "case": case,
        "input": case["input"],
        "expected": case["expected"],
        "tags": case["tags"],
        "response": "answer",
        "checks": checks,
        "passed": not error and passed_check_count == len(checks),
    }
    if error:
        row["error"] = error
    return row


def _write_config(tmp_path, *, provider=None):
    storage_path = tmp_path / "results"
    storage_path.mkdir()
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config = {
        "cases": str(cases_path),
        "storage_dir": str(storage_path),
    }
    if provider is not None:
        config["provider"] = provider
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return config_path, storage_path


def _save_evaluation(storage_path, variants, *, provider=None, generation_settings=None):
    evaluation_id = str(uuid4())
    evaluation = {
        "id": evaluation_id,
        "model": "saved-model",
        "variants": variants,
    }
    if provider is not None:
        evaluation["provider"] = provider
    if generation_settings is not None:
        evaluation["generation_settings"] = generation_settings
    (storage_path / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation), encoding="utf-8",
    )
    return evaluation


@pytest.fixture
def forbid_runner(monkeypatch):
    def unexpected_runner(*args, **kwargs):
        pytest.fail("this command must not initialize an evaluation runner")

    monkeypatch.setattr(cli, "EvaluationRunner", unexpected_runner)


def test_rerun_failed_uses_or_filters_and_only_matching_snapshots(
    tmp_path, monkeypatch, capsys,
):
    configured_provider = {
        "type": "openai-compatible",
        "base_url": "https://configured.example/v1",
        "api_key": "configured-key",
        "timeout": 45,
    }
    config_path, storage_path = _write_config(tmp_path, provider=configured_provider)
    prompt_file = tmp_path / "revised-prompt.txt"
    prompt_file.write_text("Revised template: {{input.text}}", encoding="utf-8")
    errored_case = _case("provider-error")
    low_score_case = _case("below-threshold")
    boundary_case = _case("at-threshold")
    higher_score_case = _case("above-threshold")
    unrelated_case = _case("other-variant-only")
    target_variant = {
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "generation_settings": {"model": "variant-snapshot-model"},
        "rows": [
            _row(errored_case, 4, error="provider unavailable"),
            _row(low_score_case, 1),
            _row(boundary_case, 2),
            _row(higher_score_case, 3),
        ],
    }
    evaluation = _save_evaluation(
        storage_path,
        [
            target_variant,
            {
                "name": "Other Prompt",
                "template": "Other template",
                "rows": [_row(unrelated_case, 0)],
            },
        ],
        provider="ollama",
        generation_settings={"temperature": 0.65},
    )
    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, run_storage_path):
            captured["config"] = config
            captured["cases"] = cases

        def run(self, variants, **options):
            captured["variants"] = variants
            captured["options"] = options
            return {
                "id": "rerun-evaluation-id",
                "model": "rerun-model",
                "case_count": len(options["case_snapshots"]),
                "selected_case_ids": [case["id"] for case in options["case_snapshots"]],
                "leaderboard": [],
                "variants": [],
            }

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--prompt-file", str(prompt_file),
        "--errors", "--below-score", "0.5",
    ])

    cli.main()
    stdout = capsys.readouterr().out
    assert stdout.startswith("本次将重跑 2 条样例：")
    output = json.loads(stdout.partition("\n")[2])

    assert captured["config"]["provider"] == configured_provider
    assert [case["id"] for case in captured["options"]["case_snapshots"]] == [
        errored_case["id"], low_score_case["id"],
    ]
    assert captured["options"]["case_snapshots"] == [errored_case, low_score_case]
    assert captured["variants"] == [{
        "name": "Target Prompt",
        "template": "Revised template: {{input.text}}",
    }]
    assert captured["options"]["rerun_source"] == {
        "evaluation_id": evaluation["id"],
        "variant_name": "Target Prompt",
        "case_ids": [errored_case["id"], low_score_case["id"]],
    }
    assert captured["options"]["provider_settings"] == {
        "type": "ollama",
        "model": "variant-snapshot-model",
        "temperature": 0.65,
    }
    assert output["selected_case_ids"] == [errored_case["id"], low_score_case["id"]]


def test_rerun_failed_errors_only_requests_execution_errors_and_timeouts(
    tmp_path, monkeypatch, capsys,
):
    config_path, storage_path = _write_config(tmp_path, provider={
        "type": "openai-compatible",
        "base_url": "http://127.0.0.1:8000/v1",
        "model": "saved-model",
    })
    provider_error = _case("provider-error")
    timed_out = _case("request-timeout")
    low_score = _case("completed-low-score")
    provider_error["checks"] = [{"type": "exact", "expected": "answer"}]
    timed_out["checks"] = [{"type": "exact", "expected": "answer"}]
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [
            _row(provider_error, 0, error="provider unavailable"),
            _row(low_score, 0),
            _row(timed_out, 0, error="request timed out"),
        ],
    }], provider="openai-compatible")
    requests = []

    def generate_messages(self, messages):
        requests.append(messages)
        return "answer", 1.0, {"prompt_tokens": 1, "completion_tokens": 1}

    monkeypatch.setattr(Provider, "generate_messages", generate_messages)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--errors",
    ])

    cli.main()

    stdout = capsys.readouterr().out
    assert stdout.startswith("本次将重跑 2 条样例：provider-error, request-timeout\n")
    output = json.loads(stdout.partition("\n")[2])
    assert requests == [
        [{"role": "user", "content": "Saved template: Question for provider-error"}],
        [{"role": "user", "content": "Saved template: Question for request-timeout"}],
    ]
    rerun = json.loads((storage_path / f"{output['evaluation_id']}.json").read_text(
        encoding="utf-8",
    ))
    assert rerun["selected_case_ids"] == [provider_error["id"], timed_out["id"]]
    assert [row["case"] for row in rerun["variants"][0]["rows"]] == [provider_error, timed_out]
    assert rerun["rerun_source"] == {
        "evaluation_id": evaluation["id"],
        "variant_name": "Target Prompt",
        "case_ids": [provider_error["id"], timed_out["id"]],
    }
    assert (storage_path / f"{evaluation['id']}.json").is_file()


@pytest.mark.parametrize("filters", [
    pytest.param(["--below-score", "0.5"], id="score-threshold"),
    pytest.param(["--errors"], id="execution-errors"),
])
def test_rerun_failed_does_not_construct_runner_when_no_rows_match(
    tmp_path, monkeypatch, capsys, forbid_runner, filters,
):
    config_path, storage_path = _write_config(tmp_path)
    boundary_case = _case("exactly-at-threshold")
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "rows": [_row(boundary_case, 2)],
    }])

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        *filters,
    ])

    cli.main()

    output = capsys.readouterr().out
    assert "本次将重跑 0 条样例" in output
    assert "没有符合条件的样例" in output
    assert list(storage_path.glob("*.json")) == [storage_path / f"{evaluation['id']}.json"]


def test_preview_failed_lists_only_execution_errors_without_constructing_runner(
    tmp_path, monkeypatch, capsys, forbid_runner,
):
    config_path, storage_path = _write_config(tmp_path)
    first_error = _case("provider-error-one")
    second_error = _case("provider-error-two")
    low_score = _case("completed-low-score")
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [
            _row(first_error, 0, error="provider unavailable"),
            _row(low_score, 1),
            _row(second_error, 0, error="request timed out"),
        ],
    }])

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "preview-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
    ])

    cli.main()

    output = capsys.readouterr().out
    assert "执行错误样例共 2 条" in output
    assert first_error["id"] in output
    assert second_error["id"] in output
    assert low_score["id"] not in output


def test_preview_failed_reports_no_rerun_when_there_are_no_execution_errors(
    tmp_path, monkeypatch, capsys, forbid_runner,
):
    config_path, storage_path = _write_config(tmp_path)
    low_score = _case("completed-low-score")
    passed = _case("completed-passing")
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [
            _row(low_score, 1),
            _row(passed, len(passed["checks"])),
        ],
    }])

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "preview-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
    ])

    cli.main()

    output = capsys.readouterr().out
    assert "执行错误样例共 0 条" in output
    assert "无需重跑" in output
    assert low_score["id"] not in output
    assert passed["id"] not in output


@pytest.mark.parametrize(("command", "filters"), [
    ("preview-failed", []),
    ("rerun-failed", ["--errors"]),
])
def test_failed_commands_report_missing_source_case_snapshot(
    tmp_path, monkeypatch, capsys, forbid_runner, command, filters,
):
    config_path, storage_path = _write_config(tmp_path)
    row = _row(_case("missing-source-case"), 0, error="provider unavailable")
    del row["case"]
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [row],
    }])
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", command,
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        *filters,
    ])

    with pytest.raises(SystemExit) as failure:
        cli.main()

    assert failure.value.code == 2
    assert '源评测未保存样例“missing-source-case”的有效快照' in capsys.readouterr().err


@pytest.mark.parametrize(("provider", "missing_field"), [
    pytest.param(None, "provider.api_key", id="default-openai-provider-needs-key"),
    pytest.param({
        "type": "openai-compatible",
        "base_url": "https://api.openai.com/v1",
        "api_key": "${PROMPT_ARENA_TEST_RERUN_API_KEY}",
    }, "provider.api_key", id="missing-api-key"),
])
def test_rerun_failed_reports_incomplete_model_configuration(
    tmp_path, monkeypatch, capsys, forbid_runner, provider, missing_field,
):
    monkeypatch.delenv("PROMPT_ARENA_TEST_RERUN_API_KEY", raising=False)
    config_path, storage_path = _write_config(tmp_path, provider=provider)
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [_row(_case("provider-error"), 0, error="provider unavailable")],
    }], provider="openai-compatible")
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--errors",
    ])

    with pytest.raises(SystemExit) as failure:
        cli.main()

    assert failure.value.code == 2
    error = capsys.readouterr().err
    assert "模型配置不足" in error
    assert "--config" in error
    assert missing_field in error


def test_rerun_failed_accepts_provider_defaults_from_saved_ollama_run(
    tmp_path, monkeypatch, capsys,
):
    config_path, storage_path = _write_config(tmp_path)
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [_row(_case("provider-error"), 0, error="provider unavailable")],
    }], provider="ollama")
    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, run_storage_path):
            captured["config"] = config

        def run(self, variants, **options):
            captured["options"] = options
            return {
                "id": "rerun-evaluation-id",
                "variants": [],
                "case_count": len(options["case_snapshots"]),
                "selected_case_ids": [case["id"] for case in options["case_snapshots"]],
                "leaderboard": [],
            }

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--errors",
    ])

    cli.main()

    assert captured["options"]["provider_settings"]["type"] == "ollama"
    assert captured["options"]["provider_settings"]["model"] == "saved-model"
    assert capsys.readouterr().out.startswith("本次将重跑 1 条样例：provider-error")


def test_rerun_failed_uses_provider_default_when_saved_run_has_no_model(
    tmp_path, monkeypatch, capsys,
):
    config_path, storage_path = _write_config(tmp_path, provider={"type": "ollama"})
    failed_case = _case("provider-error")
    failed_case["checks"] = [{"type": "exact", "expected": "answer"}]
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [_row(failed_case, 0, error="provider unavailable")],
    }], provider="ollama")
    evaluation.pop("model")
    (storage_path / f"{evaluation['id']}.json").write_text(
        json.dumps(evaluation), encoding="utf-8",
    )
    requested_models = []

    def generate_messages(provider, messages):
        requested_models.append(provider.model)
        return "answer", 1.0, {"prompt_tokens": 1, "completion_tokens": 1}

    monkeypatch.setattr(Provider, "generate_messages", generate_messages)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--errors",
    ])

    cli.main()

    output = json.loads(capsys.readouterr().out.partition("\n")[2])
    rerun = json.loads((storage_path / f"{output['evaluation_id']}.json").read_text(
        encoding="utf-8",
    ))
    assert requested_models == ["llama3.2"]
    assert rerun["model"] == "llama3.2"

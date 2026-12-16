"""Persist one-case prompt trials linked to saved evaluation results."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any


class PromptTrialStore:
    def __init__(self, storage_dir: Path):
        self.directory = storage_dir / "prompt-trials"
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def _evaluation_path(self, evaluation_id: str) -> Path:
        if not isinstance(evaluation_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", evaluation_id):
            raise ValueError("评测编号无效")
        return self.directory / f"{evaluation_id}.json"

    def _read(self, path: Path, fallback: Any) -> Any:
        if not path.is_file():
            return fallback
        return json.loads(path.read_text(encoding="utf-8"))

    def _write(self, path: Path, value: Any) -> None:
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)

    @staticmethod
    def _score(row: dict[str, Any]) -> float | None:
        checks = row.get("checks")
        if not isinstance(checks, list) or not checks:
            return None
        scored_checks = [
            check for check in checks
            if isinstance(check, dict) and isinstance(check.get("passed"), bool)
        ]
        if not scored_checks:
            return None
        return round(sum(check["passed"] for check in scored_checks) / len(scored_checks), 4)

    @staticmethod
    def _answer(row: dict[str, Any], template: str) -> dict[str, Any]:
        result = {
            "template": template,
            "prompt": row.get("prompt", template),
            "response": row.get("response", ""),
            "checks": row.get("checks", []),
            "passed": row.get("passed", False),
            "score": PromptTrialStore._score(row),
        }
        for field in ("latency_ms", "input_tokens", "output_tokens", "error"):
            if field in row:
                result[field] = row[field]
        return result

    def get_for_case(self, evaluation_id: str, case_id: str) -> dict[str, Any]:
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("样本编号无效")
        path = self._evaluation_path(evaluation_id)
        saved = self._read(path, {"evaluation_id": evaluation_id, "trials": []})
        return {
            "evaluation_id": evaluation_id,
            "case_id": case_id,
            "trials": [trial for trial in saved.get("trials", []) if trial.get("case_id") == case_id],
        }

    def create(
        self,
        runner: Any,
        evaluation: dict[str, Any],
        case_id: str,
        variant_name: str,
        prompt: str,
    ) -> dict[str, Any]:
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("请选择一道已保存的样例")
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("请选择原提示词版本")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("请输入新提示词")

        variants = evaluation.get("variants")
        source = next(
            (item for item in variants or [] if isinstance(item, dict) and item.get("name") == variant_name),
            None,
        )
        if not isinstance(source, dict):
            raise ValueError("找不到原提示词版本")
        source_template = source.get("template")
        if not isinstance(source_template, str):
            raise ValueError("原评测未保存提示词模板")
        source_rows = source.get("rows", [])
        source_row = next(
            (row for row in source_rows if isinstance(row, dict) and row.get("case_id") == case_id),
            None,
        )
        if not isinstance(source_row, dict):
            raise ValueError("原评测中找不到这道样例")
        case = source_row.get("case")
        if not isinstance(case, dict) or case.get("id") != case_id:
            raise ValueError("原评测未保存完整样例快照，无法安全试跑")
        if case.get("case_type") == "multiturn":
            raise ValueError("多轮对话样例必须在多轮评测工作区试跑")

        evaluation_generation = evaluation.get("generation_settings")
        if not isinstance(evaluation_generation, dict):
            evaluation_generation = {
                "provider": evaluation.get("provider"),
                "model": evaluation.get("model"),
                "temperature": evaluation.get("temperature", 0),
            }
        source_generation = source.get("generation_settings")
        if not isinstance(source_generation, dict):
            source_generation = {}
        settings = {
            key: value
            for key, value in {
                "type": source_generation.get("provider", evaluation.get("provider")),
                "model": source_generation.get("model", source.get("model", evaluation.get("model"))),
                "temperature": source_generation.get(
                    "temperature", evaluation_generation.get("temperature", evaluation.get("temperature", 0))
                ),
            }.items()
            if value is not None
        }
        result = runner.run(
            [{"name": variant_name, "template": prompt}],
            case_snapshots=[case],
            provider_settings=settings,
            persist=False,
        )
        new_row = result["variants"][0]["rows"][0]
        if new_row.get("error"):
            raise RuntimeError(new_row["error"])
        trial = {
            "trial_id": str(uuid.uuid4()),
            "evaluation_id": evaluation["id"],
            "case_id": case_id,
            "variant_name": variant_name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "model": result.get("model", ""),
            "provider": result.get("provider", ""),
            "temperature": result.get("temperature", 0),
            "source": {
                "evaluation": {
                    key: evaluation[key]
                    for key in ("id", "created_at", "provider", "model", "temperature", "generation_settings")
                    if key in evaluation
                },
                "variant": {
                    key: source[key]
                    for key in ("name", "template", "model", "generation_settings")
                    if key in source
                },
                "case": case,
            },
            "original": self._answer(source_row, source_template),
            "trial": self._answer(new_row, prompt),
        }
        path = self._evaluation_path(evaluation["id"])
        with self._lock:
            saved = self._read(path, {"evaluation_id": evaluation["id"], "trials": []})
            saved["trials"].append(trial)
            self._write(path, saved)
        return trial

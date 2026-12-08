"""Save named prompt revisions and rerun selected cases from saved evaluations."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any


class PromptRevisionStore:
    def __init__(self, storage_dir: Path):
        self.directory = storage_dir / "prompt-revisions"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.default_path = self.directory / "default.json"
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

    def default(self) -> dict[str, Any] | None:
        return self._read(self.default_path, None)

    def get_for_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        path = self._evaluation_path(evaluation_id)
        saved = self._read(path, {"evaluation_id": evaluation_id, "revisions": []})
        active = self.default() or {}
        for revision in saved["revisions"]:
            revision["is_default"] = (
                active.get("evaluation_id") == evaluation_id
                and active.get("revision_id") == revision["id"]
            )
        saved["default_revision_id"] = active.get("revision_id") if active.get("evaluation_id") == evaluation_id else None
        return saved

    def create(self, runner: Any, evaluation: dict[str, Any], name: str, prompt: str,
               case_ids: list[str], variant_name: str | None = None) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("请为新提示词版本填写名称")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("请输入新提示词")
        if not isinstance(case_ids, list) or not case_ids or any(not isinstance(item, str) or not item for item in case_ids):
            raise ValueError("请选择至少一道样例")
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("所选样例不能重复")

        variants = evaluation.get("variants")
        source = next((item for item in variants or [] if item.get("name") == variant_name), None) if variant_name else None
        if source is None and not variant_name and variants:
            source = variants[0]
        if not isinstance(source, dict):
            raise TypeError("找不到原提示词版本")
        source_rows = source.get("rows", [])
        rows_by_id = {row.get("case_id"): row for row in source_rows if isinstance(row, dict)}
        unknown = set(case_ids) - rows_by_id.keys()
        if unknown:
            raise ValueError(f"原评测中找不到这些样例：{', '.join(sorted(unknown))}")

        selected_rows = [row for row in source_rows if row.get("case_id") in set(case_ids)]
        cases = [row.get("case") for row in selected_rows]
        if any(not isinstance(case, dict) or case.get("id") != row.get("case_id") for case, row in zip(cases, selected_rows)):
            raise ValueError("原评测未保存完整样例快照，无法安全重跑")

        saved = self.get_for_evaluation(evaluation["id"])
        if any(revision["name"].strip().casefold() == name.strip().casefold() for revision in saved["revisions"]):
            raise ValueError("此评测中已存在同名提示词版本")

        generation = evaluation.get("generation_settings") or {
            "provider": evaluation.get("provider"),
            "model": evaluation.get("model"),
            "temperature": evaluation.get("temperature", 0),
        }
        source_generation = source.get("generation_settings") or generation
        settings = {
            key: value for key, value in {
                "type": source_generation.get("provider", evaluation.get("provider")),
                "model": source_generation.get("model", evaluation.get("model")),
                "temperature": source_generation.get("temperature", evaluation.get("temperature", 0)),
            }.items() if value is not None
        }
        result = runner.run(
            [{"name": name.strip(), "template": prompt}],
            case_snapshots=cases,
            provider_settings=settings,
            persist=False,
        )
        rerun_rows = result["variants"][0]["rows"]
        rerun_by_id = {row["case_id"]: row for row in rerun_rows}
        comparisons = []
        for old in selected_rows:
            new = rerun_by_id[old["case_id"]]
            comparisons.append({
                "case_id": old["case_id"],
                "case": new.get("case", old.get("case")),
                "prompt": new["prompt"],
                "response": new["response"],
                "checks": new["checks"],
                "passed": new["passed"],
                "latency_ms": new["latency_ms"],
                "input_tokens": new.get("input_tokens"),
                "output_tokens": new.get("output_tokens"),
                "error": new.get("error"),
                "original_prompt": old.get("prompt", source["template"]),
                "original_response": old.get("response", ""),
                "original_checks": old.get("checks", []),
                "original_passed": old.get("passed", False),
                "original_latency_ms": old.get("latency_ms"),
                "original_input_tokens": old.get("input_tokens"),
                "original_output_tokens": old.get("output_tokens"),
                "original_error": old.get("error"),
            })

        revision = {
            "id": str(uuid.uuid4()),
            "name": name.strip(),
            "prompt": prompt,
            "original_prompt": source["template"],
            "variant_name": source["name"],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "model": settings.get("model", result["model"]),
            "provider": settings.get("type", result["provider"]),
            "temperature": settings.get("temperature", result["temperature"]),
            "generation_settings": result["generation_settings"],
            "selected_case_ids": [row["case_id"] for row in selected_rows],
            "results": comparisons,
        }
        with self._lock:
            latest = self._read(self._evaluation_path(evaluation["id"]), {"evaluation_id": evaluation["id"], "revisions": []})
            if any(item["name"].strip().casefold() == revision["name"].casefold() for item in latest["revisions"]):
                raise ValueError("此评测中已存在同名提示词版本")
            latest["revisions"].append(revision)
            self._write(self._evaluation_path(evaluation["id"]), latest)
        return revision

    def set_default(self, evaluation_id: str, revision_id: str) -> dict[str, Any]:
        collection = self.get_for_evaluation(evaluation_id)
        revision = next((item for item in collection["revisions"] if item.get("id") == revision_id), None)
        if revision is None:
            raise ValueError("找不到要设为默认的提示词版本")
        default = {
            "evaluation_id": evaluation_id,
            "revision_id": revision_id,
            "name": revision["name"],
            "template": revision["prompt"],
        }
        with self._lock:
            self._write(self.default_path, default)
        return default

    def templates_with_default(self, templates: list[dict[str, str]]) -> list[dict[str, str]]:
        active = self.default()
        if not active:
            return templates
        promoted = {"name": active["name"], "template": active["template"]}
        return [promoted] + [template for template in templates if template["name"] != promoted["name"]]

    def report(self, evaluation_id: str, revision_id: str) -> str:
        collection = self.get_for_evaluation(evaluation_id)
        revision = next((item for item in collection["revisions"] if item.get("id") == revision_id), None)
        if revision is None:
            raise ValueError("找不到提示词版本")

        def block(value: str) -> str:
            text = value or "（无内容）"
            fence_length = max(3, max((len(match.group(0)) + 1 for match in re.finditer(r"`+", text)), default=0))
            fence = "`" * fence_length
            return f"{fence}\n{text}\n{fence}"

        lines = [
            f"# 提示词改写对照：{revision['name']}",
            "",
            f"- 原评测：`{evaluation_id}`",
            f"- 原提示词版本：{revision['variant_name']}",
            f"- 模型：{revision.get('model', '未知')}（{revision.get('provider', '未知')}，温度 {revision.get('temperature', '未知')}）",
            f"- 重跑样例：{len(revision['results'])}",
            "",
            "## 原提示词模板",
            "",
            block(revision.get("original_prompt", "")),
            "",
            "## 新提示词",
            "",
            block(revision["prompt"]),
        ]
        for item in revision["results"]:
            lines.extend([
                "",
                f"## 样例 `{item['case_id']}`",
                "",
                "| 版本 | 评分 |",
                "| --- | --- |",
                f"| 原提示词 | {'通过' if item['original_passed'] else '未通过'} |",
                f"| {revision['name']} | {'通过' if item['passed'] else '未通过'} |",
                "",
                "### 原提示词",
                "",
                block(item["original_prompt"]),
                "",
                "### 原答案",
                "",
                block(item["original_response"]),
                *([f"> 原模型调用失败：{item['original_error']}"] if item.get("original_error") else []),
                "",
                "### 原评分器结果",
                "",
                block(json.dumps(item["original_checks"], ensure_ascii=False, indent=2)),
                "",
                f"### 新提示词：{revision['name']}",
                "",
                block(item["prompt"]),
                "",
                "### 新答案",
                "",
                block(item["response"]),
                *([f"> 新模型调用失败：{item['error']}"] if item.get("error") else []),
                "",
                "### 新评分器结果",
                "",
                block(json.dumps(item["checks"], ensure_ascii=False, indent=2)),
            ])
        return "\n".join(lines) + "\n"

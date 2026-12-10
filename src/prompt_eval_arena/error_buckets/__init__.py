"""Classify failed answers from saved prompt evaluations."""

import json
import re
import tempfile
import threading
from pathlib import Path
from typing import Any


DEFAULT_CATEGORIES = ("遗漏要求", "事实错误", "格式错误", "啰嗦", "拒答")
_EVALUATION_ID = re.compile(r"[a-f0-9-]{36}\Z")


class ErrorBucketStore:
    """Persist error categories separately from immutable evaluation results."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".error-buckets"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def get(self, evaluation_id: str) -> dict[str, Any]:
        path = self._path(evaluation_id)
        with self._lock:
            if not path.is_file():
                return {"evaluation_id": evaluation_id, "categories": list(DEFAULT_CATEGORIES), "assignments": {}}
            saved = self._read(path, evaluation_id)
            return {
                "evaluation_id": evaluation_id,
                "categories": saved["categories"],
                "assignments": saved["assignments"],
            }

    def assign(self, evaluation_id: str, case_id: str, variant_name: str, category: str | None) -> dict[str, Any]:
        path = self._path(evaluation_id)
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("样本编号无效")
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("提示词版本无效")
        if category is not None and not isinstance(category, str):
            raise ValueError("问题类型必须是文本或空值")
        normalized_category = category.strip() if isinstance(category, str) else ""
        if normalized_category == "未分类":
            raise ValueError("“未分类”是系统保留的问题类型")
        key = self._assignment_key(case_id, variant_name)

        with self._lock:
            saved = {"evaluation_id": evaluation_id, "categories": list(DEFAULT_CATEGORIES), "assignments": {}}
            if path.exists():
                saved = self._read(path, evaluation_id)
            if normalized_category:
                if normalized_category not in saved["categories"]:
                    saved["categories"].append(normalized_category)
                saved["assignments"][key] = normalized_category
            else:
                saved["assignments"].pop(key, None)
            self._write(path, saved)
            return {
                "evaluation_id": evaluation_id,
                "categories": saved["categories"],
                "assignments": saved["assignments"],
            }

    @staticmethod
    def assignment_key(case_id: str, variant_name: str) -> str:
        return ErrorBucketStore._assignment_key(case_id, variant_name)

    @staticmethod
    def _assignment_key(case_id: str, variant_name: str) -> str:
        return json.dumps([case_id, variant_name], ensure_ascii=False, separators=(",", ":"))

    def _path(self, evaluation_id: str) -> Path:
        if not isinstance(evaluation_id, str) or not _EVALUATION_ID.fullmatch(evaluation_id):
            raise ValueError("评测编号无效")
        return self.storage_dir / f"{evaluation_id}.json"

    @staticmethod
    def _read(path: Path, evaluation_id: str) -> dict[str, Any]:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("问题分类无法读取，未覆盖现有数据") from error
        categories = saved.get("categories") if isinstance(saved, dict) else None
        assignments = saved.get("assignments") if isinstance(saved, dict) else None
        if (not isinstance(saved, dict) or saved.get("evaluation_id") != evaluation_id
                or not isinstance(categories, list) or not isinstance(assignments, dict)
                or any(not isinstance(name, str) or not name.strip() for name in categories)
                or any(not isinstance(key, str) or not isinstance(value, str) for key, value in assignments.items())):
            raise ValueError("问题分类数据格式无效，未覆盖现有数据")
        return saved

    @staticmethod
    def _write(path: Path, value: dict[str, Any]) -> None:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as pending_file:
            pending = Path(pending_file.name)
            json.dump(value, pending_file, ensure_ascii=False, indent=2)
            pending_file.write("\n")
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)

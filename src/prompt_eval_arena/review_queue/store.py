"""Persist items and final decisions in the local human review queue."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import threading
from typing import Any


_EVALUATION_ID = re.compile(r"[a-f0-9-]{36}\Z")


class ReviewQueueStore:
    """Save queue membership separately from immutable evaluation results."""

    def __init__(self, storage_dir: Path):
        self.path = Path(storage_dir) / ".review-queue.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def list_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.copy() for item in self._read() if item["status"] == "pending"]

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.copy() for item in self._read()]

    def list_for_evaluation(self, evaluation_id: str) -> list[dict[str, Any]]:
        self._validate_evaluation_id(evaluation_id)
        with self._lock:
            return [
                item.copy() for item in self._read()
                if item["evaluation_id"] == evaluation_id
            ]

    def get(self, evaluation_id: str, case_id: str) -> dict[str, Any] | None:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        with self._lock:
            item = self._find(self._read(), evaluation_id, case_id)
            return item.copy() if item else None

    def add(
        self, evaluation_id: str, case_id: str, variant_names: list[str], note: str = "",
    ) -> dict[str, Any]:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        if not isinstance(variant_names, list) or len(variant_names) != 2:
            raise ValueError("复核样本需要两个不同的答案版本")
        names = [name.strip() for name in variant_names if isinstance(name, str)]
        if len(names) != 2 or any(not name for name in names) or names[0] == names[1]:
            raise ValueError("复核样本需要两个不同的答案版本")
        if not isinstance(note, str):
            raise ValueError("备注必须是文本")

        with self._lock:
            items = self._read()
            existing = self._find(items, evaluation_id, case_id)
            now = datetime.now(timezone.utc).isoformat()
            item = {
                "evaluation_id": evaluation_id,
                "case_id": case_id,
                "variant_names": names,
                "note": note,
                "status": "pending",
                "winner": None,
                "created_at": existing["created_at"] if existing else now,
                "updated_at": now,
                "completed_at": None,
            }
            if existing:
                items[items.index(existing)] = item
            else:
                items.append(item)
            self._write(items)
            return item.copy()

    def complete(
        self, evaluation_id: str, case_id: str, winner: str, note: str | None = None,
    ) -> dict[str, Any]:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        if note is not None and not isinstance(note, str):
            raise ValueError("备注必须是文本")
        with self._lock:
            items = self._read()
            item = self._find(items, evaluation_id, case_id)
            if item is None:
                raise ValueError("该样本尚未加入复核队列")
            if winner != "tie" and winner not in item["variant_names"]:
                raise ValueError("最终选择必须是队列中的答案版本或平局")
            now = datetime.now(timezone.utc).isoformat()
            item.update({
                "status": "done",
                "winner": winner,
                "updated_at": now,
                "completed_at": now,
            })
            if note is not None:
                item["note"] = note
            self._write(items)
            return item.copy()

    @staticmethod
    def _find(items: list[dict[str, Any]], evaluation_id: str, case_id: str) -> dict[str, Any] | None:
        return next((item for item in items if item["evaluation_id"] == evaluation_id and item["case_id"] == case_id), None)

    @staticmethod
    def _validate_evaluation_id(evaluation_id: str) -> None:
        if not isinstance(evaluation_id, str) or not _EVALUATION_ID.fullmatch(evaluation_id):
            raise ValueError("评测编号无效")

    @staticmethod
    def _validate_case_id(case_id: str) -> None:
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("请选择要复核的样本")

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("复核队列无法读取，未覆盖现有数据") from error
        if not isinstance(saved, dict) or not isinstance(saved.get("items"), list):
            raise ValueError("复核队列格式无效，未覆盖现有数据")
        items = saved["items"]
        for item in items:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("evaluation_id"), str)
                    or not isinstance(item.get("case_id"), str)
                    or not isinstance(item.get("variant_names"), list)
                    or len(item["variant_names"]) != 2
                    or item.get("status") not in {"pending", "done"}
                    or not isinstance(item.get("note"), str)):
                raise ValueError("复核队列格式无效，未覆盖现有数据")
        return items

    def _write(self, items: list[dict[str, Any]]) -> None:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.path.parent,
            prefix=f".{self.path.name}.", suffix=".tmp", delete=False,
        ) as pending_file:
            pending = Path(pending_file.name)
            json.dump({"items": items}, pending_file, ensure_ascii=False, indent=2)
            pending_file.write("\n")
        try:
            pending.replace(self.path)
        finally:
            pending.unlink(missing_ok=True)

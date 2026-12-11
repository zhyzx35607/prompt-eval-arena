"""Persist human review notes separately from evaluation results."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import threading
from typing import Any


_EVALUATION_ID = re.compile(r"[a-f0-9-]{36}\Z")
_MAX_NOTE_LENGTH = 4000


class ReviewNotesStore:
    """Store notes keyed by an evaluation and its sample ID."""

    def __init__(self, storage_dir: Path):
        self.path = Path(storage_dir) / ".review-notes.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def get(self, evaluation_id: str, case_id: str) -> dict[str, Any] | None:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        with self._lock:
            item = self._find(self._read(), evaluation_id, case_id)
            return item.copy() if item else None

    def list_for_evaluation(self, evaluation_id: str) -> list[dict[str, Any]]:
        self._validate_evaluation_id(evaluation_id)
        with self._lock:
            return [
                item.copy() for item in self._read()
                if item["evaluation_id"] == evaluation_id
            ]

    def filter_samples(
        self,
        evaluation_id: str,
        case_ids: list[str],
        has_note: bool | None = None,
        keyword: str = "",
    ) -> list[dict[str, Any]]:
        self._validate_evaluation_id(evaluation_id)
        if not isinstance(case_ids, list) or any(not isinstance(case_id, str) for case_id in case_ids):
            raise ValueError("样本编号列表无效")
        if not isinstance(keyword, str):
            raise ValueError("备注关键词必须是文本")
        normalized_keyword = keyword.strip().casefold()
        with self._lock:
            saved = self._read()
            by_case_id = {
                item["case_id"]: item for item in saved
                if item["evaluation_id"] == evaluation_id
            }
            results = []
            seen = set()
            for case_id in case_ids:
                if not case_id or case_id in seen:
                    continue
                seen.add(case_id)
                saved_item = by_case_id.get(case_id)
                note = saved_item["note"] if saved_item else ""
                if has_note is not None and bool(note) != has_note:
                    continue
                if normalized_keyword and normalized_keyword not in note.casefold():
                    continue
                results.append(saved_item.copy() if saved_item else {
                    "evaluation_id": evaluation_id,
                    "case_id": case_id,
                    "note": "",
                    "created_at": None,
                    "updated_at": None,
                })
            return results

    def save(self, evaluation_id: str, case_id: str, note: str) -> dict[str, Any]:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        if not isinstance(note, str) or not note.strip():
            raise ValueError("审阅备注不能为空，请填写内容或删除备注")
        note = note.strip()
        if len(note) > _MAX_NOTE_LENGTH:
            raise ValueError(f"审阅备注不能超过 {_MAX_NOTE_LENGTH} 个字符")

        with self._lock:
            items = self._read()
            existing = self._find(items, evaluation_id, case_id)
            now = datetime.now(timezone.utc).isoformat()
            item = {
                "evaluation_id": evaluation_id,
                "case_id": case_id,
                "note": note,
                "created_at": existing["created_at"] if existing else now,
                "updated_at": now,
            }
            if existing:
                items[items.index(existing)] = item
            else:
                items.append(item)
            self._write(items)
            return item.copy()

    def delete(self, evaluation_id: str, case_id: str) -> bool:
        self._validate_evaluation_id(evaluation_id)
        self._validate_case_id(case_id)
        with self._lock:
            items = self._read()
            item = self._find(items, evaluation_id, case_id)
            if item is None:
                return False
            items.remove(item)
            self._write(items)
            return True

    @staticmethod
    def _find(items: list[dict[str, Any]], evaluation_id: str, case_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in items
             if item["evaluation_id"] == evaluation_id and item["case_id"] == case_id),
            None,
        )

    @staticmethod
    def _validate_evaluation_id(evaluation_id: str) -> None:
        if not isinstance(evaluation_id, str) or not _EVALUATION_ID.fullmatch(evaluation_id):
            raise ValueError("评测编号无效")

    @staticmethod
    def _validate_case_id(case_id: str) -> None:
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("样本编号无效")

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("审阅备注无法读取，未覆盖现有数据") from error
        if not isinstance(saved, dict) or not isinstance(saved.get("items"), list):
            raise ValueError("审阅备注数据格式无效，未覆盖现有数据")
        for item in saved["items"]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("evaluation_id"), str)
                or not _EVALUATION_ID.fullmatch(item["evaluation_id"])
                or not isinstance(item.get("case_id"), str)
                or not item["case_id"].strip()
                or not isinstance(item.get("note"), str)
                or not item["note"].strip()
                or not isinstance(item.get("created_at"), str)
                or not isinstance(item.get("updated_at"), str)
            ):
                raise ValueError("审阅备注数据格式无效，未覆盖现有数据")
        return saved["items"]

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


__all__ = ["ReviewNotesStore"]

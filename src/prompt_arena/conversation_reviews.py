"""Persist manual per-turn review notes for saved conversation runs."""

import json
import re
import threading
from pathlib import Path
from typing import Any


class ConversationReviewStore:
    def __init__(self, storage_dir: Path):
        self.directory = Path(storage_dir) / "conversation-reviews"
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def get(self, run_id: str) -> dict[str, dict[str, Any]]:
        if not re.fullmatch(r"[a-f0-9-]{36}", run_id):
            return {}
        path = self.directory / f"{run_id}.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        reviews = data.get("reviews", {}) if isinstance(data, dict) else {}
        return reviews if isinstance(reviews, dict) else {}

    def save(
        self,
        run_id: str,
        candidate_index: int,
        turn_number: int,
        status: str,
        note: str,
        candidate_count: int,
        turn_count: int,
    ) -> dict[str, dict[str, Any]]:
        if not re.fullmatch(r"[a-f0-9-]{36}", run_id):
            raise ValueError("找不到这份多轮评测")
        if type(candidate_index) is not int or not 0 <= candidate_index < candidate_count:
            raise ValueError("找不到对应的模型回答")
        if type(turn_number) is not int or not 1 <= turn_number <= turn_count:
            raise ValueError("找不到对应的对话轮次")
        if status not in {"", "pass", "fail"}:
            raise ValueError("人工标记只能是通过、未通过或待标记")
        if not isinstance(note, str) or len(note) > 4000:
            raise ValueError("备注不能超过 4000 个字符")

        with self._lock:
            reviews = self.get(run_id)
            reviews.setdefault(str(candidate_index), {})[str(turn_number)] = {
                "status": status,
                "note": note,
            }
            path = self.directory / f"{run_id}.json"
            pending = path.with_suffix(".tmp")
            pending.write_text(json.dumps({"reviews": reviews}, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(path)
        return reviews

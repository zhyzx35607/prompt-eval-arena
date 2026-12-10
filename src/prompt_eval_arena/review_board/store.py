"""Persist human notes and review status for saved prompt evaluations."""

import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import tempfile
import threading
from typing import Any


REVIEW_STATUSES = {"pending", "review", "done"}
PREFERENCE_CHOICES = {"a", "b", "tie"}
_EVALUATION_ID = re.compile(r"[a-f0-9-]{36}\Z")
_SPREADSHEET_FORMULA = re.compile(r"^[\s\ufeff]*[=+\-@]")


class ReviewBoardStore:
    """Save review decisions separately from immutable evaluation results."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".review-board"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def list_reviews(self, evaluation_id: str) -> list[dict[str, Any]]:
        """Return saved reviews for one evaluation, ordered by case id."""
        path = self._path(evaluation_id)
        with self._lock:
            if not path.is_file():
                return []
            saved = self._read(path, evaluation_id)
            reviews = saved["reviews"]
            return [{"case_id": case_id, **review} for case_id, review in sorted(reviews.items())]

    def save_review(self, evaluation_id: str, case_id: str, status: str, notes: str) -> dict[str, Any]:
        """Create or update a case review and persist it atomically."""
        path = self._path(evaluation_id)
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("请选择要复核的样本")
        if not isinstance(status, str) or status not in REVIEW_STATUSES:
            raise ValueError("复核状态无效")
        if not isinstance(notes, str):
            raise ValueError("备注必须是文本")

        with self._lock:
            saved = {"evaluation_id": evaluation_id, "reviews": {}, "preferences": {}}
            if path.exists():
                saved = self._read(path, evaluation_id)
            review = {
                "status": status,
                "notes": notes,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            saved["reviews"][case_id] = review
            self._write(path, saved)
            return {"case_id": case_id, **review}

    def list_preferences(self, evaluation_id: str) -> list[dict[str, Any]]:
        """Return saved A/B/tie choices, ordered by case id."""
        path = self._path(evaluation_id)
        with self._lock:
            if not path.is_file():
                return []
            saved = self._read(path, evaluation_id)
            return [
                {"case_id": case_id, **preference}
                for case_id, preference in sorted(saved["preferences"].items())
            ]

    def preference_summary(self, evaluation_id: str) -> dict[str, int]:
        counts = {"a": 0, "b": 0, "tie": 0}
        for preference in self.list_preferences(evaluation_id):
            counts[preference["choice"]] += 1
        return {**counts, "total": sum(counts.values())}

    def save_preference(self, evaluation_id: str, case_id: str, choice: str) -> dict[str, Any]:
        """Create or update a case preference without changing the evaluation."""
        path = self._path(evaluation_id)
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("请选择要审阅的样本")
        if not isinstance(choice, str) or choice not in PREFERENCE_CHOICES:
            raise ValueError("人工偏好必须选择 A 更好、B 更好或持平")

        with self._lock:
            saved = {"evaluation_id": evaluation_id, "reviews": {}, "preferences": {}}
            if path.exists():
                saved = self._read(path, evaluation_id)
            preference = {
                "choice": choice,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            saved["preferences"][case_id] = preference
            self._write(path, saved)
            return {"case_id": case_id, **preference}

    @staticmethod
    def _read(path: Path, evaluation_id: str) -> dict[str, Any]:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("复核记录无法读取，未覆盖现有数据；请先恢复文件后重试") from error
        reviews = saved.get("reviews") if isinstance(saved, dict) else None
        if (not isinstance(saved, dict) or saved.get("evaluation_id") != evaluation_id
                or not isinstance(reviews, dict)):
            raise ValueError("复核记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        for case_id, review in reviews.items():
            if (not isinstance(case_id, str) or not case_id.strip() or not isinstance(review, dict)
                    or not isinstance(review.get("status"), str)
                    or review.get("status") not in REVIEW_STATUSES
                    or not isinstance(review.get("notes"), str)):
                raise ValueError("复核记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        preferences = saved.setdefault("preferences", {})
        if not isinstance(preferences, dict):
            raise ValueError("人工偏好记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        for case_id, preference in preferences.items():
            if (not isinstance(case_id, str) or not case_id.strip() or not isinstance(preference, dict)
                    or not isinstance(preference.get("choice"), str)
                    or preference.get("choice") not in PREFERENCE_CHOICES):
                raise ValueError("人工偏好记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        return saved

    def _path(self, evaluation_id: str) -> Path:
        if not isinstance(evaluation_id, str) or not _EVALUATION_ID.fullmatch(evaluation_id):
            raise ValueError("评测编号无效")
        return self.storage_dir / f"{evaluation_id}.json"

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


def export_csv(evaluation: dict[str, Any], reviews: list[dict[str, Any]]) -> str:
    """Export sample answers, per-answer scores, score deltas and review notes."""
    if not isinstance(evaluation, dict) or not isinstance(evaluation.get("id"), str):
        raise ValueError("找不到有效的评测结果")
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("评测结果没有可导出的提示词版本")

    reviews_by_case = {
        review["case_id"]: review
        for review in reviews
        if isinstance(review, dict) and isinstance(review.get("case_id"), str)
    }
    variants_with_rows = []
    case_ids = []
    seen = set()
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        rows = {}
        for row in variant.get("rows", []):
            if isinstance(row, dict) and isinstance(row.get("case_id"), str):
                rows[row["case_id"]] = row
                if row["case_id"] not in seen:
                    seen.add(row["case_id"])
                    case_ids.append(row["case_id"])
        variants_with_rows.append((variant, rows))
    if not variants_with_rows:
        raise ValueError("评测结果没有可导出的样本")

    header = ["样本编号", "样本输入", "参考答案"]
    for index, (variant, _) in enumerate(variants_with_rows, 1):
        label = f"版本{index}（{variant.get('name') or '未命名'} / {variant.get('model') or '未标注模型'}）"
        header.extend([f"{label}回答", f"{label}得分", f"{label}与首版分差"])
    header.extend(["复核状态", "人工备注", "复核更新时间"])

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([_safe_csv_value(value) for value in header])
    labels = {"pending": "待复核", "review": "复核中", "done": "已复核"}
    for case_id in case_ids:
        sample_row = next((rows[case_id] for _, rows in variants_with_rows if case_id in rows), {})
        values: list[Any] = [case_id, _cell(sample_row.get("input")), _cell(sample_row.get("expected"))]
        baseline_score = None
        for index, (_, rows) in enumerate(variants_with_rows):
            row = rows.get(case_id, {})
            score = _row_score(row)
            if index == 0:
                baseline_score = score
            delta = round(score - baseline_score, 4) if score is not None and baseline_score is not None else ""
            values.extend([row.get("response", ""), score if score is not None else "", delta])
        review = reviews_by_case.get(case_id, {})
        status = review.get("status", "pending")
        values.extend([labels.get(status, "待复核"), review.get("notes", ""), review.get("updated_at", "")])
        writer.writerow([_safe_csv_value(value) for value in values])
    return output.getvalue()


def _row_score(row: dict[str, Any]) -> float | None:
    checks = row.get("checks")
    if not isinstance(checks, list) or not checks:
        return None
    scored_checks = [check for check in checks if isinstance(check, dict) and isinstance(check.get("passed"), bool)]
    if not scored_checks:
        return None
    return round(sum(check["passed"] for check in scored_checks) / len(scored_checks), 4)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _safe_csv_value(value: Any) -> Any:
    if isinstance(value, str) and _SPREADSHEET_FORMULA.match(value):
        return "'" + value
    return value


__all__ = ["PREFERENCE_CHOICES", "REVIEW_STATUSES", "ReviewBoardStore", "export_csv"]

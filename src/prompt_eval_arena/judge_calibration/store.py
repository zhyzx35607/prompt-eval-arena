"""Persist human judgments alongside automatic per-check evaluation scores."""

import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import threading
from typing import Any


_EVALUATION_ID = re.compile(r"[a-f0-9-]{36}\Z")
_FORMULA = re.compile(r"^[\s\ufeff]*[=+\-@]")


class JudgeCalibrationStore:
    """Store manual pass/fail judgments separately from immutable evaluation files."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".judge-calibration"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def list_ratings(self, evaluation_id: str) -> list[dict[str, Any]]:
        """Return judgments for one evaluation in stable sample order."""
        path = self._path(evaluation_id)
        with self._lock:
            if not path.is_file():
                return []
            data = self._read(path, evaluation_id)
            return sorted(data["ratings"].values(), key=lambda row: (
                row["variant_name"], row["case_id"], row["check_index"]
            ))

    def save_rating(
        self,
        evaluation_id: str,
        variant_name: str,
        case_id: str,
        check_index: int,
        human_passed: bool,
        notes: str = "",
    ) -> dict[str, Any]:
        """Create or replace a human judgment for a variant/case/check."""
        path = self._path(evaluation_id)
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("请选择提示词版本")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("请选择评测样本")
        if isinstance(check_index, bool) or not isinstance(check_index, int) or check_index < 0:
            raise ValueError("评分标准编号无效")
        if not isinstance(human_passed, bool):
            raise ValueError("人工判断必须为通过或未通过")
        if not isinstance(notes, str):
            raise ValueError("备注必须是文本")

        key = self._rating_key(variant_name, case_id, check_index)
        with self._lock:
            saved = {"evaluation_id": evaluation_id, "ratings": {}}
            if path.exists():
                saved = self._read(path, evaluation_id)
            rating = {
                "variant_name": variant_name.strip(),
                "case_id": case_id.strip(),
                "check_index": check_index,
                "human_passed": human_passed,
                "notes": notes.strip(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            saved["ratings"][key] = rating
            pending = path.with_suffix(".tmp")
            pending.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(path)
            return rating

    def _path(self, evaluation_id: str) -> Path:
        if not isinstance(evaluation_id, str) or not _EVALUATION_ID.fullmatch(evaluation_id):
            raise ValueError("评测编号无效")
        return self.storage_dir / f"{evaluation_id}.json"

    @staticmethod
    def _rating_key(variant_name: str, case_id: str, check_index: int) -> str:
        return json.dumps([variant_name.strip(), case_id.strip(), check_index], ensure_ascii=False)

    @staticmethod
    def _read(path: Path, evaluation_id: str) -> dict[str, Any]:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("校准记录无法读取，未覆盖现有数据；请先恢复文件后重试") from error
        ratings = saved.get("ratings") if isinstance(saved, dict) else None
        if (not isinstance(saved, dict) or saved.get("evaluation_id") != evaluation_id
                or not isinstance(ratings, dict)):
            raise ValueError("校准记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        for rating in ratings.values():
            if (not isinstance(rating, dict)
                    or not isinstance(rating.get("variant_name"), str)
                    or not isinstance(rating.get("case_id"), str)
                    or isinstance(rating.get("check_index"), bool)
                    or not isinstance(rating.get("check_index"), int)
                    or not isinstance(rating.get("human_passed"), bool)):
                raise ValueError("校准记录格式无效，未覆盖现有数据；请先恢复文件后重试")
        return saved


def build_calibration(
    evaluation: dict[str, Any],
    ratings: list[dict[str, Any]],
    *,
    variant_name: str | None = None,
    filter_by: str = "all",
) -> dict[str, Any]:
    """Join manual judgments to evaluation checks and summarize agreement.

    ``filter_by`` accepts ``all``, ``disagreements``, ``agreements`` or
    ``unreviewed``. Rows are criterion-level so teams can find a particular
    scoring rule that repeatedly disagrees with human review.
    """
    if not isinstance(evaluation, dict) or not isinstance(evaluation.get("id"), str):
        raise ValueError("找不到有效的评测结果")
    if filter_by not in {"all", "disagreements", "agreements", "unreviewed"}:
        raise ValueError("校准筛选条件无效")

    rating_map = {
        (item.get("variant_name"), item.get("case_id"), item.get("check_index")): item
        for item in ratings if isinstance(item, dict)
    }
    rows: list[dict[str, Any]] = []
    for variant in evaluation.get("variants", []):
        if not isinstance(variant, dict):
            continue
        name = variant.get("name") or "未命名版本"
        if variant_name and name != variant_name:
            continue
        for result in variant.get("rows", []):
            if not isinstance(result, dict) or not isinstance(result.get("case_id"), str):
                continue
            case_id = result["case_id"]
            case = result.get("case") if isinstance(result.get("case"), dict) else {}
            definitions = case.get("checks", [])
            scores = result.get("checks", [])
            if not isinstance(definitions, list) or not isinstance(scores, list):
                continue
            for index, score in enumerate(scores):
                if not isinstance(score, dict) or not isinstance(score.get("passed"), bool):
                    continue
                definition = definitions[index] if index < len(definitions) and isinstance(definitions[index], dict) else {}
                rating = rating_map.get((name, case_id, index))
                human_passed = rating.get("human_passed") if rating else None
                agreed = score["passed"] == human_passed if isinstance(human_passed, bool) else None
                row = {
                    "variant_name": name,
                    "case_id": case_id,
                    "check_index": index,
                    "criterion": definition,
                    "auto_passed": score["passed"],
                    "auto_detail": score.get("detail", ""),
                    "human_passed": human_passed,
                    "agreed": agreed,
                    "notes": rating.get("notes", "") if rating else "",
                    "updated_at": rating.get("updated_at", "") if rating else "",
                    "input": result.get("input"),
                    "expected": result.get("expected"),
                    "response": result.get("response", ""),
                    "tags": result.get("tags", []),
                }
                rows.append(row)

    reviewed = [row for row in rows if isinstance(row["human_passed"], bool)]
    agreements = sum(row["agreed"] is True for row in reviewed)
    criterion_groups: dict[str, dict[str, Any]] = {}
    for row in reviewed:
        criterion_key = json.dumps(row["criterion"], sort_keys=True, ensure_ascii=False)
        summary = criterion_groups.setdefault(criterion_key, {
            "criterion": row["criterion"], "reviewed_count": 0, "agreement_count": 0,
            "disagreement_count": 0,
        })
        summary["reviewed_count"] += 1
        if row["agreed"]:
            summary["agreement_count"] += 1
        else:
            summary["disagreement_count"] += 1
    criteria = []
    for summary in criterion_groups.values():
        summary["agreement_rate"] = round(summary["agreement_count"] / summary["reviewed_count"], 4)
        criteria.append(summary)
    criteria.sort(key=lambda item: (item["agreement_rate"], json.dumps(item["criterion"], ensure_ascii=False)))
    visible_rows = [row for row in rows if (
        filter_by == "all"
        or filter_by == "disagreements" and row["agreed"] is False
        or filter_by == "agreements" and row["agreed"] is True
        or filter_by == "unreviewed" and row["human_passed"] is None
    )]
    return {
        "evaluation_id": evaluation["id"],
        "variant_name": variant_name,
        "reviewed_count": len(reviewed),
        "agreement_count": agreements,
        "disagreement_count": len(reviewed) - agreements,
        "agreement_rate": round(agreements / len(reviewed), 4) if reviewed else None,
        "criteria": criteria,
        "rows": visible_rows,
    }


def export_csv(calibration: dict[str, Any]) -> str:
    """Export the currently selected calibration rows as spreadsheet-safe CSV."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["提示词版本", "样本编号", "评分标准", "输入", "参考答案", "模型回答",
                     "自动判断", "人工判断", "是否一致", "人工备注", "更新时间"])
    for row in calibration.get("rows", []):
        criterion = row.get("criterion") or {}
        values = [
            row.get("variant_name", ""), row.get("case_id", ""), _criterion_label(criterion),
            _cell(row.get("input")), _cell(row.get("expected")), row.get("response", ""),
            _bool_label(row.get("auto_passed")), _bool_label(row.get("human_passed")),
            "一致" if row.get("agreed") is True else "分歧" if row.get("agreed") is False else "待评分",
            row.get("notes", ""), row.get("updated_at", ""),
        ]
        writer.writerow([_safe_csv_value(value) for value in values])
    return output.getvalue()


def _criterion_label(criterion: dict[str, Any]) -> str:
    return json.dumps(criterion, ensure_ascii=False, sort_keys=True) if criterion else ""


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _bool_label(value: Any) -> str:
    return "通过" if value is True else "未通过" if value is False else "未评分"


def _safe_csv_value(value: Any) -> Any:
    return "'" + value if isinstance(value, str) and _FORMULA.match(value) else value


__all__ = ["JudgeCalibrationStore", "build_calibration", "export_csv"]

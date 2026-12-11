"""按真实实验样本对齐回答，独立保存人工偏好。"""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import threading
from typing import Any


class SideBySideReviewStore:
    """Align saved answers by case id and persist one choice per sample and pair."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".side-by-side-review"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def get_review(
        self, evaluation: dict[str, Any],
        variant_a: str | None = None, variant_b: str | None = None,
    ) -> dict[str, Any]:
        evaluation_id = evaluation.get("id")
        path = self._path(evaluation_id)
        variants = [item for item in evaluation.get("variants", [])
                    if isinstance(item, dict) and isinstance(item.get("name"), str)
                    and isinstance(item.get("rows"), list)]
        if len(variants) < 2:
            raise ValueError("该实验至少需要两个提示词版本才能并排审阅")
        names = [item["name"] for item in variants]
        if len(set(names)) != len(names):
            raise ValueError("提示词版本名称重复，无法确定审阅对象")
        a_name = names[0] if variant_a is None else variant_a
        b_name = next((name for name in names if name != a_name), None) if variant_b is None else variant_b
        if a_name not in names or b_name not in names:
            raise ValueError("找不到指定的提示词版本")
        if a_name == b_name:
            raise ValueError("请选择两个不同的提示词版本")
        a, b = variants[names.index(a_name)], variants[names.index(b_name)]
        a_rows = {row["case_id"]: row for row in a["rows"] if isinstance(row, dict) and isinstance(row.get("case_id"), str)}
        b_rows = {row["case_id"]: row for row in b["rows"] if isinstance(row, dict) and isinstance(row.get("case_id"), str)}
        # 优先沿用数据集顺序；旧结果从各版本补全，切换 A/B 也不改变样本位置。
        sample_order = list(evaluation.get("selected_case_ids") or [])
        sample_order.extend(
            row["case_id"] for variant in variants for row in variant["rows"]
            if isinstance(row, dict) and isinstance(row.get("case_id"), str)
        )
        case_ids = list(dict.fromkeys(
            case_id for case_id in sample_order
            if isinstance(case_id, str) and case_id in a_rows and case_id in b_rows
            and a_rows[case_id].get("input") == b_rows[case_id].get("input")
        ))
        if not case_ids:
            raise ValueError("这两个版本没有可并排审阅的共同样本")
        with self._lock:
            saved = self._read(path, evaluation_id)
        pair = self._find_pair(saved, a_name, b_name)
        choices = pair["preferences"] if pair else {}
        preferences = []
        rows = []
        for case_id in case_ids:
            choice = choices.get(case_id)
            preference = None
            if choice:
                winner = choice["winner"]
                preference = {
                    "case_id": case_id,
                    "choice": "tie" if winner is None else ("a" if winner == a_name else "b"),
                    "updated_at": choice["updated_at"],
                }
                preferences.append(preference)
            row_a, row_b = a_rows[case_id], b_rows[case_id]
            rows.append({
                "case_id": case_id,
                "input": row_a.get("input"),
                "expected": row_a.get("expected"),
                "tags": row_a.get("tags", []),
                "a": row_a,
                "b": row_b,
                "preference": preference,
            })
        counts = {choice: sum(item["choice"] == choice for item in preferences) for choice in ("a", "b", "tie")}
        return {
            "evaluation_id": evaluation_id,
            "variant_a": self._metadata(a),
            "variant_b": self._metadata(b),
            "variants": [self._metadata(item) for item in variants],
            "rows": rows,
            "preferences": preferences,
            "summary": {
                **counts, "reviewed": len(preferences), "total": len(rows),
                "remaining": len(rows) - len(preferences), "a_name": a_name, "b_name": b_name,
            },
        }

    def save_preference(
        self, evaluation: dict[str, Any], variant_a: str | None, variant_b: str | None,
        case_id: str, choice: str,
    ) -> dict[str, Any]:
        if not isinstance(choice, str) or choice not in {"a", "b", "tie"}:
            raise ValueError("人工偏好必须选择 A 更好、B 更好或持平")
        with self._lock:
            review = self.get_review(evaluation, variant_a, variant_b)
            if not isinstance(case_id, str) or not any(row["case_id"] == case_id for row in review["rows"]):
                raise ValueError("找不到两个版本共有的指定样本")
            a_name, b_name = review["variant_a"]["name"], review["variant_b"]["name"]
            path = self._path(review["evaluation_id"])
            saved = self._read(path, review["evaluation_id"])
            pair = self._find_pair(saved, a_name, b_name)
            if pair is None:
                pair = {"variants": sorted([a_name, b_name]), "preferences": {}}
                saved["pairs"].append(pair)
            pair["preferences"][case_id] = {
                "winner": None if choice == "tie" else (a_name if choice == "a" else b_name),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            self._write(path, saved)
            return self.get_review(evaluation, a_name, b_name)

    def _path(self, evaluation_id: str) -> Path:
        if not isinstance(evaluation_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", evaluation_id):
            raise ValueError("评测编号无效")
        return self.storage_dir / f"{evaluation_id}.json"

    @staticmethod
    def _metadata(variant: dict[str, Any]) -> dict[str, Any]:
        return {key: variant.get(key) for key in ("name", "model", "template")}

    @staticmethod
    def _find_pair(saved: dict[str, Any], a_name: str, b_name: str) -> dict[str, Any] | None:
        names = sorted([a_name, b_name])
        return next((pair for pair in saved["pairs"] if pair["variants"] == names), None)

    @staticmethod
    def _read(path: Path, evaluation_id: str) -> dict[str, Any]:
        if not path.is_file():
            return {"evaluation_id": evaluation_id, "pairs": []}
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("人工偏好记录无法读取，未覆盖现有数据") from error
        if not isinstance(saved, dict) or saved.get("evaluation_id") != evaluation_id or not isinstance(saved.get("pairs"), list):
            raise ValueError("人工偏好记录格式无效，未覆盖现有数据")
        for pair in saved["pairs"]:
            if (not isinstance(pair, dict) or not isinstance(pair.get("variants"), list)
                    or len(pair["variants"]) != 2 or not isinstance(pair.get("preferences"), dict)):
                raise ValueError("人工偏好记录格式无效，未覆盖现有数据")
            for preference in pair["preferences"].values():
                if (not isinstance(preference, dict) or preference.get("winner") not in [None, *pair["variants"]]
                        or not isinstance(preference.get("updated_at"), str)):
                    raise ValueError("人工偏好记录格式无效，未覆盖现有数据")
        return saved

    @staticmethod
    def _write(path: Path, value: dict[str, Any]) -> None:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as pending_file:
            pending = Path(pending_file.name)
            json.dump(value, pending_file, ensure_ascii=False, indent=2)
            pending_file.write("\n")
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)

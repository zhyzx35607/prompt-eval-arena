"""Create persistent, randomized blind-preference sessions from saved evaluations."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import random
import threading
import uuid
from typing import Any

from prompt_eval_arena.experiment_compare import _rows_by_id_with_unmatched, _select_variant


CHOICES = {"left", "right", "tie", "neither", "skip"}


def list_evaluation_sources(evaluations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return selectable saved evaluation and variant metadata for session creation."""
    sources = []
    for evaluation in evaluations:
        if not isinstance(evaluation, dict) or not isinstance(evaluation.get("variants"), list):
            continue
        variants = [
            {"name": variant.get("name", ""), "model": variant.get("model") or evaluation.get("model", "")}
            for variant in evaluation["variants"]
            if isinstance(variant, dict) and isinstance(variant.get("name"), str)
        ]
        if not variants or not isinstance(evaluation.get("id"), str):
            continue
        sources.append({
            "id": evaluation["id"],
            "created_at": evaluation.get("created_at", ""),
            "dataset_id": evaluation.get("dataset_id", ""),
            "case_count": evaluation.get("case_count", 0),
            "variants": variants,
        })
    return sources


class BlindPreferenceStore:
    """Persist blind comparisons while withholding source identities until reveal."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".blind-preference"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._random = random.SystemRandom()

    def create_from_evaluations(
        self,
        evaluation_a: dict[str, Any],
        evaluation_b: dict[str, Any],
        variant_a: str | None = None,
        variant_b: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Align two saved experiment variants by sample ID and start a blind session."""
        source_a = self._source(evaluation_a, variant_a, "第一组")
        source_b = self._source(evaluation_b, variant_b, "第二组")
        pairs, _ = self._paired_rows(source_a["variant"], source_b["variant"])

        questions = []
        for case_id, row_a, row_b in pairs:
            question = self._question_text(row_a)
            answer_a, answer_b = row_a["response"], row_b["response"]
            if self._random.randrange(2):
                left_answer, right_answer = answer_b, answer_a
                left_source, right_source = "B", "A"
            else:
                left_answer, right_answer = answer_a, answer_b
                left_source, right_source = "A", "B"
            questions.append({
                "id": str(uuid.uuid4()),
                "number": len(questions) + 1,
                "case_id": case_id,
                "question": question,
                "left_answer": answer_a if left_source == "A" else answer_b,
                "right_answer": answer_b if right_source == "B" else answer_a,
                "left_source": left_source,
                "right_source": right_source,
                "vote": None,
            })
        if not questions:
            raise ValueError("两组实验结果没有答案完整的共同样本")

        now = datetime.now(timezone.utc).isoformat()
        session = {
            "id": str(uuid.uuid4()),
            "title": title.strip() if isinstance(title, str) and title.strip() else "盲评会话",
            "created_at": now,
            "revealed_at": None,
            "revealed": False,
            "sources": {
                "A": self._source_details(source_a),
                "B": self._source_details(source_b),
            },
            "questions": questions,
        }
        with self._lock:
            self._save(session)
        return self._public(session)

    def preview_from_evaluations(
        self,
        evaluation_a: dict[str, Any],
        evaluation_b: dict[str, Any],
        variant_a: str | None = None,
        variant_b: str | None = None,
    ) -> dict[str, int]:
        """Count blind-ready pairs and rows excluded by safe case-ID alignment."""
        source_a = self._source(evaluation_a, variant_a, "第一组")
        source_b = self._source(evaluation_b, variant_b, "第二组")
        pairs, unmatched_count = self._paired_rows(source_a["variant"], source_b["variant"])
        return {"paired_count": len(pairs), "unmatched_count": unmatched_count}

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            session = self._read(session_id)
            return self._public(session) if session else None

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            summaries = []
            for path in sorted(self.storage_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
                try:
                    session = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(session, dict):
                    summaries.append(self._summary(session))
            return summaries

    def vote(self, session_id: str, question_id: str, choice: str) -> dict[str, Any]:
        if not isinstance(choice, str) or choice not in CHOICES:
            raise ValueError("请选择左侧更好、右侧更好、平局、都不满意或跳过")
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if session["revealed"]:
                raise ValueError("会话已经揭晓，无法修改选择")
            question = next((item for item in session["questions"] if item["id"] == question_id), None)
            if question is None:
                raise ValueError("找不到这道盲评题目")
            question["vote"] = choice
            self._save(session)
            return self._public(session)

    def reveal(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if not session["revealed"]:
                if any(question.get("vote") not in CHOICES for question in session["questions"]):
                    raise ValueError("请完成所有题目或将暂不选择的题目标记为跳过")
                session["revealed"] = True
                session["revealed_at"] = datetime.now(timezone.utc).isoformat()
                self._save(session)
            return self._public(session)

    def _source(
        self, evaluation: dict[str, Any], variant_name: str | None, side: str
    ) -> dict[str, Any]:
        if not isinstance(evaluation, dict):
            raise ValueError("请选择有效的两组实验结果")
        variant = _select_variant(evaluation, variant_name, side)
        evaluation_id = evaluation.get("id")
        if not isinstance(evaluation_id, str) or not evaluation_id:
            raise ValueError(f"{side}实验结果缺少编号")
        return {"evaluation": evaluation, "variant": variant}

    @classmethod
    def _paired_rows(
        cls, variant_a: dict[str, Any], variant_b: dict[str, Any]
    ) -> tuple[list[tuple[str, dict[str, Any], dict[str, Any]]], int]:
        rows_a, _, _, duplicates_a = _rows_by_id_with_unmatched(variant_a, "baseline")
        rows_b, _, _, duplicates_b = _rows_by_id_with_unmatched(variant_b, "candidate")
        for case_id in duplicates_a | duplicates_b:
            rows_a.pop(case_id, None)
            rows_b.pop(case_id, None)

        pairs = [
            (case_id, row_a, row_b)
            for case_id, row_a in rows_a.items()
            if (row_b := rows_b.get(case_id)) is not None
            and cls._has_answer(row_a)
            and cls._has_answer(row_b)
        ]
        row_count = len(variant_a["rows"]) + len(variant_b["rows"])
        return pairs, row_count - 2 * len(pairs)

    @staticmethod
    def _source_details(source: dict[str, Any]) -> dict[str, Any]:
        evaluation = source["evaluation"]
        variant = source["variant"]
        return {
            "evaluation_id": evaluation.get("id"),
            "created_at": evaluation.get("created_at", ""),
            "dataset_id": evaluation.get("dataset_id", ""),
            "model": variant.get("model") or evaluation.get("model", ""),
            "variant": variant.get("name", ""),
        }

    @staticmethod
    def _has_answer(row: dict[str, Any]) -> bool:
        return isinstance(row.get("response"), str) and bool(row["response"].strip()) and not row.get("error")

    @staticmethod
    def _question_text(row: dict[str, Any]) -> str:
        question = row.get("input")
        if question is None:
            case = row.get("case")
            question = case.get("input") if isinstance(case, dict) else None
        if isinstance(question, str):
            return question
        if question is None:
            return ""
        return json.dumps(question, ensure_ascii=False, indent=2)

    def _public(self, session: dict[str, Any]) -> dict[str, Any]:
        questions = []
        for question in session["questions"]:
            item = {
                "id": question["id"],
                "number": question["number"],
                "case_id": question["case_id"],
                "question": question["question"],
                "left_answer": question["left_answer"],
                "right_answer": question["right_answer"],
                "vote": question.get("vote"),
            }
            if session["revealed"]:
                item.update(self._revealed_question(question))
            questions.append(item)

        completed = sum(question.get("vote") in CHOICES for question in session["questions"])
        result = {
            "id": session["id"],
            "created_at": session["created_at"],
            "revealed": session["revealed"],
            "progress": {
                "total": len(questions),
                "completed": completed,
                "remaining": len(questions) - completed,
            },
            "questions": questions,
            "current_question": next((question for question in questions if question["vote"] is None), None),
        }
        if session["revealed"]:
            result["sources"] = session["sources"]
            result["summary"] = self._summary(session)["summary"]
        return result

    @staticmethod
    def _revealed_question(question: dict[str, Any]) -> dict[str, Any]:
        vote = question.get("vote")
        selected_source = (
            question["left_source"] if vote == "left" else
            question["right_source"] if vote == "right" else
            "平局" if vote == "tie" else
            "都不满意" if vote == "neither" else "已跳过"
        )
        return {
            "left_source": question["left_source"],
            "right_source": question["right_source"],
            "selected_source": selected_source,
        }

    @classmethod
    def _summary(cls, session: dict[str, Any]) -> dict[str, Any]:
        questions = session.get("questions", [])
        counts = {"A": 0, "B": 0}
        ties = 0
        neither = 0
        skipped = 0
        for question in questions:
            vote = question.get("vote")
            if vote == "left":
                counts[question["left_source"]] += 1
            elif vote == "right":
                counts[question["right_source"]] += 1
            elif vote == "tie":
                ties += 1
            elif vote == "neither":
                neither += 1
            elif vote == "skip":
                skipped += 1
        decisive_votes = sum(counts.values())
        summary = {
            "source_a_wins": counts["A"],
            "source_b_wins": counts["B"],
            "source_a_win_rate": round(counts["A"] / decisive_votes, 4) if decisive_votes else 0.0,
            "source_b_win_rate": round(counts["B"] / decisive_votes, 4) if decisive_votes else 0.0,
            "decisive_votes": decisive_votes,
            "ties": ties,
            "neither": neither,
            "skipped": skipped,
            "total": len(questions),
            "completed": sum(question.get("vote") in CHOICES for question in questions),
            "remaining": sum(question.get("vote") not in CHOICES for question in questions),
        }
        result = {
            "id": session.get("id"),
            "created_at": session.get("created_at", ""),
            "revealed": session.get("revealed", False),
            "progress": {key: summary[key] for key in ("total", "completed", "remaining")},
        }
        if session.get("revealed"):
            result["summary"] = summary
        return result

    def _read(self, session_id: str) -> dict[str, Any] | None:
        try:
            uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            return None
        path = self.storage_dir / f"{session_id}.json"
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _save(self, session: dict[str, Any]) -> None:
        path = self.storage_dir / f"{session['id']}.json"
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)


__all__ = ["BlindPreferenceStore", "CHOICES", "list_evaluation_sources"]

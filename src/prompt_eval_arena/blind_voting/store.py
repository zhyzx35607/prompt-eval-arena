"""保存匿名答案投票，并在完成后揭晓模型身份。"""

import csv
from datetime import datetime, timezone
from html import escape
import io
import json
from pathlib import Path
import random
import threading
import uuid
from typing import Any


class BlindVotingStore:
    """创建、恢复、揭晓和导出本地盲评会话。"""

    def __init__(self, storage_dir: Path):
        # Reuse the existing session directory so saved blind-review votes remain resumable.
        self.storage_dir = Path(storage_dir) / ".blind-review"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._random = random.SystemRandom()

    def create(self, title: str, pairs: list[dict[str, Any]], source: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("请填写盲评会话名称")
        if not isinstance(pairs, list) or not pairs:
            raise ValueError("请至少提供一组问题与答案")

        questions = []
        for number, pair in enumerate(pairs, 1):
            if not isinstance(pair, dict):
                raise ValueError(f"第 {number} 组答案格式无效")
            question = pair.get("question")
            answer_a, answer_b = pair.get("answer_a"), pair.get("answer_b")
            model_a, model_b = pair.get("model_a"), pair.get("model_b")
            if question is None or not isinstance(answer_a, str) or not answer_a.strip() or not isinstance(answer_b, str) or not answer_b.strip():
                raise ValueError(f"第 {number} 组需要问题和两份非空答案")
            if not isinstance(model_a, str) or not model_a.strip() or not isinstance(model_b, str) or not model_b.strip():
                raise ValueError(f"第 {number} 组需要填写两个模型名称")

            if self._random.randrange(2):
                left_answer, right_answer = answer_b, answer_a
                left_model, right_model = model_b.strip(), model_a.strip()
            else:
                left_answer, right_answer = answer_a, answer_b
                left_model, right_model = model_a.strip(), model_b.strip()
            questions.append({
                "id": str(uuid.uuid4()),
                "number": number,
                "case_id": pair.get("case_id", ""),
                "question": question,
                "question_types": self._question_types(pair),
                "left_answer": left_answer,
                "right_answer": right_answer,
                "left_model": left_model,
                "right_model": right_model,
                "vote": None,
                "comment": "",
            })

        now = datetime.now(timezone.utc).isoformat()
        session = {
            "id": str(uuid.uuid4()),
            "title": title.strip(),
            "source": source or {"type": "import"},
            "created_at": now,
            "revealed_at": None,
            "revealed": False,
            "questions": questions,
        }
        with self._lock:
            self._save(session)
        return self._public(session)

    def create_from_evaluation(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        evaluation_id = evaluation.get("id")
        variants = evaluation.get("variants")
        if not isinstance(evaluation_id, str) or not evaluation_id or not isinstance(variants, list) or len(variants) < 2:
            raise ValueError("评测结果至少需要两个答案版本")

        by_case: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for variant in variants:
            if not isinstance(variant, dict) or not isinstance(variant.get("name"), str):
                continue
            rows = variant.get("rows", [])
            if not isinstance(rows, list):
                continue
            for row in rows:
                if (isinstance(row, dict) and isinstance(row.get("case_id"), str)
                        and isinstance(row.get("response"), str) and row["response"].strip()
                        and not row.get("error")):
                    by_case.setdefault(row["case_id"], []).append((variant["name"], row))

        pairs = []
        for case_id, answers in by_case.items():
            for index, (model_a, row_a) in enumerate(answers):
                for model_b, row_b in answers[index + 1:]:
                    question = row_a.get("input")
                    if question is None:
                        case = row_a.get("case")
                        question = case.get("input") if isinstance(case, dict) else case_id
                    if question is None:
                        question = case_id
                    pairs.append({
                        "question": self._question_text(question),
                        "answer_a": row_a["response"],
                        "model_a": model_a,
                        "answer_b": row_b["response"],
                        "model_b": model_b,
                        "case_id": case_id,
                        "question_type": row_a.get("question_type") or row_b.get("question_type"),
                        "tags": self._evaluation_tags(row_a) or self._evaluation_tags(row_b),
                    })
        if not pairs:
            raise ValueError("这份评测没有可比较的同题回答")
        return self.create("评测结果盲评", pairs, {"type": "evaluation", "evaluation_id": evaluation_id})

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            session = self._read(session_id)
            return self._public(session) if session else None

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            sessions = []
            for path in sorted(self.storage_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
                try:
                    session = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(session, dict):
                    sessions.append(self._summary(session))
            return sessions

    def vote(self, session_id: str, question_id: str, choice: str, comment: str = "") -> dict[str, Any]:
        if choice not in {"left", "right", "tie", "skip"}:
            raise ValueError("请选择左侧、右侧、平局或跳过")
        if not isinstance(comment, str):
            raise ValueError("评语必须是文本")
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if session.get("revealed"):
                raise ValueError("会话已经揭晓，无法修改投票")
            question = next((item for item in session["questions"] if item["id"] == question_id), None)
            if question is None:
                raise ValueError("找不到这道盲评题目")
            question["vote"] = choice
            question["comment"] = comment.strip()
            self._save(session)
            return self._public(session)

    def reveal(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if not session.get("revealed"):
                if any(not question.get("vote") for question in session["questions"]):
                    raise ValueError("请先完成全部题目的投票或跳过，再揭晓模型")
                session["revealed"] = True
                session["revealed_at"] = datetime.now(timezone.utc).isoformat()
                self._save(session)
            return self._public(session)

    def export_csv(self, session_id: str) -> str:
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if not session.get("revealed"):
                raise ValueError("揭晓模型后才能导出结果")
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(["题号", "问题类型", "样例编号", "问题", "左侧模型", "左侧答案", "右侧模型", "右侧答案", "选择", "偏好模型", "评语"])
            labels = {"left": "左侧更好", "right": "右侧更好", "tie": "平局", "skip": "跳过"}
            for question in session["questions"]:
                choice = question.get("vote")
                preferred = question["left_model"] if choice == "left" else question["right_model"] if choice == "right" else ""
                writer.writerow([
                    question["number"], "、".join(question.get("question_types", ["未分类"])),
                    question.get("case_id", ""), self._question_text(question["question"]),
                    question["left_model"], question["left_answer"], question["right_model"],
                    question["right_answer"], labels.get(choice, ""), preferred, question.get("comment", ""),
                ])
            return output.getvalue()

    def _public(self, session: dict[str, Any]) -> dict[str, Any]:
        result = self._summary(session)
        questions = []
        for item in session["questions"]:
            question = {
                "id": item["id"], "number": item["number"], "case_id": item.get("case_id", ""),
                "question": item["question"],
                "question_type": "、".join(item.get("question_types", ["未分类"])),
                "question_types": item.get("question_types", ["未分类"]),
                "left": {"answer": item["left_answer"]}, "right": {"answer": item["right_answer"]},
                "vote": item.get("vote"), "comment": item.get("comment", ""),
            }
            if session.get("revealed"):
                question.update(left_model=item["left_model"], right_model=item["right_model"])
            questions.append(question)
        result["questions"] = questions
        result["progress"] = self._progress(session)
        if session.get("revealed"):
            result["results"] = self._results(session)
            result["type_preferences"] = self._results_by_type(session)
        return result

    @staticmethod
    def _progress(session: dict[str, Any]) -> dict[str, int]:
        questions = session.get("questions", [])
        return {
            "voted": sum(bool(item.get("vote")) for item in questions),
            "total": len(questions),
        }

    @classmethod
    def _summary(cls, session: dict[str, Any]) -> dict[str, Any]:
        revealed = bool(session.get("revealed"))
        return {
            "id": session.get("id"),
            "title": session.get("title") if revealed else "未揭晓的盲评",
            "source": session.get("source"),
            "created_at": session.get("created_at"),
            "revealed_at": session.get("revealed_at"),
            "revealed": revealed,
            "progress": cls._progress(session),
        }

    @staticmethod
    def _stats_for(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        stats: dict[str, dict[str, int]] = {}
        for question in questions:
            for model in (question["left_model"], question["right_model"]):
                stats.setdefault(model, {"wins": 0, "ties": 0, "losses": 0, "sample_count": 0, "skipped": 0})
            left, right = question["left_model"], question["right_model"]
            if question.get("vote") == "skip":
                stats[left]["skipped"] += 1
                stats[right]["skipped"] += 1
                continue
            stats[left]["sample_count"] += 1
            stats[right]["sample_count"] += 1
            if question.get("vote") == "left":
                stats[left]["wins"] += 1
                stats[right]["losses"] += 1
            elif question.get("vote") == "right":
                stats[right]["wins"] += 1
                stats[left]["losses"] += 1
            elif question.get("vote") == "tie":
                stats[left]["ties"] += 1
                stats[right]["ties"] += 1

        rows = []
        for model, counts in stats.items():
            samples = counts["sample_count"]
            rows.append({
                "model": model,
                **counts,
                "votes": samples,
                "preference_rate": (counts["wins"] + counts["ties"] / 2) / samples if samples else 0,
                "win_rate": (counts["wins"] + counts["ties"] / 2) / samples if samples else 0,
            })
        return sorted(rows, key=lambda item: item["model"].casefold())

    @classmethod
    def _results(cls, session: dict[str, Any]) -> list[dict[str, Any]]:
        return cls._stats_for(session["questions"])

    @classmethod
    def _results_by_type(cls, session: dict[str, Any]) -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for question in session["questions"]:
            for question_type in question.get("question_types", ["未分类"]):
                grouped.setdefault(question_type, []).append(question)
        return [
            {"question_type": question_type, "results": cls._stats_for(questions)}
            for question_type, questions in sorted(grouped.items())
        ]

    @staticmethod
    def _question_types(pair: dict[str, Any]) -> list[str]:
        question_type = pair.get("question_type")
        if isinstance(question_type, str) and question_type.strip():
            return [question_type.strip()]
        tags = pair.get("tags")
        if isinstance(tags, list):
            normalized = list(dict.fromkeys(tag.strip() for tag in tags if isinstance(tag, str) and tag.strip()))
            if normalized:
                return normalized
        return ["未分类"]

    @staticmethod
    def _evaluation_tags(row: dict[str, Any]) -> list[str]:
        tags = row.get("tags")
        if not isinstance(tags, list) or not tags:
            case = row.get("case")
            tags = case.get("tags") if isinstance(case, dict) else []
        return tags if isinstance(tags, list) else []

    @staticmethod
    def _question_text(question: Any) -> str:
        return question if isinstance(question, str) else json.dumps(question, ensure_ascii=False, indent=2)

    def _read(self, session_id: str) -> dict[str, Any] | None:
        try:
            uuid.UUID(session_id)
        except (ValueError, AttributeError, TypeError):
            return None
        path = self.storage_dir / f"{session_id}.json"
        if not path.is_file():
            return None
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return session if isinstance(session, dict) and session.get("id") == session_id else None

    def _save(self, session: dict[str, Any]) -> None:
        path = self.storage_dir / f"{session['id']}.json"
        pending = self.storage_dir / f".{session['id']}.tmp"
        pending.write_text(json.dumps(session, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)


def render_report(session: dict[str, Any]) -> str:
    """生成仅在模型身份揭晓后可用的独立 HTML 结果页。"""
    if not session.get("revealed"):
        raise ValueError("揭晓模型后才能查看结果报告")
    escape_html = escape
    results = session.get("results", [])
    rows = "".join(
        f"<tr><td>{escape_html(item['model'])}</td><td>{item['wins']}</td><td>{item['ties']}</td>"
        f"<td>{item['losses']}</td><td>{item['sample_count']}</td></tr>"
        for item in results
    )
    questions = []
    labels = {"left": "左侧更好", "right": "右侧更好", "tie": "平局", "skip": "跳过"}
    for item in session.get("questions", []):
        question = escape_html(BlindVotingStore._question_text(item["question"]))
        choice = labels.get(item.get("vote"), "")
        comment = f"<p><strong>评语：</strong>{escape_html(item['comment'])}</p>" if item.get("comment") else ""
        question_type = escape_html("、".join(item.get("question_types", ["未分类"])))
        questions.append(
            f"<section><h2>第 {item['number']} 题 · {choice} · {question_type}</h2><h3>问题</h3><pre>{question}</pre>"
            f"<div class='pair'><article><h3>{escape_html(item['left_model'])}</h3><pre>{escape_html(item['left']['answer'])}</pre></article>"
            f"<article><h3>{escape_html(item['right_model'])}</h3><pre>{escape_html(item['right']['answer'])}</pre></article></div>{comment}</section>"
        )
    title = escape_html(session.get("title", "盲评结果"))
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        f"<title>{title} · 盲评结果</title><style>body{{font:16px/1.6 system-ui,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#1f2937}}"
        "table{border-collapse:collapse;width:100%;margin:1rem 0 2rem}th,td{border:1px solid #d1d5db;padding:.6rem;text-align:left}th{background:#f3f4f6}"
        "section{border-top:1px solid #d1d5db;padding:1.5rem 0}.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}"
        "article{border:1px solid #d1d5db;border-radius:8px;padding:1rem;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f7f8fa;padding:.8rem;border-radius:6px}"
        ".note{color:#5b6472}@media(max-width:680px){.pair{grid-template-columns:1fr}}</style></head><body>"
        f"<h1>{title}</h1><p class='note'>统计描述本次评审。样本较少时，结果不代表模型的普遍能力排名。跳过的题目不计入偏好统计。</p>"
        f"<h2>模型统计</h2><table><thead><tr><th>模型</th><th>胜</th><th>平</th><th>负</th><th>有效样本</th></tr></thead><tbody>{rows}</tbody></table>"
        f"<h2>逐题复盘</h2>{''.join(questions)}</body></html>"
    )

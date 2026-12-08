"""保存盲评答案、判断，并在揭晓后展示模型身份。"""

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


class BlindReviewStore:
    """Create, resume, and reveal local blind-review sessions."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".blind-review"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._random = random.SystemRandom()

    def create(self, title: str, pairs: list[dict[str, Any]], source: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("请填写盲评会话名称")
        if not isinstance(pairs, list) or not pairs:
            raise ValueError("请至少导入一组问题与答案")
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
                "question": question,
                "left_answer": left_answer,
                "right_answer": right_answer,
                "left_model": left_model,
                "right_model": right_model,
                "vote": None,
                "comment": "",
                "revealed": False,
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
        if not isinstance(evaluation, dict):
            raise ValueError("评测结果必须是 JSON 对象")
        evaluation_id = evaluation.get("id")
        variants = evaluation.get("variants")
        if not isinstance(evaluation_id, str) or not evaluation_id or not isinstance(variants, list) or len(variants) != 2:
            raise ValueError("评测结果必须恰好包含两个答案版本")
        answers_by_variant: list[dict[str, tuple[Any, str]]] = []
        models = []
        for variant in variants:
            if not isinstance(variant, dict) or not isinstance(variant.get("name"), str) or not variant["name"].strip():
                raise ValueError("评测结果的答案版本格式无效")
            rows = variant.get("rows", [])
            if not isinstance(rows, list):
                raise ValueError("评测结果的答案列表格式无效")
            model = variant.get("model")
            answers: dict[str, tuple[Any, str]] = {}
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
                    continue
                if not isinstance(row.get("response"), str) or not row["response"].strip() or row.get("error"):
                    continue
                case_id = row["case_id"]
                if case_id in answers:
                    raise ValueError("评测结果包含重复题目答案")
                row_model = row.get("model")
                answers[case_id] = (row.get("input"), row["response"])
                if not isinstance(model, str) or not model.strip():
                    model = row_model
            if not isinstance(model, str) or not model.strip():
                model = variant["name"]
            models.append(model.strip())
            answers_by_variant.append(answers)

        pairs = []
        first_answers, second_answers = answers_by_variant
        for case_id, (question, answer_a) in first_answers.items():
            if case_id not in second_answers:
                continue
            answer_b = second_answers[case_id][1]
            pairs.append({
                "question": question if isinstance(question, str) else json.dumps(question, ensure_ascii=False, indent=2),
                "answer_a": answer_a,
                "model_a": models[0],
                "answer_b": answer_b,
                "model_b": models[1],
                "case_id": case_id,
            })
        if not pairs:
            raise ValueError("评测结果没有两版都成功的共同题目")
        session = self.create("评测结果盲评", pairs, {"type": "evaluation", "evaluation_id": evaluation_id})
        return session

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
        if not isinstance(choice, str) or choice not in {"left", "right", "tie", "both_bad"}:
            raise ValueError("请选择左侧更好、右侧更好、平局或都不好")
        if not isinstance(comment, str):
            raise ValueError("评语必须是文本")
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if session["revealed"]:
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
            if not session["revealed"]:
                session["revealed"] = True
                session["revealed_at"] = datetime.now(timezone.utc).isoformat()
                for question in session["questions"]:
                    question["revealed"] = True
                self._save(session)
            return self._public(session)

    def export_csv(self, session_id: str) -> str:
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("找不到盲评会话")
            if not session["revealed"]:
                raise ValueError("揭晓模型后才能导出结果")
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(["题号", "问题", "左侧模型", "左侧答案", "右侧模型", "右侧答案", "选择", "获胜模型", "评语", "是否已评审", "是否已揭晓"])
            for question in session["questions"]:
                choice = question.get("vote")
                choice_label = {"left": "左侧更好", "right": "右侧更好", "tie": "平局", "both_bad": "都不好"}.get(choice, "未评审")
                winner = question["left_model"] if choice == "left" else question["right_model"] if choice == "right" else "平局" if choice == "tie" else "都不好" if choice == "both_bad" else ""
                writer.writerow([question["number"], self._question_text(question["question"]), question["left_model"], question["left_answer"], question["right_model"], question["right_answer"], choice_label, winner, question.get("comment", ""), "是" if choice else "否", "是" if question.get("revealed", session["revealed"]) else "否"])
            return output.getvalue()

    def _public(self, session: dict[str, Any]) -> dict[str, Any]:
        result = self._summary(session)
        questions = []
        for item in session["questions"]:
            question = {
                "id": item["id"], "number": item["number"], "question": item["question"],
                "left": {"answer": item["left_answer"]}, "right": {"answer": item["right_answer"]},
                "vote": item["vote"], "comment": item["comment"],
                "revealed": bool(item.get("revealed", session["revealed"])),
            }
            if question["revealed"]:
                question.update(left_model=item["left_model"], right_model=item["right_model"])
            questions.append(question)
        result["questions"] = questions
        result["progress"] = {"voted": sum(bool(item["vote"]) for item in session["questions"]), "total": len(session["questions"])}
        if session["revealed"]:
            result["results"] = self._results(session)
        return result

    @staticmethod
    def _summary(session: dict[str, Any]) -> dict[str, Any]:
        return {key: session.get(key) for key in ("id", "title", "source", "created_at", "revealed_at", "revealed")} | {
            "progress": {"voted": sum(bool(item.get("vote")) for item in session.get("questions", [])), "total": len(session.get("questions", []))},
        }

    @staticmethod
    def _results(session: dict[str, Any]) -> list[dict[str, Any]]:
        stats: dict[str, dict[str, int]] = {}
        for question in session["questions"]:
            for model in (question["left_model"], question["right_model"]):
                stats.setdefault(model, {"wins": 0, "ties": 0, "both_bad": 0, "losses": 0, "votes": 0})
            if not question.get("vote"):
                continue
            left, right = question["left_model"], question["right_model"]
            stats[left]["votes"] += 1
            stats[right]["votes"] += 1
            if question["vote"] == "left":
                stats[left]["wins"] += 1
                stats[right]["losses"] += 1
            elif question["vote"] == "right":
                stats[right]["wins"] += 1
                stats[left]["losses"] += 1
            elif question["vote"] == "tie":
                stats[left]["ties"] += 1
                stats[right]["ties"] += 1
            else:
                stats[left]["both_bad"] += 1
                stats[right]["both_bad"] += 1
        rows = []
        for model, counts in stats.items():
            votes = counts["votes"]
            rows.append({"model": model, **counts, "win_rate": (counts["wins"] + counts["ties"] / 2) / votes if votes else 0})
        return sorted(rows, key=lambda item: (-item["win_rate"], -item["wins"], item["model"].casefold()))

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
    """Render a self-contained, shareable report after model identities are revealed."""
    if not session.get("revealed"):
        raise ValueError("揭晓模型后才能查看分享报告")
    escape_html = escape
    rows = "".join(
        f"<tr><td>{escape_html(item['model'])}</td><td>{item['wins']}</td><td>{item['ties']}</td><td>{item['both_bad']}</td><td>{item['losses']}</td><td>{item['win_rate']:.0%}</td></tr>"
        for item in session.get("results", [])
    )
    questions = []
    for item in session["questions"]:
        choice = {"left": "左侧更好", "right": "右侧更好", "tie": "平局", "both_bad": "都不好"}.get(item.get("vote"), "未评审")
        question_text = escape_html(BlindReviewStore._question_text(item["question"]))
        comment = f"<p><strong>评语：</strong>{escape_html(item['comment'])}</p>" if item.get("comment") else ""
        identities = "已揭晓" if item.get("revealed", session.get("revealed")) else "尚未揭晓"
        questions.append(
            f"<section><h2>第 {item['number']} 题 · {escape_html(choice)} · {identities}</h2><h3>问题</h3><pre>{question_text}</pre>"
            f"<div class='pair'><article><h3>{escape_html(item.get('left_model', '左侧模型'))}</h3><pre>{escape_html(item['left']['answer'])}</pre></article>"
            f"<article><h3>{escape_html(item.get('right_model', '右侧模型'))}</h3><pre>{escape_html(item['right']['answer'])}</pre></article></div>{comment}</section>"
        )
    title = escape_html(session.get("title", "盲评结果"))
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        f"<title>{title} · 盲评结果</title><style>body{{font:16px/1.6 system-ui,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#1f2937}}"
        "table{border-collapse:collapse;width:100%;margin:1rem 0 2rem}th,td{border:1px solid #d1d5db;padding:.6rem;text-align:left}th{background:#f3f4f6}"
        "section{border-top:1px solid #d1d5db;padding:1.5rem 0}.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}"
        "article{border:1px solid #d1d5db;border-radius:8px;padding:1rem;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f7f8fa;padding:.8rem;border-radius:6px}"
        ".note{color:#5b6472}@media(max-width:680px){.pair{grid-template-columns:1fr}}</style></head><body>"
        f"<h1>{title}</h1><p class='note'>胜率按平局折半计算。小样本胜率仅描述本次评审，不代表模型的普遍能力排名。</p>"
        f"<h2>模型统计</h2><table><thead><tr><th>模型</th><th>获选</th><th>平局</th><th>都不好</th><th>落选</th><th>胜率（平局折半）</th></tr></thead><tbody>{rows}</tbody></table>"
        f"<h2>逐题复盘</h2>{''.join(questions)}</body></html>"
    )

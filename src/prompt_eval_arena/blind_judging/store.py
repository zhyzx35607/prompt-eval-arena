"""Persist blind pairwise votes for saved evaluations."""

from collections import Counter
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import random
import threading
import uuid
from typing import Any

CRITERIA = ("correctness", "usefulness", "preference")
CHOICES = ("left", "right", "tie", "skip")


class BlindJudgingStore:
    """Create, resume, and reveal local pairwise judging sessions."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir) / ".blind-judging"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._random = random.SystemRandom()

    def get_or_create(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        """Return the existing session for a run or create its anonymized pairs."""
        evaluation_id = evaluation.get("id")
        if not isinstance(evaluation_id, str) or not evaluation_id:
            raise ValueError("Saved evaluation has no id")
        with self._lock:
            for path in self.storage_dir.glob("*.json"):
                try:
                    session = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if session.get("evaluation_id") == evaluation_id:
                    return self._public(session)
            session = self._make_session(evaluation)
            self._save(session)
            return self._public(session)

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            session = self._read(session_id)
            return self._public(session) if session else None

    def get_for_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        """Find a session without creating one, for saved-run resume controls."""
        with self._lock:
            for path in self.storage_dir.glob("*.json"):
                try:
                    session = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if session.get("evaluation_id") == evaluation_id:
                    return self._public(session)
        return None

    def vote(self, session_id: str, comparison_id: str, criterion: str, choice: str) -> dict[str, Any]:
        if criterion not in CRITERIA:
            raise ValueError(f"Choose one of: {', '.join(CRITERIA)}")
        if choice not in CHOICES:
            raise ValueError(f"Choose one of: {', '.join(CHOICES)}")
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("Judging session not found")
            if session["revealed"]:
                raise ValueError("This judging session has been revealed")
            comparison = next((item for item in session["comparisons"] if item["id"] == comparison_id), None)
            if comparison is None:
                raise ValueError("Comparison not found in this session")
            session["votes"].setdefault(comparison_id, {})[criterion] = choice
            self._save(session)
            return self._public(session)

    def reveal(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("Judging session not found")
            if not session["revealed"]:
                completed = sum(len(votes) for votes in session["votes"].values())
                required = len(session["comparisons"]) * len(CRITERIA)
                if completed < required:
                    raise ValueError("Vote or skip each comparison for every criterion before revealing")
                session["revealed"] = True
                session["revealed_at"] = datetime.now(timezone.utc).isoformat()
                self._save(session)
            return self._public(session)

    def export_votes(self, session_id: str) -> dict[str, Any]:
        """Return votes with answer identities, available after reveal."""
        with self._lock:
            session = self._read(session_id)
            if session is None:
                raise ValueError("Judging session not found")
            if not session["revealed"]:
                raise ValueError("Reveal the judging session before exporting identified votes")
            by_index = {variant["index"]: variant for variant in session["variants"]}
            records = []
            for comparison in session["comparisons"]:
                pair_votes = session["votes"].get(comparison["id"], {})
                left_variant = by_index[comparison["left_variant"]]
                right_variant = by_index[comparison["right_variant"]]
                for criterion in CRITERIA:
                    choice = pair_votes.get(criterion)
                    if choice is None:
                        continue
                    records.append({
                        "comparison": comparison["number"],
                        "case_id": comparison["case_id"],
                        "criterion": criterion,
                        "choice": choice,
                        "left_variant": left_variant["name"],
                        "right_variant": right_variant["name"],
                        "winner": left_variant["name"] if choice == "left" else right_variant["name"] if choice == "right" else None,
                        "left_response": comparison["left_response"],
                        "right_response": comparison["right_response"],
                    })
            return {
                "session_id": session["id"],
                "evaluation_id": session["evaluation_id"],
                "model": session["model"],
                "created_at": session["created_at"],
                "revealed_at": session["revealed_at"],
                "criteria": list(CRITERIA),
                "leaderboards": self._leaderboards(session),
                "votes": records,
            }

    def _make_session(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        variants = evaluation.get("variants")
        if not isinstance(variants, list) or len(variants) < 2:
            raise ValueError("Blind judging needs at least two prompt variants")
        identities = []
        for index, variant in enumerate(variants):
            if not isinstance(variant, dict) or not isinstance(variant.get("name"), str):
                raise ValueError("Saved evaluation has an invalid prompt variant")
            identities.append({"index": index, "name": variant["name"], "template": variant.get("template", "")})

        indexed_rows: list[dict[str, dict[str, Any]]] = []
        for variant in variants:
            rows = variant.get("rows", [])
            indexed_rows.append({row["case_id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("case_id"), str)})
        common_case_ids = list(dict.fromkeys(row["case_id"] for variant in variants for row in variant.get("rows", []) if isinstance(row, dict) and isinstance(row.get("case_id"), str)))
        pairs: list[dict[str, Any]] = []
        for case_id in common_case_ids:
            available = [index for index, rows in enumerate(indexed_rows)
                         if case_id in rows and not rows[case_id].get("error") and isinstance(rows[case_id].get("response"), str)]
            if len(available) < 2:
                continue
            case_rows = [indexed_rows[index][case_id] for index in available]
            for left_position in range(len(available)):
                for right_position in range(left_position + 1, len(available)):
                    left_index, right_index = available[left_position], available[right_position]
                    left_row, right_row = case_rows[left_position], case_rows[right_position]
                    pairs.append({
                        "id": str(uuid.uuid4()),
                        "case_id": case_id,
                        "input": left_row.get("input"),
                        "left_variant": left_index,
                        "right_variant": right_index,
                        "left_response": left_row["response"],
                        "right_response": right_row["response"],
                    })
        if not pairs:
            raise ValueError("This evaluation has no cases with two successful answers")

        self._random.shuffle(pairs)
        if len(pairs) == 1:
            orientations = [self._random.randrange(2)]
        else:
            orientations = [index % 2 for index in range(len(pairs))]
            self._random.shuffle(orientations)
        for number, (pair, flip) in enumerate(zip(pairs, orientations), 1):
            if flip:
                pair["left_variant"], pair["right_variant"] = pair["right_variant"], pair["left_variant"]
                pair["left_response"], pair["right_response"] = pair["right_response"], pair["left_response"]
            pair["number"] = number

        case_labels = {}
        for pair in pairs:
            if pair["case_id"] not in case_labels:
                case_labels[pair["case_id"]] = f"Example {len(case_labels) + 1}"
            pair["label"] = case_labels[pair["case_id"]]

        now = datetime.now(timezone.utc).isoformat()
        return {
            "id": str(uuid.uuid4()),
            "evaluation_id": evaluation["id"],
            "created_at": now,
            "revealed_at": None,
            "revealed": False,
            "model": evaluation.get("model", ""),
            "variants": identities,
            "comparisons": pairs,
            "votes": {},
        }

    def _public(self, session: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": session["id"],
            "evaluation_id": session["evaluation_id"],
            "created_at": session["created_at"],
            "revealed_at": session["revealed_at"],
            "revealed": session["revealed"],
            "criteria": list(CRITERIA),
            "comparison_count": len(session["comparisons"]),
            "comparisons": [],
            "progress": {
                "voted": sum(len(votes) for votes in session["votes"].values()),
                "total": len(session["comparisons"]) * len(CRITERIA),
                "by_criterion": {},
            },
            "votes": [
                {"comparison_id": comparison["id"], "criterion": criterion, "choice": choice}
                for comparison in session["comparisons"]
                for criterion, choice in session["votes"].get(comparison["id"], {}).items()
            ],
        }
        for criterion in CRITERIA:
            voted = sum(criterion in session["votes"].get(comparison["id"], {}) for comparison in session["comparisons"])
            result["progress"]["by_criterion"][criterion] = {"voted": voted, "total": len(session["comparisons"])}
        for comparison in session["comparisons"]:
            votes = session["votes"].get(comparison["id"], {})
            item = {
                "id": comparison["id"],
                "number": comparison["number"],
                "label": comparison["label"],
                "input": comparison["input"],
                "left": {"response": comparison["left_response"]},
                "right": {"response": comparison["right_response"]},
                "votes": {criterion: votes.get(criterion) for criterion in CRITERIA},
            }
            if session["revealed"]:
                by_index = {variant["index"]: variant for variant in session["variants"]}
                item["case_id"] = comparison["case_id"]
                item["left"]["name"] = by_index[comparison["left_variant"]]["name"]
                item["right"]["name"] = by_index[comparison["right_variant"]]["name"]
                item["left"]["template"] = by_index[comparison["left_variant"]]["template"]
                item["right"]["template"] = by_index[comparison["right_variant"]]["template"]
            result["comparisons"].append(item)
        result["submitted_votes"] = sum(len(votes) for votes in session["votes"].values())
        if session["revealed"]:
            result["model"] = session["model"]
            result["leaderboards"] = self._leaderboards(session)
        return result

    def _leaderboards(self, session: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        by_index = {variant["index"]: variant for variant in session["variants"]}
        leaderboards = {}
        for criterion in CRITERIA:
            counts = {index: Counter() for index in by_index}
            for comparison in session["comparisons"]:
                left, right = comparison["left_variant"], comparison["right_variant"]
                counts[left]["comparisons"] += 1
                counts[right]["comparisons"] += 1
                choice = session["votes"].get(comparison["id"], {}).get(criterion)
                if choice == "left":
                    counts[left]["wins"] += 1
                    counts[right]["losses"] += 1
                elif choice == "right":
                    counts[right]["wins"] += 1
                    counts[left]["losses"] += 1
                elif choice == "tie":
                    counts[left]["ties"] += 1
                    counts[right]["ties"] += 1
                elif choice == "skip":
                    counts[left]["skips"] += 1
                    counts[right]["skips"] += 1
            rows = []
            for index, variant in by_index.items():
                item = counts[index]
                wins, ties, losses, skips = (item[key] for key in ("wins", "ties", "losses", "skips"))
                rows.append({
                    "name": variant["name"],
                    "wins": wins,
                    "ties": ties,
                    "losses": losses,
                    "skips": skips,
                    "votes": wins + ties + losses,
                    "comparisons": item["comparisons"],
                    "points": wins + ties / 2,
                })
            rows.sort(key=lambda item: (-item["points"], -item["wins"], item["name"].casefold()))
            previous_points = None
            place = 0
            for position, item in enumerate(rows, 1):
                if item["points"] != previous_points:
                    place = position
                    previous_points = item["points"]
                item["place"] = place
            leaderboards[criterion] = rows
        return leaderboards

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
        return session if session.get("id") == session_id else None

    def _save(self, session: dict[str, Any]) -> None:
        path = self.storage_dir / f"{session['id']}.json"
        pending = self.storage_dir / f".{session['id']}.tmp"
        pending.write_text(json.dumps(session, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)


def render_blind_report(session: dict[str, Any]) -> str:
    """Build a self-contained report after answer identities have been revealed."""
    if not session.get("revealed"):
        raise ValueError("Reveal the judging session before exporting its report")
    escape_html = escape
    styles = "body{font:15px/1.55 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#202820}h1,h2{line-height:1.2}table{border-collapse:collapse;width:100%;margin:1rem 0 2rem}th,td{border:1px solid #d6ded6;padding:.55rem;text-align:left}th{background:#f4f7f3}section{margin:2rem 0;padding-top:1rem;border-top:1px solid #d6ded6}.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}.answer{border:1px solid #d6ded6;border-radius:8px;padding:1rem;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7f5;padding:.8rem;border-radius:6px}.muted{color:#697369}@media(max-width:700px){.pair{grid-template-columns:1fr}}@media print{section,.answer{break-inside:avoid}body{font-size:11px}}"
    leaderboards = []
    for criterion, rows in session["leaderboards"].items():
        body = "".join(
            "<tr>" + "".join(f"<td>{escape_html(str(value))}</td>" for value in
                                 (row["place"], row["name"], row["wins"], row["ties"], row["losses"], row["skips"], row["votes"], row["comparisons"], row["points"])) + "</tr>"
            for row in rows
        )
        leaderboards.append(f"<h3>{escape_html(criterion.title())}</h3><table><thead><tr><th>Place</th><th>Prompt variant</th><th>Wins</th><th>Ties</th><th>Losses</th><th>Skips</th><th>Votes</th><th>Comparisons</th><th>Points</th></tr></thead><tbody>{body}</tbody></table>")
    comparisons = []
    for comparison in session["comparisons"]:
        votes = " · ".join(f"{escape_html(name.title())}: {escape_html(value or 'not judged')}" for name, value in comparison["votes"].items())
        left = f"<article class='answer'><h3>{escape_html(comparison['left']['name'])}</h3><pre>{escape_html(comparison['left']['response'])}</pre><details><summary>Prompt</summary><pre>{escape_html(comparison['left']['template'])}</pre></details></article>"
        right = f"<article class='answer'><h3>{escape_html(comparison['right']['name'])}</h3><pre>{escape_html(comparison['right']['response'])}</pre><details><summary>Prompt</summary><pre>{escape_html(comparison['right']['template'])}</pre></details></article>"
        input_text = escape_html(json.dumps(comparison["input"], ensure_ascii=False, indent=2))
        comparisons.append(f"<section><h2>{escape_html(comparison['label'])} · comparison {comparison['number']}</h2><p class='muted'>Case id: {escape_html(comparison['case_id'])}<br>{votes}</p><h3>Input</h3><pre>{input_text}</pre><div class='pair'>{left}{right}</div></section>")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<title>Blind judging results</title><style>{styles}</style></head><body><h1>Blind judging results</h1>"
            f"<p>Model: {escape_html(session.get('model', ''))} · Revealed {escape_html(session.get('revealed_at', ''))}</p>"
            "<p>Pairwise human judgments are descriptive counts from this session.</p><h2>Leaderboard</h2>"
            f"{''.join(leaderboards)}<h2>Judged answers</h2>{''.join(comparisons)}</body></html>")


render_report = render_blind_report

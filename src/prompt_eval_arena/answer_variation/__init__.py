"""Run and persist sequential real-model answer variation experiments."""

from __future__ import annotations

import csv
import io
import json
import math
import queue
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from typing import Any

from prompt_arena.providers import Provider, ProviderError


_EXPERIMENT_ID = re.compile(r"[a-f0-9-]{36}")
_DONE_ANSWER_STATES = {"completed", "error"}


def summarize_answers(answers: list[dict[str, Any]], phrase: str = "") -> dict[str, Any]:
    """Return compact latency, character-length, and phrase-hit statistics."""
    completed = [answer for answer in answers if answer.get("status") in _DONE_ANSWER_STATES]
    successful = [answer for answer in completed if answer.get("status") == "completed"]

    def distribution(values: list[float | int]) -> dict[str, float | int | None]:
        if not values:
            return {"min": None, "median": None, "max": None, "average": None}
        return {
            "min": min(values),
            "median": round(median(values), 1),
            "max": max(values),
            "average": round(mean(values), 1),
        }

    latencies = [answer["latency_ms"] for answer in successful if isinstance(answer.get("latency_ms"), (int, float))]
    lengths = [answer["output_length"] for answer in successful if isinstance(answer.get("output_length"), int)]
    return {
        "completed": len(completed),
        "successful": len(successful),
        "failed": len(completed) - len(successful),
        "latency_ms": distribution(latencies),
        "output_length": distribution(lengths),
        "phrase_hit_count": sum(bool(answer.get("phrase_hit")) for answer in successful) if phrase else None,
    }


class AnswerVariationStore:
    """Persist each experiment and each completed model request as JSON."""

    def __init__(self, storage_dir: Path):
        self.directory = storage_dir / "answer-variation"
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._interrupt_previous_runs()

    def _path(self, experiment_id: str) -> Path:
        if not isinstance(experiment_id, str) or not _EXPERIMENT_ID.fullmatch(experiment_id):
            raise ValueError("实验编号无效")
        return self.directory / f"{experiment_id}.json"

    def _read(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _write(self, experiment: dict[str, Any]) -> None:
        path = self._path(experiment["id"])
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(experiment, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)

    def _interrupt_previous_runs(self) -> None:
        """Mark work that was active when a previous server process stopped."""
        with self._lock:
            for path in self.directory.glob("*.json"):
                experiment = self._read(path)
                if not experiment or experiment.get("status") not in {"queued", "running"}:
                    continue
                experiment["status"] = "interrupted"
                experiment["finished_at"] = datetime.now(timezone.utc).isoformat()
                for group in experiment.get("groups", []):
                    for answer in group.get("answers", []):
                        if answer.get("status") in {"queued", "running"}:
                            answer["status"] = "interrupted"
                    group["statistics"] = summarize_answers(group.get("answers", []), experiment.get("phrase", ""))
                self._write(experiment)

    def create(
        self,
        question: str,
        groups: list[dict[str, Any]],
        model: str,
        provider: str,
        phrase: str = "",
    ) -> dict[str, Any]:
        experiment_id = str(uuid.uuid4())
        total_count = sum(group["repetitions"] for group in groups)
        experiment = {
            "id": experiment_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "queued",
            "model": model,
            "provider": provider,
            "question": question,
            "phrase": phrase,
            "groups": [
                {
                    "temperature": group["temperature"],
                    "repetitions": group["repetitions"],
                    "answers": [
                        {
                            "repetition": repetition,
                            "status": "queued",
                            "response": None,
                            "error": None,
                            "latency_ms": None,
                            "output_length": None,
                            "phrase_hit": None,
                        }
                        for repetition in range(1, group["repetitions"] + 1)
                    ],
                    "statistics": summarize_answers([], phrase),
                }
                for group in groups
            ],
            "completed_count": 0,
            "total_count": total_count,
        }
        with self._lock:
            self._write(experiment)
        return experiment

    def get(self, experiment_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._read(self._path(experiment_id))

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            experiments = [self._read(path) for path in self.directory.glob("*.json")]
        return sorted(
            (item for item in experiments if item is not None),
            key=lambda item: item.get("created_at", ""),
            reverse=True,
        )

    def set_phrase(self, experiment_id: str, phrase: str) -> dict[str, Any]:
        if not isinstance(phrase, str):
            raise ValueError("希望出现的短语必须是文本")
        with self._lock:
            experiment = self._read(self._path(experiment_id))
            if experiment is None:
                raise ValueError("找不到回答变化实验")
            experiment["phrase"] = phrase.strip()
            self._refresh_phrase_hits(experiment)
            self._write(experiment)
            return experiment

    def set_status(self, experiment_id: str, status: str) -> None:
        with self._lock:
            experiment = self._read(self._path(experiment_id))
            if experiment is None:
                raise ValueError("找不到回答变化实验")
            experiment["status"] = status
            if status in {"completed", "completed_with_errors", "interrupted"}:
                experiment["finished_at"] = datetime.now(timezone.utc).isoformat()
            self._write(experiment)

    def set_answer_status(self, experiment_id: str, group_index: int, answer_index: int, status: str) -> None:
        with self._lock:
            experiment = self._read(self._path(experiment_id))
            if experiment is None:
                raise ValueError("找不到回答变化实验")
            answer = experiment["groups"][group_index]["answers"][answer_index]
            answer["status"] = status
            self._write(experiment)

    def save_answer(
        self,
        experiment_id: str,
        group_index: int,
        answer_index: int,
        response: str | None,
        latency_ms: float | None,
        error: str | None,
    ) -> None:
        with self._lock:
            experiment = self._read(self._path(experiment_id))
            if experiment is None:
                raise ValueError("找不到回答变化实验")
            answer = experiment["groups"][group_index]["answers"][answer_index]
            answer["status"] = "completed" if error is None else "error"
            answer["response"] = response
            answer["error"] = error
            answer["latency_ms"] = round(latency_ms, 1) if latency_ms is not None else None
            answer["output_length"] = len(response) if response is not None else None
            answer["phrase_hit"] = self._phrase_hit(response, experiment.get("phrase", ""))
            experiment["completed_count"] = sum(
                answer_item.get("status") in _DONE_ANSWER_STATES
                for group in experiment["groups"]
                for answer_item in group["answers"]
            )
            group = experiment["groups"][group_index]
            group["statistics"] = summarize_answers(group["answers"], experiment.get("phrase", ""))
            self._write(experiment)

    def _refresh_phrase_hits(self, experiment: dict[str, Any]) -> None:
        phrase = experiment.get("phrase", "")
        for group in experiment.get("groups", []):
            for answer in group.get("answers", []):
                if answer.get("status") == "completed":
                    answer["phrase_hit"] = self._phrase_hit(answer.get("response"), phrase)
            group["statistics"] = summarize_answers(group.get("answers", []), phrase)

    @staticmethod
    def _phrase_hit(response: str | None, phrase: str) -> bool | None:
        if not phrase or response is None:
            return None
        return phrase.casefold() in response.casefold()


class AnswerVariationWorker:
    """Run queued experiments serially using the configured provider."""

    def __init__(self, store: AnswerVariationStore, provider_config: dict[str, Any]):
        self.store = store
        self.provider_config = dict(provider_config)
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._work, name="answer-variation-worker", daemon=True)
        self._thread.start()

    def start(
        self,
        question: str,
        groups: list[dict[str, Any]],
        model: str | None = None,
        phrase: str = "",
    ) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("请输入问题")
        if not isinstance(groups, list) or not 2 <= len(groups) <= 3:
            raise ValueError("请选择两个或三个不同的温度")
        normalized_groups = []
        temperatures = set()
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError("每组温度都需要设置温度值和重复次数")
            temperature = group.get("temperature")
            repetitions = group.get("repetitions")
            if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(temperature):
                raise ValueError("温度必须是有效数字")
            if isinstance(repetitions, bool) or not isinstance(repetitions, int) or not 1 <= repetitions <= 20:
                raise ValueError("每个温度的重复次数必须在 1 到 20 次之间")
            value = float(temperature)
            if value in temperatures:
                raise ValueError("每组温度必须不同")
            temperatures.add(value)
            normalized_groups.append({"temperature": value, "repetitions": repetitions})
        if not isinstance(phrase, str):
            raise ValueError("希望出现的短语必须是文本")
        selected_model = model.strip() if isinstance(model, str) and model.strip() else Provider(self.provider_config).model
        provider_name = self.provider_config.get("type", "openai-compatible")
        experiment = self.store.create(
            question.strip(), normalized_groups, selected_model, str(provider_name), phrase.strip()
        )
        self._queue.put({"id": experiment["id"], "model": selected_model, "question": question.strip()})
        return experiment

    def _work(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task is None:
                    return
                self._run(task)
            finally:
                self._queue.task_done()

    def _run(self, task: dict[str, Any]) -> None:
        experiment_id = task["id"]
        experiment = self.store.get(experiment_id)
        if experiment is None:
            return
        self.store.set_status(experiment_id, "running")
        provider_config = self.provider_config | {"model": task["model"]}
        had_errors = False
        for group_index, group in enumerate(experiment["groups"]):
            provider = Provider(provider_config | {"temperature": group["temperature"]})
            for answer_index, _ in enumerate(group["answers"]):
                self.store.set_answer_status(experiment_id, group_index, answer_index, "running")
                try:
                    response, latency_ms, _usage = provider.generate_messages([
                        {"role": "user", "content": task["question"]}
                    ])
                    error = None
                except ProviderError as provider_error:
                    response = None
                    latency_ms = None
                    error = self._user_error(str(provider_error))
                    had_errors = True
                self.store.save_answer(
                    experiment_id, group_index, answer_index, response, latency_ms, error
                )
        self.store.set_status(experiment_id, "completed_with_errors" if had_errors else "completed")

    @staticmethod
    def _user_error(message: str) -> str:
        lowered = message.casefold()
        temperature_issue = "temperature" in lowered and any(
            phrase in lowered
            for phrase in ("unsupported", "not support", "does not support", "unknown", "unrecognized", "invalid")
        )
        if temperature_issue:
            return "模型或服务提供方不支持温度参数，请改用支持温度设置的模型。"
        return message


def export_json(experiment: dict[str, Any]) -> str:
    return json.dumps(experiment, ensure_ascii=False, indent=2)


def export_csv(experiment: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=(
            "experiment_id", "model", "provider", "question", "phrase", "temperature", "repetition",
            "status", "response", "latency_ms", "output_length", "phrase_hit", "error",
        ),
    )
    writer.writeheader()
    for group in experiment.get("groups", []):
        for answer in group.get("answers", []):
            writer.writerow({
                "experiment_id": experiment.get("id"),
                "model": experiment.get("model"),
                "provider": experiment.get("provider"),
                "question": experiment.get("question"),
                "phrase": experiment.get("phrase"),
                "temperature": group.get("temperature"),
                "repetition": answer.get("repetition"),
                "status": answer.get("status"),
                "response": answer.get("response"),
                "latency_ms": answer.get("latency_ms"),
                "output_length": answer.get("output_length"),
                "phrase_hit": answer.get("phrase_hit"),
                "error": answer.get("error"),
            })
    return output.getvalue()

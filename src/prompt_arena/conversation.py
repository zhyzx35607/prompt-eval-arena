"""Load and run ordered, multi-turn conversation scenarios."""

import json
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .providers import Provider, ProviderError
from .scoring import score_response


def _validate_scenario(scenario: Any, label: str = "scenario") -> dict[str, Any]:
    if not isinstance(scenario, dict):
        raise TypeError(f"{label} must be a YAML mapping")
    for key in ("id", "title", "system_prompt"):
        if not isinstance(scenario.get(key), str) or not scenario[key].strip():
            raise ValueError(f"{label} needs a nonempty string {key}")
    turns = scenario.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError(f"{label} needs at least one turn")

    seen_ids = set()
    for index, turn in enumerate(turns, 1):
        where = f"{label} turn {index}"
        if not isinstance(turn, dict):
            raise TypeError(f"{where} must be a mapping")
        for key in ("id", "user"):
            if not isinstance(turn.get(key), str) or not turn[key].strip():
                raise ValueError(f"{where} needs a nonempty string {key}")
        if turn["id"] in seen_ids:
            raise ValueError(f"{label} has duplicate turn id {turn['id']!r}")
        checks = turn.get("checks")
        if not isinstance(checks, list) or not checks:
            raise ValueError(f"{where} needs at least one check")
        try:
            score_response("", checks)
        except (ValueError, KeyError, TypeError, AttributeError, re.error) as error:
            raise ValueError(f"{where} has an invalid check: {error}") from None
        seen_ids.add(turn["id"])
    return scenario


def load_scenario(path: Path) -> dict[str, Any]:
    """Read one YAML scenario and validate its ordered user turns and scoring checks."""
    try:
        with Path(path).open(encoding="utf-8") as source:
            scenario = yaml.safe_load(source)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML at {path}: {error}") from None
    return _validate_scenario(scenario, str(path))


class ConversationRunner:
    def __init__(self, config: dict[str, Any], storage_dir: Path):
        self.config = config
        self.storage_dir = storage_dir
        self.provider = Provider(config.get("provider", {}))
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    def list_conversations(self) -> list[dict[str, Any]]:
        summaries = []
        for path in self.storage_dir.glob("*.json"):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                if result.get("type") != "conversation":
                    continue
                scenario = result.get("scenario", {})
                summaries.append({
                    "id": result["id"], "created_at": result["created_at"],
                    "scenario_id": scenario.get("id"), "scenario_title": scenario.get("title", "Conversation"),
                    "turn_count": result.get("turn_count", 0), "model": result.get("model"),
                    "variant_names": [variant["name"] for variant in result.get("variants", [])],
                    "leaderboard": result.get("leaderboard", []),
                })
            except (OSError, AttributeError, KeyError, TypeError, json.JSONDecodeError):
                continue
        return sorted(summaries, key=lambda item: item["created_at"], reverse=True)

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-f0-9-]{36}", conversation_id):
            return None
        path = self.storage_dir / f"{conversation_id}.json"
        if not path.is_file():
            return None
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) and result.get("type") == "conversation" else None

    def run(
        self,
        scenario: dict[str, Any],
        variants: list[dict[str, str]],
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        scenario = _validate_scenario(scenario)
        if not isinstance(variants, list) or not variants:
            raise ValueError("Add at least one prompt variant")
        for variant in variants:
            if not isinstance(variant, dict) or any(
                not isinstance(variant.get(key), str) or not variant[key].strip()
                for key in ("name", "system_prompt")
            ):
                raise ValueError("Each prompt variant needs a name and system prompt")
            if variant.get("model") is not None and (not isinstance(variant["model"], str) or not variant["model"].strip()):
                raise ValueError("A model override must be a nonempty string")
        if len({variant["name"].strip() for variant in variants}) != len(variants):
            raise ValueError("Give each prompt variant a different name")

        variants_result = []
        total_turns = len(scenario["turns"])
        for variant_index, variant in enumerate(variants, 1):
            history = [{"role": "system", "content": variant["system_prompt"]}]
            turns_result = []
            stopped = False
            for turn_index, turn in enumerate(scenario["turns"], 1):
                row = {"turn_id": turn["id"], "user": turn["user"], "response": "", "checks": [],
                       "passed": False, "latency_ms": None,
                       "messages": [],
                       "token_usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}}
                if stopped:
                    row["error"] = "Skipped because an earlier turn failed"
                    turns_result.append(row)
                    continue

                if progress:
                    progress({"status": "started", "variant": variant["name"], "variant_index": variant_index,
                              "variant_count": len(variants), "turn_id": turn["id"], "turn_index": turn_index,
                              "turn_count": total_turns})
                history.append({"role": "user", "content": turn["user"]})
                row["messages"] = [message.copy() for message in history]
                try:
                    response, latency_ms, token_usage = self.provider.generate_messages(history, variant.get("model"))
                except ProviderError as error:
                    row["error"] = str(error)
                    stopped = True
                    if progress:
                        progress({"status": "error", "variant": variant["name"], "variant_index": variant_index,
                                  "variant_count": len(variants), "turn_id": turn["id"], "turn_index": turn_index,
                                  "turn_count": total_turns, "error": str(error)})
                else:
                    checks = score_response(response, turn["checks"])
                    row.update({"response": response, "checks": checks, "passed": all(check["passed"] for check in checks),
                                "latency_ms": round(latency_ms, 1), "token_usage": token_usage})
                    history.append({"role": "assistant", "content": response})
                    if progress:
                        progress({"status": "completed", "variant": variant["name"], "variant_index": variant_index,
                                  "variant_count": len(variants), "turn_id": turn["id"], "turn_index": turn_index,
                                  "turn_count": total_turns})
                turns_result.append(row)

            completed = [turn for turn in turns_result if turn["latency_ms"] is not None]
            passed_turns = sum(turn["passed"] for turn in turns_result)
            all_checks = [check for turn in turns_result for check in turn["checks"]]
            token_usage = {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                measurements = [turn["token_usage"][key] for turn in completed if turn["token_usage"][key] is not None]
                token_usage[key] = sum(measurements) if measurements else None
            token_usage["measured_turns"] = sum(turn["token_usage"]["total_tokens"] is not None for turn in completed)
            variants_result.append({
                "name": variant["name"], "system_prompt": variant["system_prompt"],
                "model": variant.get("model") or self.provider.model, "turns": turns_result,
                "passed": passed_turns == total_turns, "passed_turns": passed_turns, "turn_count": total_turns,
                "pass_rate": round(passed_turns / total_turns, 4),
                "check_pass_rate": round(sum(check["passed"] for check in all_checks) / sum(len(turn["checks"]) for turn in scenario["turns"]), 4),
                "avg_latency_ms": round(sum(turn["latency_ms"] for turn in completed) / len(completed), 1) if completed else None,
                "token_usage": token_usage,
            })

        leaderboard = sorted(
            ({key: variant[key] for key in ("name", "model", "passed_turns", "turn_count", "pass_rate", "check_pass_rate", "avg_latency_ms", "token_usage")} for variant in variants_result),
            key=lambda item: (-item["pass_rate"], item["avg_latency_ms"] if item["avg_latency_ms"] is not None else float("inf")),
        )
        evaluation = {
            "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "type": "conversation",
            "provider": self.provider.kind, "model": self.provider.model, "temperature": self.provider.temperature,
            "scenario": scenario, "turn_count": total_turns, "leaderboard": leaderboard, "variants": variants_result,
        }
        path = self.storage_dir / f"{evaluation['id']}.json"
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)
        return evaluation

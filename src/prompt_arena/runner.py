"""Loads cases, runs real model calls, and stores inspectable evaluation results."""

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from prompt_eval_arena.regression_baselines import BaselineStore, compare_evaluations
from prompt_eval_arena.vision_cases import supports_vision, user_message, validate_image

from .providers import Provider, ProviderError
from .scoring import score_response
from .templates import render_template


def build_case_prompt(case: dict[str, Any], rendered_prompt: str) -> str:
    """Add the image-case question when it is not already in the rendered prompt."""
    question = case.get("input", {}).get("text") if isinstance(case.get("input"), dict) else None
    if case.get("image") and isinstance(question, str) and question and question not in rendered_prompt:
        return f"{rendered_prompt}\n\n问题：{question}"
    return rendered_prompt


def build_case_messages(config: dict[str, Any], case: dict[str, Any], rendered_prompt: str) -> list[dict[str, Any]]:
    """Build the API messages for a rendered case prompt using the selected provider format."""
    message_prompt = build_case_prompt(case, rendered_prompt)
    provider_config = config.get("provider", config)
    provider_kind = str(provider_config.get("type", "openai-compatible")).lower().replace("_", "-")
    return [user_message(message_prompt, case.get("image"), provider_kind)]


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    seen = set()
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}: {error.msg}") from None
            if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
                raise ValueError(f"Each case at {path}:{line_number} needs a nonempty string id")
            if case["id"] in seen:
                raise ValueError(f"Duplicate case id {case['id']!r} at {path}:{line_number}")
            if case.get("case_type") == "multiturn":
                from prompt_eval_arena.multiturn_cases import validate_case

                try:
                    validate_case(case)
                except (ValueError, TypeError) as error:
                    raise ValueError(f"Invalid multi-turn case at {path}:{line_number}: {error}") from None
                seen.add(case["id"])
                cases.append(case)
                continue
            if "tags" in case and (not isinstance(case["tags"], list) or any(not isinstance(tag, str) or not tag.strip() for tag in case["tags"])):
                raise ValueError(f"Case {case['id']!r} tags must be a list of nonempty strings")
            if not isinstance(case.get("checks"), list) or not case["checks"]:
                raise ValueError(f"Case {case['id']!r} needs at least one check")
            validate_image(case.get("image"))
            try:
                score_response("", case["checks"])
            except (ValueError, KeyError, TypeError, AttributeError, re.error) as error:
                raise ValueError(f"Case {case['id']!r} has an invalid check: {error}") from None
            seen.add(case["id"])
            cases.append(case)
    return cases


class EvaluationRunner:
    def __init__(self, config: dict[str, Any], cases: list[dict[str, Any]], storage_dir: Path):
        self.config = config
        self.cases = cases
        self.storage_dir = storage_dir
        self.provider = Provider(config["provider"])
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.baselines = BaselineStore(self.storage_dir)

    def list_baselines(self, include_archived: bool = True) -> list[dict[str, Any]]:
        return self.baselines.list(include_archived)

    def get_baseline(self, baseline_id_or_name: str) -> dict[str, Any] | None:
        return self.baselines.get(baseline_id_or_name)

    def create_baseline(self, name: str, evaluation_id: str, variant_name: str) -> dict[str, Any]:
        evaluation = self.get_evaluation(evaluation_id)
        if evaluation is None:
            raise ValueError(f"Evaluation not found: {evaluation_id}")
        return self.baselines.create(name, evaluation, variant_name, self.cases)

    def archive_baseline(self, baseline_id_or_name: str) -> dict[str, Any]:
        return self.baselines.archive(baseline_id_or_name)

    def rerun_baseline(self, baseline_id_or_name: str, variant: dict[str, str], model: str | None = None) -> dict[str, Any]:
        baseline = self.baselines.get(baseline_id_or_name)
        if baseline is None:
            raise ValueError(f"Baseline not found: {baseline_id_or_name}")
        source_variant = baseline.get("evaluation", {}).get("variants", [{}])[0]
        selected_model = model or source_variant.get("model") or baseline.get("model")
        rerun_variant = dict(variant) | {"model": selected_model}
        return self.run([rerun_variant], case_snapshots=baseline["cases"], model=selected_model,
                        baseline_id=baseline["id"], baseline_name=baseline["name"])

    def compare_baseline(self, baseline_id_or_name: str, evaluation_id: str,
                         candidate_variant_name: str | None = None) -> dict[str, Any]:
        baseline = self.baselines.get(baseline_id_or_name)
        if baseline is None:
            raise ValueError(f"Baseline not found: {baseline_id_or_name}")
        candidate = self.get_evaluation(evaluation_id)
        if candidate is None:
            raise ValueError(f"Evaluation not found: {evaluation_id}")
        summary = compare_evaluations(
            baseline["evaluation"], candidate,
            baseline["source_variant_name"], candidate_variant_name,
        )
        summary["baseline"].update({"baseline_id": baseline["id"], "name": baseline["name"]})
        return summary

    def save_case(self, case: dict[str, Any]) -> dict[str, Any]:
        """Persist an added or edited case and refresh the live dataset."""
        from .dataset import upsert_case

        saved = upsert_case(self.config["cases_path"], case)
        self.cases = load_cases(self.config["cases_path"])
        return saved

    def add_case(self, case: dict[str, Any]) -> dict[str, Any]:
        """Append a new case without allowing an id collision to replace one."""
        from .dataset import add_case

        saved = add_case(self.config["cases_path"], case)
        self.cases = load_cases(self.config["cases_path"])
        return saved

    def select_cases(self, case_ids: list[str] | None = None, tags: list[str] | None = None,
                     tag_match: str = "any") -> list[dict[str, Any]]:
        """Apply the same id and tag filters used by the browser and CLI."""
        if case_ids is not None and (not isinstance(case_ids, list) or any(not isinstance(item, str) for item in case_ids)):
            raise ValueError("case_ids must be a list of case ids")
        if tags is not None and (not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags)):
            raise ValueError("tags must be a list of nonempty tag names")
        if tag_match not in {"any", "all"}:
            raise ValueError("tag_match must be 'any' or 'all'")

        wanted_ids = set(case_ids) if case_ids is not None else None
        wanted_tags = {tag.strip() for tag in tags} if tags else None
        single_turn_cases = [case for case in self.cases if case.get("case_type") != "multiturn"]
        known_ids = {case["id"] for case in single_turn_cases}
        if wanted_ids is not None:
            unknown = wanted_ids - known_ids
            if unknown:
                raise ValueError(f"Unknown case ids: {', '.join(sorted(unknown))}")
        known_tags = {tag for case in single_turn_cases for tag in case.get("tags", [])}
        if wanted_tags is not None:
            unknown_tags = wanted_tags - known_tags
            if unknown_tags:
                raise ValueError(f"Unknown tags: {', '.join(sorted(unknown_tags))}")

        selected = []
        for case in single_turn_cases:
            if wanted_ids is not None and case["id"] not in wanted_ids:
                continue
            if wanted_tags is not None:
                case_tags = set(case.get("tags", []))
                matches_tags = bool(wanted_tags.intersection(case_tags)) if tag_match == "any" else wanted_tags.issubset(case_tags)
                if not matches_tags:
                    continue
            selected.append(case)
        return selected

    def list_evaluations(self) -> list[dict[str, Any]]:
        summaries = []
        for path in self.storage_dir.glob("*.json"):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                summaries.append({key: result[key] for key in ("id", "created_at", "case_count", "leaderboard")})
            except (OSError, KeyError, json.JSONDecodeError):
                continue
        return sorted(summaries, key=lambda item: item["created_at"], reverse=True)

    def list_saved_evaluations(self) -> list[dict[str, Any]]:
        """Return complete saved runs for the budget picker and browser."""
        evaluations = []
        for path in self.storage_dir.glob("*.json"):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(result, dict) and isinstance(result.get("variants"), list):
                    evaluations.append(result)
            except (OSError, json.JSONDecodeError):
                continue
        return sorted(evaluations, key=lambda item: item.get("created_at", ""), reverse=True)

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-f0-9-]{36}", evaluation_id):
            return None
        path = self.storage_dir / f"{evaluation_id}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def run(self, variants: list[dict[str, str]], case_ids: list[str] | None = None,
            tags: list[str] | None = None, tag_match: str = "any", *,
            case_snapshots: list[dict[str, Any]] | None = None, model: str | None = None,
            baseline_id: str | None = None, baseline_name: str | None = None,
            dataset_id: str | None = None, provider_settings: dict[str, Any] | None = None,
            rerun_source: dict[str, Any] | None = None,
            persist: bool = True) -> dict[str, Any]:
        if not isinstance(variants, list) or not variants:
            raise ValueError("Add at least one prompt variant")
        if any(not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip()
                                               for key in ("name", "template")) for item in variants):
            raise ValueError("Each prompt variant needs a name and template")
        if any(item.get("model") is not None and not isinstance(item.get("model"), str) for item in variants):
            raise ValueError("模型名称必须是文本")
        if len({item["name"].strip() for item in variants}) != len(variants):
            raise ValueError("Give each prompt variant a different name")
        if case_snapshots is None:
            cases = self.select_cases(case_ids, tags, tag_match)
        else:
            if case_ids is not None or tags is not None:
                raise ValueError("Use saved case snapshots or case filters, not both")
            if not isinstance(case_snapshots, list) or any(
                not isinstance(case, dict) or not isinstance(case.get("id"), str)
                or not isinstance(case.get("checks"), list) or not case["checks"]
                for case in case_snapshots
            ):
                raise ValueError("Baseline does not contain valid case definitions")
            cases = case_snapshots
        if any(case.get("case_type") == "multiturn" for case in cases):
            raise ValueError("Multi-turn cases must be run from the multi-turn evaluation workspace")
        if not cases:
            raise ValueError("Select at least one case")
        for case in cases:
            validate_image(case.get("image"))

        settings = dict(provider_settings or {})
        if model:
            settings["model"] = model
        provider_config = self.config["provider"] | settings
        providers = []
        for variant in variants:
            variant_model = variant.get("model")
            variant_model = variant_model.strip() if isinstance(variant_model, str) else ""
            variant_model = variant_model or provider_config.get("model")
            selected_config = (
                provider_config
                if variant_model is None
                else provider_config | {"model": variant_model}
            )
            if any(case.get("image") for case in cases) and not supports_vision(provider_config, variant_model):
                raise ValueError(f"模型“{variant_model}”不支持图片输入，请改选视觉模型后再启动评测。")
            providers.append(Provider(selected_config) if variant_model != provider_config.get("model") or settings else self.provider)

        # Resolve every placeholder before spending time or tokens on generation.
        prompts = [[render_template(variant["template"], case) for case in cases] for variant in variants]
        results = []
        for variant, rendered, provider in zip(variants, prompts, providers):
            selected_model = provider.model
            rows = []
            for case, prompt in zip(cases, rendered):
                message_prompt = build_case_prompt(case, prompt)
                row = {"case_id": case["id"], "input": case.get("input"), "expected": case.get("expected"),
                       "tags": list(case.get("tags", [])), "case": case, "prompt": message_prompt,
                       "model": selected_model}
                try:
                    response, latency_ms, usage = provider.generate_messages(
                        build_case_messages({"type": provider.kind}, case, prompt)
                    )
                except ProviderError as error:
                    rows.append(row | {"response": "", "latency_ms": None, "input_tokens": None, "output_tokens": None,
                                       "checks": [], "passed": False, "error": str(error)})
                    continue
                checks = score_response(response, case["checks"])
                rows.append(row | {"response": response, "latency_ms": round(latency_ms, 1),
                                   "input_tokens": usage["prompt_tokens"], "output_tokens": usage["completion_tokens"], "checks": checks,
                                   "passed": all(check["passed"] for check in checks)})
            successful = [row for row in rows if row["latency_ms"] is not None]
            passing = sum(row["passed"] for row in rows)
            all_checks = [check for row in rows for check in row["checks"]]
            results.append({
                "name": variant["name"], "template": variant["template"], "model": selected_model,
                "generation_settings": {"provider": provider.kind, "model": selected_model,
                                        "temperature": provider.temperature}, "rows": rows,
                "passed_cases": passing, "case_count": len(rows), "pass_rate": round(passing / len(rows), 4),
                "check_pass_rate": round(sum(c["passed"] for c in all_checks) / sum(len(case["checks"]) for case in cases), 4),
                "avg_latency_ms": round(sum(row["latency_ms"] for row in successful) / len(successful), 1) if successful else None,
            })
        leaderboard = sorted(
            ({key: variant[key] for key in ("name", "model", "passed_cases", "case_count", "pass_rate", "check_pass_rate", "avg_latency_ms")} for variant in results),
            key=lambda item: (-item["pass_rate"], item["avg_latency_ms"] if item["avg_latency_ms"] is not None else float("inf")),
        )
        default_provider = providers[0]
        evaluation = {"id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "model": default_provider.model,
                      "models": list(dict.fromkeys(item["model"] for item in results)),
                      "provider": default_provider.kind, "temperature": default_provider.temperature,
                      "generation_settings": {"provider": default_provider.kind, "model": default_provider.model,
                                              "temperature": default_provider.temperature},
                      "case_count": len(cases), "selected_case_ids": [case["id"] for case in cases],
                      "selected_tags": sorted({tag.strip() for tag in tags}) if tags else [], "tag_match": tag_match,
                      "score_metric": "case_pass_rate", "score_scale": "0_to_1",
                      "leaderboard": leaderboard, "variants": results}
        if baseline_id:
            evaluation["baseline_id"] = baseline_id
            evaluation["baseline_name"] = baseline_name
        if dataset_id:
            evaluation["dataset_id"] = dataset_id
        if rerun_source:
            evaluation["rerun_source"] = rerun_source
        if persist:
            path = self.storage_dir / f"{evaluation['id']}.json"
            pending = path.with_suffix(".tmp")
            pending.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(path)
        return evaluation


class ConversationRunner:
    """Run shared user turns against independent prompt histories and save transcripts."""

    def __init__(self, config: dict[str, Any], storage_dir: Path):
        self.config = config
        self.storage_dir = storage_dir
        self.provider = Provider(config["provider"])
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    def list_runs(self) -> list[dict[str, Any]]:
        summaries = []
        for path in self.storage_dir.glob("*.json"):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                if result.get("type") != "conversation_run":
                    continue
                summaries.append({key: result[key] for key in (
                    "id", "created_at", "model", "candidate_count", "turn_count", "leaderboard", "dataset", "judge_model"
                )})
            except (OSError, KeyError, json.JSONDecodeError):
                continue
        return sorted(summaries, key=lambda item: item["created_at"], reverse=True)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-f0-9-]{36}", run_id):
            return None
        path = self.storage_dir / f"{run_id}.json"
        if not path.is_file():
            return None
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if result.get("type") == "conversation_run" else None

    def run(self, spec: dict[str, Any], judge: bool = False, judge_model: str | None = None) -> dict[str, Any]:
        if not isinstance(spec, dict):
            raise TypeError("Conversation must be a JSON object")
        turns = spec.get("turns")
        candidates = spec.get("candidates")
        if not isinstance(turns, list) or not turns:
            raise ValueError("Add at least one user turn")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Add at least one candidate prompt")

        shared_system_prompt = spec.get("system_prompt")
        if shared_system_prompt is not None and (
            not isinstance(shared_system_prompt, str) or not shared_system_prompt.strip()
        ):
            raise ValueError("Shared system_prompt must be a nonempty string")
        for index, turn in enumerate(turns, 1):
            if not isinstance(turn, dict) or not isinstance(turn.get("user"), str) or not turn["user"].strip():
                raise ValueError(f"Turn {index} needs a nonempty user message")
            checks = turn.get("checks", [])
            if not isinstance(checks, list):
                raise ValueError(f"Turn {index} checks must be a list")
            try:
                if checks:
                    score_response("", checks)
            except (ValueError, KeyError, TypeError, AttributeError, re.error) as error:
                raise ValueError(f"Turn {index} has an invalid check: {error}") from None

        if any(not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip()
               for item in candidates):
            raise ValueError("Each candidate needs a name")
        normalized_candidates = []
        for candidate in candidates:
            system_prompt = candidate.get("system_prompt", shared_system_prompt)
            if not isinstance(system_prompt, str) or not system_prompt.strip():
                raise ValueError("Each candidate needs a system prompt")
            normalized_candidates.append(candidate | {"system_prompt": system_prompt})
        candidates = normalized_candidates
        if any(item.get("model") not in (None, "") and
               (not isinstance(item["model"], str) or not item["model"].strip()) for item in candidates):
            raise ValueError("A candidate model must be a nonempty string")
        if len({item["name"].strip() for item in candidates}) != len(candidates):
            raise ValueError("Give each candidate a different name")
        if judge_model is not None and (not isinstance(judge_model, str) or not judge_model.strip()):
            raise ValueError("A judge model must be a nonempty string")

        # Copy the shared script so callers cannot change the stored record while requests run.
        shared_turns = [
            {"id": turn.get("id", f"turn-{index}"), "user": turn["user"],
             "checks": turn.get("checks", []), **({"rubric": turn["rubric"]} if "rubric" in turn else {})}
            for index, turn in enumerate(turns, 1)
        ]
        results = []
        for candidate in candidates:
            history = [{"role": "system", "content": candidate["system_prompt"]}]
            rows = []
            failed_request = False
            selected_model = candidate.get("model") or self.provider.model
            for index, turn in enumerate(shared_turns, 1):
                history.append({"role": "user", "content": turn["user"]})
                error = None
                latency_ms = None
                token_usage = {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
                if failed_request:
                    error = "Skipped because an earlier model request failed"
                    response = ""
                else:
                    try:
                        generated = self.provider.generate_messages(history, candidate.get("model"))
                        response, latency_ms = generated[:2]
                        if len(generated) > 2 and isinstance(generated[2], dict):
                            token_usage.update({key: generated[2].get(key) for key in token_usage})
                    except ProviderError as failure:
                        error = str(failure)
                        response = ""
                        failed_request = True
                checks = score_response(response, turn["checks"]) if turn["checks"] else []
                if not error:
                    history.append({"role": "assistant", "content": response})
                judge_result = None
                if judge:
                    if error:
                        judge_result = {"error": "No assistant response to judge"}
                    else:
                        judge_result = self._judge_turn(
                            rubric=turn.get("rubric") or spec.get("judge_rubric") or
                            "Follow the user's instructions and correctly retain relevant facts from earlier turns.",
                            context=history[:-1], user=turn["user"], response=response, model=judge_model,
                        )
                passed = False if error else (all(check["passed"] for check in checks) if checks else None)
                row = {
                    "turn_number": index,
                    **({"turn_id": turn["id"]} if turn.get("id") else {}),
                    "user": turn["user"],
                    "response": response,
                    "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
                    "token_usage": token_usage,
                    "checks": checks,
                    "passed": passed,
                    "history": [dict(message) for message in history],
                    **({"error": error} if error else {}),
                }
                if judge_result is not None:
                    row["judge"] = judge_result
                rows.append(row)
            passed_turns = sum(row["passed"] is True for row in rows)
            automatic_turn_count = sum(bool(turn["checks"]) for turn in shared_turns)
            successful = [row for row in rows if row["latency_ms"] is not None]
            measured_usage = [row["token_usage"] for row in successful if row["token_usage"]["total_tokens"] is not None]
            total_usage = {
                key: sum(item[key] for item in measured_usage) if measured_usage and all(item[key] is not None for item in measured_usage) else None
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
            total_usage["measured_turns"] = len(measured_usage)
            result = {
                "name": candidate["name"],
                "system_prompt": candidate["system_prompt"],
                "model": selected_model,
                "turns": rows,
                "passed_turns": passed_turns,
                "turn_count": len(rows),
                "pass_rate": round(passed_turns / automatic_turn_count, 4) if automatic_turn_count else None,
                "passed": passed_turns == len(rows) if automatic_turn_count == len(rows) else None,
                "final_passed": rows[-1]["passed"],
                "avg_latency_ms": round(sum(row["latency_ms"] for row in successful) / len(successful), 1) if successful else None,
                "token_usage": total_usage,
            }
            judged = [row["judge"] for row in rows if row.get("judge") and isinstance(row["judge"].get("passed"), bool)]
            if judge:
                result["judge_passed_turns"] = sum(item["passed"] is True for item in judged)
                result["judged_turns"] = len(judged)
                result["judge_pass_rate"] = round(result["judge_passed_turns"] / len(judged), 4) if judged else None
            results.append(result)
        leaderboard = sorted(
            ({key: candidate[key] for key in ("name", "model", "passed_turns", "turn_count", "pass_rate", "passed", "final_passed", "avg_latency_ms", "token_usage")}
             | ({key: candidate[key] for key in ("judge_passed_turns", "judged_turns", "judge_pass_rate")} if judge else {})
             for candidate in results),
            key=lambda item: (-item["pass_rate"] if item["pass_rate"] is not None else float("inf"),
                              item["avg_latency_ms"] if item["avg_latency_ms"] is not None else float("inf")),
        )
        conversation_run = {
            "id": str(uuid.uuid4()),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "type": "conversation_run",
            "model": self.provider.model,
            "provider": self.provider.kind,
            "temperature": self.provider.temperature,
            "dataset": {"id": spec.get("id"), "title": spec.get("title")},
            "judge_model": (judge_model or self.provider.model) if judge else None,
            "turn_count": len(shared_turns),
            "candidate_count": len(results),
            "turns": shared_turns,
            "leaderboard": leaderboard,
            "candidates": results,
        }
        path = self.storage_dir / f"{conversation_run['id']}.json"
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(conversation_run, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)
        return conversation_run

    def _judge_turn(self, rubric: str, context: list[dict[str, str]], user: str, response: str,
                    model: str | None) -> dict[str, Any]:
        """Return an optional rubric result without changing the candidate's conversation history."""
        selected_model = model or self.provider.model
        instruction = (
            "Assess whether the assistant response satisfies the rubric in the supplied conversation. "
            'Return only JSON with a boolean "passed", an integer "score" from 0 to 5, '
            'and a short string "reason".'
        )
        payload = {"rubric": rubric, "prior_messages": context, "user_request": user, "assistant_response": response}
        try:
            generated = self.provider.generate_messages([
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ], model or self.provider.model)
        except ProviderError as failure:
            return {"error": str(failure)}
        content = generated[0]
        try:
            outcome = json.loads(content)
        except json.JSONDecodeError:
            outcome = None
        if not isinstance(outcome, dict) or not isinstance(outcome.get("passed"), bool):
            return {"error": "Judge response was not valid rubric JSON"}
        score = outcome.get("score")
        if type(score) is not int or not 0 <= score <= 5:
            score = 5 if outcome["passed"] else 0
        return {"passed": outcome["passed"], "score": score,
                "reason": str(outcome.get("reason", "")), "model": selected_model}

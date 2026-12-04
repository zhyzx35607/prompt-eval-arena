"""HTTP interface and browser app for Prompt Arena."""

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from typing import Any

from prompt_eval_arena.blind_judging.store import BlindJudgingStore, render_blind_report
from prompt_eval_arena.regression_baselines import render_json as render_baseline_json, render_markdown as render_baseline_markdown

from .dataset import clone_result_case
from .runner import ConversationRunner, EvaluationRunner, load_cases
from .templates import load_templates


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        import os
        import re
        return re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}",
            lambda match: os.environ.get(match.group(1)) or match.group(2) or "",
            value,
        )
    if isinstance(value, list):
        return [_expand(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item) for key, item in value.items()}
    return value


def load_config(config_path: Path) -> tuple[dict[str, Any], Path]:
    import yaml
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config = _expand(raw)
    root = Path.cwd()

    def resolve(setting: str, default: str) -> Path:
        path = Path(config.get(setting, default)).expanduser()
        return path.resolve() if path.is_absolute() else (root / path).resolve()

    config["cases_path"] = resolve("cases", "examples/cases/extraction.jsonl")
    config["templates_path"] = resolve("templates_dir", "examples/templates")
    config["storage_path"] = resolve("storage_dir", ".prompt-arena/results")
    config.setdefault("provider", {})
    return config, config_path.resolve()


def export_report(evaluation: dict[str, Any]) -> str:
    escape = html.escape

    def latency(value: float | None) -> str:
        return f"{value} ms" if value is not None else "Not measured"

    leaderboard = "".join(
        f"<tr><td>{escape(item['name'])}</td><td>{item['passed_cases']}/{item['case_count']} ({item['pass_rate']:.0%})</td>"
        f"<td>{latency(item['avg_latency_ms'])}</td></tr>"
        for item in evaluation["leaderboard"]
    )
    templates = "".join(
        f"<details><summary>{escape(variant['name'])} — prompt template</summary><pre>{escape(variant['template'])}</pre></details>"
        for variant in evaluation["variants"]
    )
    rows_by_variant = [{row["case_id"]: row for row in variant["rows"]} for variant in evaluation["variants"]]
    sections = []
    for case in evaluation["variants"][0]["rows"]:
        answers = []
        for variant, indexed in zip(evaluation["variants"], rows_by_variant):
            row = indexed[case["case_id"]]
            checks = "".join(
                f"<li class={'pass' if check['passed'] else 'fail'}>{'PASS' if check['passed'] else 'FAIL'} · "
                f"{escape(check['type'])}: {escape(check['detail'])}</li>" for check in row["checks"]
            )
            error = f"<p class='fail'>{escape(row['error'])}</p>" if row.get("error") else ""
            prompt = f"<details><summary>Rendered prompt</summary><pre>{escape(row['prompt'])}</pre></details>" if "prompt" in row else ""
            answers.append(f"<article><h3>{escape(variant['name'])} — {'PASS' if row['passed'] else 'FAIL'}</h3>"
                           f"<p>Latency: {latency(row['latency_ms'])}</p>{error}"
                           f"<h4>Actual response</h4><pre>{escape(row['response'])}</pre><ul>{checks}</ul>{prompt}</article>")
        sections.append(f"<section><h2>{escape(case['case_id'])}</h2><div class='comparison'>"
                        f"<div><h4>Input</h4><pre>{escape(json.dumps(case.get('input'), ensure_ascii=False, indent=2))}</pre></div>"
                        f"<div><h4>Expected reference</h4><pre>{escape(json.dumps(case.get('expected'), ensure_ascii=False, indent=2))}</pre></div></div>"
                        f"<div class='comparison'>{''.join(answers)}</div></section>")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            "<title>Prompt Arena results</title><style>body{font:16px/1.5 system-ui;max-width:1200px;margin:2rem auto;padding:0 1rem;color:#182230}"
            "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd3dc;padding:.6rem;text-align:left}"
            "article{border:1px solid #d8dee7;border-radius:8px;padding:1rem;min-width:0}section{margin:2rem 0}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f8;padding:.8rem;border-radius:6px}"
            ".comparison{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:1rem}"
            ".comparison>div{min-width:0}.pass{color:#087443}.fail{color:#b42318}li{margin:.3rem 0}summary{cursor:pointer}"
            "@media print{body{font-size:11px}article{break-inside:avoid}}</style></head>"
            f"<body><h1>Prompt Arena results</h1><p>Model: {escape(evaluation['model'])} · {escape(evaluation['created_at'])}</p>"
            "<p>Cases pass when every check passes. Latency is measured wall time for each completed model request.</p>"
            f"<h2>Leaderboard</h2><table><thead><tr><th>Prompt</th><th>Pass rate</th><th>Average latency</th></tr></thead><tbody>{leaderboard}</tbody></table>"
            f"<h2>Prompt templates</h2>{templates}{''.join(sections)}</body></html>")


def create_handler(config: dict[str, Any], runner: EvaluationRunner, conversation_runner: ConversationRunner | None = None):
    blind_judging = BlindJudgingStore(runner.storage_dir)
    conversations = conversation_runner or ConversationRunner(config, config["storage_path"] / "conversation_runs")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.log_date_time_string()} {format % args}")

        def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8", download: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path == "/api/config":
                provider = config["provider"]
                self._json(200, {"model": provider.get("model", ""), "provider": provider.get("type", "openai-compatible"),
                                 "case_count": len(runner.cases), "templates": load_templates(config["templates_path"])})
            elif path == "/api/cases":
                self._json(200, runner.cases)
            elif path == "/api/templates":
                self._json(200, load_templates(config["templates_path"]))
            elif path == "/api/evaluations":
                self._json(200, runner.list_evaluations())
            elif path == "/api/baselines":
                self._json(200, runner.list_baselines())
            elif path.startswith("/api/baselines/"):
                parts = path.strip("/").split("/")
                baseline_id = parts[2] if len(parts) > 2 else ""
                if len(parts) == 3:
                    baseline = runner.get_baseline(baseline_id)
                    self._json(200, baseline) if baseline else self._json(404, {"error": "Baseline not found"})
                elif len(parts) >= 5 and parts[3] == "compare":
                    candidate_id = parts[4]
                    try:
                        summary = runner.compare_baseline(baseline_id, candidate_id, parse_qs(parsed.query).get("variant", [None])[0])
                        if summary is None:
                            self._json(404, {"error": "Baseline or evaluation not found"})
                        elif len(parts) == 6 and parts[5] in {"export.md", "export.json"}:
                            if parts[5].endswith(".md"):
                                body, kind = render_baseline_markdown(summary).encode("utf-8"), "text/markdown; charset=utf-8"
                                filename = f"baseline-{baseline_id}-release.md"
                            else:
                                body, kind = render_baseline_json(summary).encode("utf-8"), "application/json; charset=utf-8"
                                filename = f"baseline-{baseline_id}-release.json"
                            self._send(200, body, kind, filename)
                        else:
                            self._json(200, summary)
                    except (ValueError, KeyError, TypeError) as error:
                        self._json(400, {"error": str(error)})
                else:
                    self._json(404, {"error": "Not found"})
            elif path.startswith("/api/evaluations/") and path.endswith("/blind-judging"):
                evaluation_id = path[len("/api/evaluations/"):-len("/blind-judging")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "Evaluation not found"})
                else:
                    variants = evaluation.get("variants", [])
                    case_counts: dict[str, int] = {}
                    if isinstance(variants, list) and len(variants) >= 2:
                        for variant in variants:
                            if not isinstance(variant, dict):
                                continue
                            for row in variant.get("rows", []):
                                if isinstance(row, dict) and isinstance(row.get("case_id"), str) and isinstance(row.get("response"), str) and not row.get("error"):
                                    case_counts[row["case_id"]] = case_counts.get(row["case_id"], 0) + 1
                    available = any(count >= 2 for count in case_counts.values())
                    self._json(200, {"available": available,
                                     "session": blind_judging.get_for_evaluation(evaluation_id)})
            elif path.startswith("/api/blind-judging/") and path.endswith("/votes.json"):
                session_id = path[len("/api/blind-judging/"):-len("/votes.json")].strip("/")
                try:
                    exported = blind_judging.export_votes(session_id)
                    self._send(200, json.dumps(exported, ensure_ascii=False, indent=2).encode("utf-8"),
                               "application/json; charset=utf-8", f"blind-judging-votes-{session_id}.json")
                except ValueError as error:
                    status = 404 if blind_judging.get(session_id) is None else 409
                    self._json(status, {"error": str(error)})
            elif path.startswith("/api/blind-judging/") and path.endswith("/report.html"):
                session_id = path[len("/api/blind-judging/"):-len("/report.html")].strip("/")
                session = blind_judging.get(session_id)
                if session is None:
                    self._json(404, {"error": "Judging session not found"})
                elif not session["revealed"]:
                    self._json(409, {"error": "Reveal the judging session before exporting its report"})
                else:
                    report = render_blind_report(session)
                    self._send(200, report.encode("utf-8"), "text/html; charset=utf-8",
                               f"blind-judging-{session_id}.html")
            elif path == "/api/conversation-runs":
                self._json(200, conversations.list_runs())
            elif path.startswith("/api/conversation-runs/") and path.endswith("/transcript.json"):
                run_id = path[len("/api/conversation-runs/"):-len("/transcript.json")].strip("/")
                result = conversations.get_run(run_id)
                if result is None:
                    self._json(404, {"error": "Conversation run not found"})
                else:
                    body = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    self._send(200, body, "application/json; charset=utf-8", f"conversation-{run_id}.json")
            elif path.startswith("/api/conversation-runs/"):
                result = conversations.get_run(path.rsplit("/", 1)[-1])
                self._json(200, result) if result else self._json(404, {"error": "Conversation run not found"})
            elif path == "/api/budget-picker":
                self._json(200, {"cases": runner.cases, "evaluations": runner.list_saved_evaluations()})
            elif path.startswith("/api/evaluations/") and path.endswith("/report.html"):
                evaluation_id = path[len("/api/evaluations/"):-len("/report.html")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "Evaluation not found"})
                else:
                    self._send(200, export_report(evaluation).encode("utf-8"), "text/html; charset=utf-8", f"prompt-arena-{evaluation_id}.html")
            elif path.startswith("/api/evaluations/"):
                evaluation = runner.get_evaluation(path.rsplit("/", 1)[-1])
                self._json(200, evaluation) if evaluation else self._json(404, {"error": "Evaluation not found"})
            elif path == "/" or path.startswith("/"):
                asset = path.lstrip("/")
                if not asset:
                    asset = "index.html"
                static = Path(__file__).parent / "static"
                target = (static / asset).resolve()
                if static.resolve() not in target.parents and target != static.resolve():
                    self._json(404, {"error": "Not found"})
                elif target.is_file():
                    kind = "text/html; charset=utf-8" if target.suffix == ".html" else "text/plain; charset=utf-8"
                    if target.suffix == ".css": kind = "text/css; charset=utf-8"
                    if target.suffix == ".js": kind = "text/javascript; charset=utf-8"
                    self._send(200, target.read_bytes(), kind)
                else:
                    self._json(404, {"error": "Not found"})
            else:
                self._json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = unquote(urlparse(self.path).path)
            if path == "/api/conversation-runs":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    self._json(201, conversations.run(payload))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/blind-judging":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    evaluation_id = payload.get("evaluation_id") if isinstance(payload, dict) else None
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("Choose a saved evaluation")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    self._json(200, blind_judging.get_or_create(evaluation))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-judging/") and path.endswith("/votes"):
                session_id = path[len("/api/blind-judging/"):-len("/votes")].strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Vote must be a JSON object")
                    session = blind_judging.vote(session_id, payload.get("comparison_id"),
                                                 payload.get("criterion"), payload.get("choice"))
                    self._json(200, session)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-judging/") and path.endswith("/reveal"):
                session_id = path[len("/api/blind-judging/"):-len("/reveal")].strip("/")
                try:
                    self._json(200, blind_judging.reveal(session_id))
                except ValueError as error:
                    self._json(404, {"error": str(error)})
                return
            if path == "/api/cases":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Case must be a JSON object")
                    self._json(201, runner.add_case(payload))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/cases/from-result":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Request body must be a JSON object")
                    evaluation_id = payload.get("evaluation_id")
                    variant_name = payload.get("variant_name")
                    case_id = payload.get("case_id")
                    if not all(isinstance(value, str) and value for value in (evaluation_id, variant_name, case_id)):
                        raise ValueError("Choose a saved evaluation, prompt variant, and case")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    variant = next((item for item in evaluation.get("variants", []) if item.get("name") == variant_name), None)
                    row = next((item for item in (variant or {}).get("rows", []) if item.get("case_id") == case_id), None)
                    if row is None:
                        self._json(404, {"error": "Saved answer not found"})
                        return
                    case = clone_result_case(evaluation, evaluation_id, variant_name, row, payload.get("tags"))
                    self._json(201, case)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/baselines":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("Request body must be a JSON object")
                    baseline = runner.create_baseline(payload.get("name"), payload.get("evaluation_id"), payload.get("variant_name"))
                    self._json(201, baseline)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/baselines/") and path.endswith("/rerun"):
                baseline_id = path.removeprefix("/api/baselines/").removesuffix("/rerun").strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("Request body must be a JSON object")
                    result = runner.rerun_baseline(baseline_id, payload.get("variant"), payload.get("model"))
                    self._json(201, result)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path != "/api/evaluations":
                self._json(404, {"error": "Not found"})
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict):
                    raise TypeError("Request body must be a JSON object")
                variants = payload.get("variants", payload.get("prompt_variants", []))
                result = runner.run(variants, payload.get("case_ids"), payload.get("tags"), payload.get("tag_match", "any"))
                self._json(201, result)
            except (ValueError, KeyError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

        def do_PUT(self) -> None:
            path = unquote(urlparse(self.path).path)
            if not path.startswith("/api/cases/"):
                self._json(404, {"error": "Not found"})
                return
            case_id = path.removeprefix("/api/cases/")
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict) or payload.get("id") != case_id:
                    raise ValueError("Case id in the URL and body must match")
                self._json(200, runner.save_case(payload))
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

        def do_PATCH(self) -> None:
            path = unquote(urlparse(self.path).path)
            if not path.startswith("/api/baselines/"):
                self._json(404, {"error": "Not found"})
                return
            baseline_id = path.removeprefix("/api/baselines/").strip("/")
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict) or payload.get("archived") is not True:
                    raise ValueError("Set archived to true to archive a baseline")
                baseline = runner.archive_baseline(baseline_id)
                self._json(200, baseline) if baseline else self._json(404, {"error": "Baseline not found"})
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

    return Handler


def serve(config_path: Path) -> None:
    config, _ = load_config(config_path)
    cases = load_cases(config["cases_path"])
    runner = EvaluationRunner(config, cases, config["storage_path"])
    host = config.get("server", {}).get("host", "127.0.0.1")
    port = int(config.get("server", {}).get("port", 8000))
    server = ThreadingHTTPServer((host, port), create_handler(config, runner))
    print(f"Prompt Arena using {runner.provider.kind}/{runner.provider.model} with {len(cases)} cases")
    print(f"Open http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping Prompt Arena")
    finally:
        server.server_close()

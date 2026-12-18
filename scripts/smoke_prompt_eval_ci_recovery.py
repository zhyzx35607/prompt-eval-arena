"""Verify built-package CLI/API plumbing with a deterministic loopback fixture."""

from configparser import ConfigParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
MODEL = "smoke-model"
CASE_ID = "ci-recovery-token"
RESPONSE = "42"


class SmokeFailure(RuntimeError):
    def __init__(self, stage: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.stage = stage
        self.details = details or {}


def require(condition: bool, stage: str, message: str) -> None:
    if not condition:
        raise SmokeFailure(stage, message)


def failure_details(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if len(output) > 2400:
        output = output[-2400:]
    return {"returncode": result.returncode, "output": output}


def start_provider_fixture():
    requests: list[dict[str, object]] = []
    errors: list[str] = []
    request_lock = threading.Lock()

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                with request_lock:
                    errors.append(f"unexpected request path: {self.path}")
                self.send_error(404)
                return

            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(content_length))
                messages = payload.get("messages")
                if payload.get("model") != MODEL:
                    raise ValueError("request used an unexpected model")
                if payload.get("temperature") != 0:
                    raise ValueError("request used an unexpected temperature")
                if not isinstance(messages, list) or len(messages) != 1:
                    raise ValueError("request did not contain exactly one chat message")
                message = messages[0]
                prompt = message.get("content") if isinstance(message, dict) else None
                if message.get("role") != "user" or not isinstance(prompt, str):
                    raise ValueError("request did not contain a user prompt")
                if "Return only the token" not in prompt or "verification token is 42" not in prompt:
                    raise ValueError("request prompt did not contain the rendered case")
                with request_lock:
                    requests.append(payload)
            except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as error:
                with request_lock:
                    errors.append(str(error))
                self.send_error(400, str(error))
                return

            body = json.dumps({
                "id": "chatcmpl-smoke",
                "object": "chat.completion",
                "created": 0,
                "model": MODEL,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": RESPONSE},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests, errors, request_lock


def write_inputs(temp_root: Path, provider_port: int, app_port: int) -> tuple[Path, Path]:
    cases_path = temp_root / "cases.jsonl"
    cases_path.write_text(json.dumps({
        "id": CASE_ID,
        "input": {"text": "The verification token is 42."},
        "expected": RESPONSE,
        "checks": [{"type": "exact", "expected": RESPONSE}],
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    templates_path = temp_root / "templates"
    templates_path.mkdir()
    (templates_path / "extract_concise.txt").write_text(
        "Return only the token from this text, with no punctuation: {{input.text}}\n",
        encoding="utf-8",
    )

    storage_path = temp_root / "results"
    config_path = temp_root / "arena.yaml"
    config_path.write_text(
        f"cases: {json.dumps(str(cases_path))}\n"
        f"templates_dir: {json.dumps(str(templates_path))}\n"
        f"storage_dir: {json.dumps(str(storage_path))}\n"
        "provider:\n"
        "  type: openai-compatible\n"
        f"  base_url: {json.dumps(f'http://127.0.0.1:{provider_port}/v1')}\n"
        f"  model: {MODEL}\n"
        "  temperature: 0\n"
        "  timeout: 5\n"
        "server:\n"
        "  host: 127.0.0.1\n"
        f"  port: {app_port}\n",
        encoding="utf-8",
    )
    return config_path, storage_path


def run_cli(cli_path: Path, cwd: Path, config_path: Path, storage_path: Path,
            env: dict[str, str]) -> tuple[str, dict[str, object]]:
    command = [
        str(cli_path),
        "run",
        "--config",
        str(config_path),
        "--template",
        "Extract Concise",
    ]
    result = run_checked(command, "CLI run", cwd, env, timeout=30)
    try:
        summary = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SmokeFailure("CLI output", "CLI did not print valid JSON") from error
    if not isinstance(summary, dict):
        raise SmokeFailure("CLI output", "CLI JSON output was not an object")

    evaluation_id = summary.get("evaluation_id")
    try:
        uuid.UUID(evaluation_id)
    except (ValueError, TypeError, AttributeError) as error:
        raise SmokeFailure("CLI output", "CLI output did not include a valid evaluation ID") from error

    require(summary.get("model") == MODEL, "CLI output", "CLI output used an unexpected model")
    require(summary.get("case_count") == 1, "CLI output", "CLI output did not report one evaluated case")
    require(summary.get("selected_case_ids") == [CASE_ID], "CLI output", "CLI output selected an unexpected case")
    require(summary.get("provider_errors") == [], "CLI output", "CLI output reported provider errors")

    result_path = storage_path / f"{evaluation_id}.json"
    require(result_path.is_file(), "saved evaluation", "CLI did not save the evaluation JSON")
    try:
        evaluation = json.loads(result_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SmokeFailure("saved evaluation", "Saved evaluation JSON was invalid") from error
    require(isinstance(evaluation, dict), "saved evaluation", "Saved evaluation was not an object")
    require(evaluation.get("id") == evaluation_id, "saved evaluation", "Saved evaluation ID did not match CLI output")
    require(evaluation.get("model") == MODEL, "saved evaluation", "Saved evaluation used an unexpected model")
    require(evaluation.get("selected_case_ids") == [CASE_ID], "saved evaluation", "Saved evaluation selected an unexpected case")
    variants = evaluation.get("variants")
    require(isinstance(variants, list) and len(variants) == 1, "saved evaluation", "Saved evaluation did not contain one template variant")
    variant = variants[0]
    require(variant.get("name") == "Extract Concise", "saved evaluation", "Saved evaluation used an unexpected template")
    rows = variant.get("rows")
    require(isinstance(rows, list) and len(rows) == 1, "saved evaluation", "Saved evaluation did not contain one case row")
    row = rows[0]
    require(row.get("case_id") == CASE_ID, "saved evaluation", "Saved row used an unexpected case ID")
    require(row.get("response") == RESPONSE, "saved evaluation", "Saved response did not match the fixture response")
    require(row.get("passed") is True, "saved evaluation", "Saved row did not pass")
    checks = row.get("checks")
    require(isinstance(checks, list) and len(checks) == 1, "saved evaluation", "Saved row did not contain one check")
    require(checks[0].get("type") == "exact" and checks[0].get("passed") is True,
            "saved evaluation", "Saved exact check did not pass")
    require(not row.get("error"), "saved evaluation", "Saved row contained a provider error")
    return evaluation_id, evaluation


def run_checked(command: list[str], stage: str, cwd: Path, env: dict[str, str],
                timeout: int = 180) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise SmokeFailure(stage, f"Command executable was not found: {command[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise SmokeFailure(stage, f"Command exceeded {timeout} seconds") from error
    if result.returncode != 0:
        raise SmokeFailure(stage, f"Command failed: {' '.join(command)}", failure_details(result))
    return result


def install_wheel(wheel_path: Path, environment_path: Path, env: dict[str, str]) -> Path:
    uv = shutil.which("uv")
    require(uv is not None, "installed package", "uv executable was not found")
    run_checked([uv, "venv", "--python", sys.executable, str(environment_path)],
                "installed package environment", environment_path.parent, env)
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    python_name = "python.exe" if os.name == "nt" else "python"
    executable_name = "prompt-arena.exe" if os.name == "nt" else "prompt-arena"
    environment_python = environment_path / scripts_dir / python_name
    run_checked([uv, "pip", "install", "--python", str(environment_python), str(wheel_path)],
                "wheel installation", environment_path.parent, env)
    cli_path = environment_path / scripts_dir / executable_name
    require(cli_path.is_file(), "installed package", "Installed wheel did not create the prompt-arena command")
    return cli_path


def free_local_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def run_product_api(cli_path: Path, cwd: Path, config_path: Path, app_port: int, evaluation_id: str,
                    env: dict[str, str]) -> dict[str, object]:
    command = [str(cli_path), "serve", "--config", str(config_path)]
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except OSError as error:
        raise SmokeFailure("installed service", "Could not start the installed prompt-arena service") from error

    try:
        result: dict[str, object] | None = None
        url = f"http://127.0.0.1:{app_port}/api/evaluations/{evaluation_id}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(50):
            if process.poll() is not None:
                output = process.stdout.read() if process.stdout else ""
                raise SmokeFailure("installed service", "Installed prompt-arena service exited early",
                                   {"returncode": process.returncode, "output": output[-2400:]})
            try:
                with opener.open(url, timeout=1) as response:
                    require(response.status == 200, "product API", "Evaluation API did not return HTTP 200")
                    result = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as error:
                raise SmokeFailure("product API", "Evaluation API returned an HTTP error",
                                   {"status": error.code}) from error
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.1)
        require(result is not None, "installed service", "Evaluation API did not become ready")
        require(isinstance(result, dict), "product API", "Evaluation API response was not an object")
        require(result.get("id") == evaluation_id, "product API", "Evaluation API returned an unexpected evaluation")
        require(result.get("model") == MODEL, "product API", "Evaluation API returned an unexpected model")
        require(result.get("selected_case_ids") == [CASE_ID], "product API", "Evaluation API returned unexpected cases")
        variants = result.get("variants")
        require(isinstance(variants, list) and len(variants) == 1,
                "product API", "Evaluation API did not return one template variant")
        rows = variants[0].get("rows")
        require(isinstance(rows, list) and len(rows) == 1, "product API", "Evaluation API did not return one case row")
        require(rows[0].get("response") == RESPONSE and rows[0].get("passed") is True,
                "product API", "Evaluation API returned an unexpected result row")
        return result
    except json.JSONDecodeError as error:
        raise SmokeFailure("product API", "Evaluation API returned invalid JSON") from error
    finally:
        stop_process(process)
        if process.stdout is not None:
            process.stdout.close()


def run_build(output_dir: Path, env: dict[str, str]) -> tuple[Path, Path]:
    run_checked(["uv", "build", "--out-dir", str(output_dir)], "uv build", ROOT, env)

    wheels = list(output_dir.glob("*.whl"))
    require(len(wheels) == 1, "wheel", "uv build did not produce exactly one wheel")
    sdists = list(output_dir.glob("*.tar.gz"))
    require(len(sdists) == 1, "sdist", "uv build did not produce exactly one source distribution")
    try:
        with ZipFile(wheels[0]) as wheel:
            require(
                "prompt_arena/cli.py" in wheel.namelist(),
                "wheel",
                "Wheel did not contain the prompt-arena CLI module",
            )
            entry_point_files = [
                name for name in wheel.namelist()
                if name.endswith(".dist-info/entry_points.txt")
            ]
            require(len(entry_point_files) == 1, "wheel", "Wheel did not contain one entry_points.txt")
            entry_points = ConfigParser()
            entry_points.read_string(wheel.read(entry_point_files[0]).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise SmokeFailure("wheel", "Could not inspect wheel entry points") from error
    require(
        entry_points.has_option("console_scripts", "prompt-arena")
        and entry_points.get("console_scripts", "prompt-arena") == "prompt_arena.cli:main",
        "wheel",
        "Wheel did not expose the prompt-arena CLI entry point",
    )

    try:
        with tarfile.open(sdists[0], mode="r:gz") as sdist:
            names = sdist.getnames()
            pyproject_names = [name for name in names if name.endswith("/pyproject.toml")]
            require(len(pyproject_names) == 1, "sdist", "Source distribution did not contain one pyproject.toml")
            require(
                any(name.endswith("/src/prompt_arena/cli.py") for name in names),
                "sdist",
                "Source distribution did not contain the prompt-arena CLI module",
            )
            pyproject_file = sdist.extractfile(pyproject_names[0])
            require(pyproject_file is not None, "sdist", "Could not read source distribution pyproject.toml")
            pyproject_text = pyproject_file.read().decode("utf-8")
    except (OSError, tarfile.TarError, UnicodeDecodeError) as error:
        raise SmokeFailure("sdist", "Could not inspect source distribution") from error
    require(
        'prompt-arena = "prompt_arena.cli:main"' in pyproject_text,
        "sdist",
        "Source distribution did not declare the prompt-arena CLI entry point",
    )
    return wheels[0], sdists[0]


def run_smoke() -> dict[str, object]:
    temp_root = Path(tempfile.gettempdir())
    require(temp_root.is_dir(), "temporary directory", "TMPDIR is not an existing directory")
    with tempfile.TemporaryDirectory(prefix="prompt-eval-ci-recovery-", dir=temp_root) as temp_dir:
        temp_path = Path(temp_dir)
        env = os.environ.copy()
        for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            env.pop(name, None)
        configured_cache = os.environ.get("UV_CACHE_DIR")
        cache_path = Path(configured_cache).resolve() if configured_cache else temp_root / "uv-cache"
        try:
            cache_path.relative_to(temp_root.resolve())
        except ValueError:
            cache_path = temp_root / "uv-cache"
        for name in ("TMPDIR", "TEMP", "TMP"):
            env[name] = str(temp_path)
        env["UV_CACHE_DIR"] = str(cache_path)
        env["UV_PROJECT_ENVIRONMENT"] = str(temp_path / "project-venv")
        env["UV_PYTHON_DOWNLOADS"] = "never"
        env["UV_NO_PROGRESS"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"

        build_output = temp_path / "dist"
        build_output.mkdir()
        wheel_path, sdist_path = run_build(build_output, env)
        cli_path = install_wheel(wheel_path, temp_path / "installed-venv", env)

        provider, provider_thread, requests, fixture_errors, request_lock = start_provider_fixture()
        try:
            app_port = free_local_port()
            config_path, storage_path = write_inputs(temp_path, provider.server_port, app_port)
            evaluation_id, evaluation = run_cli(cli_path, temp_path, config_path, storage_path, env)
            api_evaluation = run_product_api(cli_path, temp_path, config_path, app_port, evaluation_id, env)
            require(api_evaluation.get("variants") == evaluation["variants"],
                    "product API", "Evaluation API did not preserve the saved evaluation rows and checks")
            with request_lock:
                captured_requests = list(requests)
                captured_errors = list(fixture_errors)
            require(captured_errors == [], "provider fixture", "Local provider fixture rejected a request")
            require(len(captured_requests) == 1, "provider fixture", "CLI did not make exactly one provider request")

            variant = evaluation["variants"][0]
            row = variant["rows"][0]
            api_row = api_evaluation["variants"][0]["rows"][0]
            return {
                "status": "成功",
                "evaluation_id": evaluation_id,
                "model": MODEL,
                "provider": "deterministic-loopback-fixture",
                "model_quality_evaluated": False,
                "response": row["response"],
                "checks_passed": len(row["checks"]),
                "fixture_requests": len(captured_requests),
                "api_result_read": api_row["response"] == RESPONSE,
                "wheel": wheel_path.name,
                "sdist": sdist_path.name,
                "build_ok": True,
            }
        finally:
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)


def main() -> int:
    try:
        summary = run_smoke()
    except SmokeFailure as error:
        print(json.dumps({
            "status": "失败",
            "stage": error.stage,
            "message": str(error),
            **error.details,
        }, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({
            "status": "失败",
            "stage": "smoke",
            "message": str(error),
        }, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

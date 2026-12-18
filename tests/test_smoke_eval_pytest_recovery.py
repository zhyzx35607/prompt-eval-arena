import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_eval_smoke_recovers_project_root_when_launched_elsewhere(tmp_path):
    script = ROOT / "scripts" / "smoke_eval_pytest_recovery.py"
    environment = os.environ.copy()
    environment.pop("TMPDIR", None)
    completed = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    assert "recovery-smoke-not-a-real-credential" not in completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["result"] == "PASS", result
    assert result["status"] == "scored_failed_case", result
    assert result["case_count"] == 1, result
    assert result["passed"] is False, result
    assert result["pass_rate"] == result["check_pass_rate"] == 0, result
    assert result["secret_check"] == "PASS", result
    assert result["scores"] == [{
        "type": "exact",
        "passed": False,
        "detail": "expected exactly 'expected response'",
    }], result
    result_path = Path(result["result_path"])
    assert result_path.is_file(), result
    evaluation = json.loads(result_path.read_text(encoding="utf-8"))
    assert evaluation["id"] == result["cli_summary"]["evaluation_id"] == result["evaluation_id"]
    assert evaluation["case_count"] == result["cli_summary"]["case_count"] == 1
    row = evaluation["variants"][0]["rows"][0]
    assert row["case_id"] == result["case_id"]
    assert row["response"] == result["response"]
    assert row["passed"] is False and not row.get("error"), row
    assert row["checks"] == result["scores"]
    assert result["provider_requests"] == 1, result

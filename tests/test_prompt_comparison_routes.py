import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
PAIR = EXAMPLES / "blind_judging/3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json"
SINGLE = EXAMPLES / "regression_baselines/base.json"


def _get(url):
    with urlopen(url, timeout=5) as response:
        assert response.status == 200
        return json.load(response)


def test_prompt_comparison_uses_saved_variants_without_changing_history(tmp_path):
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    pair, single = (json.loads(path.read_bytes()) for path in (PAIR, SINGLE))
    originals = {pair["id"]: PAIR.read_bytes(), single["id"]: SINGLE.read_bytes()}
    for evaluation_id, data in originals.items():
        (storage / f"{evaluation_id}.json").write_bytes(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        evaluations = f"http://127.0.0.1:{server.server_port}/api/evaluations"
        comparison = f"{evaluations}/{pair['id']}/prompt-comparison"
        try:
            baseline, candidate = (variant["name"] for variant in pair["variants"])
            result = _get(comparison)
            assert (result["baseline"], result["candidate"]) == (baseline, candidate)
            assert result["summary"]["regression"] == 1
            assert result["summary"]["unchanged"] == 2
            assert {case["case_id"]: case["change"] for case in result["cases"]} == {
                "invoice-example-1": 0, "invoice-example-2": 0, "invoice-example-3": -20,
            }

            reverse = _get(comparison + "?" + urlencode({"baseline": candidate, "candidate": baseline}))
            assert (reverse["baseline"], reverse["candidate"]) == (candidate, baseline)
            assert reverse["summary"]["improvement"] == 1
            assert reverse["summary"]["regression"] == 0

            for url, status in [
                (comparison + "?" + urlencode({"baseline": baseline, "candidate": baseline}), 400),
                (comparison + "?" + urlencode({"baseline": baseline, "candidate": "不存在"}), 400),
                (f"{evaluations}/{single['id']}/prompt-comparison", 400),
                (f"{evaluations}/00000000-0000-4000-8000-000000000000/prompt-comparison", 404),
            ]:
                with pytest.raises(HTTPError) as error:
                    _get(url)
                assert error.value.code == status
                assert json.load(error.value)["error"]

            assert {item["id"] for item in _get(evaluations)} == set(originals)
            for evaluation_id, data in originals.items():
                assert _get(f"{evaluations}/{evaluation_id}")["variants"] == json.loads(data)["variants"]
                assert (storage / f"{evaluation_id}.json").read_bytes() == data
        finally:
            server.shutdown()
            thread.join(timeout=2)

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


@pytest.fixture
def web_url(tmp_path):
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": tmp_path / "results",
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], config["storage_path"])
    config["storage_path"].mkdir(parents=True, exist_ok=True)
    (config["storage_path"] / "00000000-0000-4000-8000-000000000001.json").write_text(
        json.dumps({
            "id": "00000000-0000-4000-8000-000000000001",
            "created_at": "2026-12-08T00:00:00+00:00",
            "case_count": 2,
            "model": "私有顶层模型名称",
            "leaderboard": [{"name": "私有候选名", "model": "私有排行榜模型名称"}],
            "variants": [],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{app.server_port}"
    finally:
        app.shutdown()
        app.server_close()
        thread.join(timeout=2)


def test_workbench_links_to_blind_review_routes_with_working_assets(web_url):
    with urlopen(web_url + "/") as response:
        assert 'href="/blind-review"' in response.read().decode("utf-8")
    pages = []
    for route in ("/blind-review?evaluation_id=saved", "/blind-review/?session=saved", "/blind-review.html"):
        page_url = web_url + route
        with urlopen(page_url) as response:
            assert response.headers.get_content_type() == "text/html"
            pages.append(response.read().decode("utf-8"))
        for asset, content_type in (("styles.css", "text/css"), ("blind-review.css", "text/css"), ("blind-review.js", "text/javascript")):
            assert f'/{asset}"' in pages[-1]
            with urlopen(urljoin(page_url, "/" + asset)) as response:
                assert response.headers.get_content_type() == content_type
                assert response.read()
    assert pages[0] == pages[1] == pages[2]
    assert '<html lang="zh-CN">' in pages[0]
    assert 'id="create-from-evaluation"' in pages[0]


def test_blind_review_api_reports_malformed_json_in_chinese(web_url):
    for suffix in ("", "/from-evaluation", "/missing/votes"):
        request = Request(web_url + "/api/blind-review/sessions" + suffix, data=b"{", method="POST")
        with pytest.raises(HTTPError) as caught:
            urlopen(request)
        assert caught.value.code == 400
        assert json.loads(caught.value.read()) == {"error": "JSON 格式有误，请检查请求内容"}


def test_blind_review_evaluation_list_only_exposes_run_metadata(web_url):
    with urlopen(web_url + "/api/blind-review/evaluations") as response:
        body = response.read().decode("utf-8")
        evaluations = json.loads(body)

    assert evaluations == [{
        "id": "00000000-0000-4000-8000-000000000001",
        "created_at": "2026-12-08T00:00:00+00:00",
        "case_count": 2,
    }]
    assert "私有顶层模型名称" not in body
    assert "私有候选名" not in body
    assert "私有排行榜模型名称" not in body

    with urlopen(web_url + "/blind-review.js") as response:
        script = response.read().decode("utf-8")
    assert "api('/api/blind-review/evaluations')" in script

import base64
from pathlib import Path

import pytest

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_eval_arena.vision_cases import validate_image

ROOT = Path(__file__).resolve().parents[1]


def test_original_vision_images_round_trip_through_the_jsonl_dataset(tmp_path):
    cases = load_cases(ROOT / "examples/vision_cases/cases.jsonl")
    assert len(cases) == 3
    for case in cases:
        image = case["image"]
        raw = base64.b64decode(image["data_url"].split(",", 1)[1])
        assert raw == (ROOT / "examples/vision_cases/images" / image["name"]).read_bytes()

    cases_path = tmp_path / "cases.jsonl"
    runner = EvaluationRunner(
        {"cases_path": cases_path, "provider": {"type": "openai-compatible", "model": "gpt-6.2-sol",
                                                 "vision_models": ["gpt-6.2-sol"]}},
        [], tmp_path / "results",
    )
    for case in cases:
        runner.add_case(case)
    reloaded = load_cases(cases_path)
    assert reloaded == cases


def test_bad_image_bytes_and_nonvisual_models_are_rejected_before_generation(tmp_path):
    invalid_image = {"name": "bad.png", "mime_type": "image/png",
                     "data_url": "data:image/png;base64," + base64.b64encode(b"not a PNG").decode()}
    with pytest.raises(ValueError, match="图片内容与所选格式不符"):
        validate_image(invalid_image)

    case = load_cases(ROOT / "examples/vision_cases/cases.jsonl")[0]
    runner = EvaluationRunner(
        {"provider": {"type": "openai-compatible", "model": "gpt-6.2-sol",
                      "base_url": "http://127.0.0.1:1/v1", "vision_models": ["gpt-6.2-sol"]}},
        [case], tmp_path / "results",
    )
    with pytest.raises(ValueError, match="不支持图片输入"):
        runner.run(
            [{"name": "文本模型", "template": "回答：{{input.text}}", "model": "text-only-model"}],
            case_ids=[case["id"]], persist=False,
        )

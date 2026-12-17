from prompt_eval_arena.failure_clusters import build_failure_clusters


def test_build_failure_clusters_groups_by_check_type_and_preserves_examples():
    first_check = {"type": "contains", "passed": False, "detail": "expected response to contain '2 days'"}
    first_row = {
        "case_id": "shipping-window",
        "response": "It should arrive soon.",
        "checks": [first_check, {"type": "exact", "passed": True, "detail": "matches"}],
        "custom": {"source": "original"},
    }
    second_row = {
        "case_id": "shipping-policy",
        "response": "It ships tomorrow.",
        "checks": [{"type": "contains", "passed": False, "detail": "expected response to contain 'tomorrow'"}],
    }
    third_row = {
        "case_id": "json-format",
        "checks": [{"type": "json", "passed": False, "detail": "expected valid JSON"}],
    }
    evaluation = {
        "id": "eval-1",
        "variants": [{"name": "Concise", "rows": [first_row, second_row, third_row]}],
    }

    result = build_failure_clusters(evaluation, representative_limit=1)

    assert result["evaluation_id"] == "eval-1"
    assert result["variant_name"] is None
    assert result["failure_count"] == 3
    assert result["group_count"] == 2
    assert result["groups"] == [
        {
            "reason": "contains",
            "label": "内容包含",
            "count": 2,
            "examples": [{
                "variant_name": "Concise",
                "row": first_row,
                "checks": first_row["checks"],
                "check_index": 0,
                "check": first_check,
            }],
        },
        {
            "reason": "json",
            "label": "JSON 格式",
            "count": 1,
            "examples": [{
                "variant_name": "Concise",
                "row": third_row,
                "checks": third_row["checks"],
                "check_index": 0,
                "check": third_row["checks"][0],
            }],
        },
    ]
    assert first_row["checks"] == [first_check, {"type": "exact", "passed": True, "detail": "matches"}]


def test_build_failure_clusters_can_include_all_examples():
    rows = [{"case_id": f"case-{index}", "checks": [{"type": "contains", "passed": False}]} for index in range(5)]

    result = build_failure_clusters(
        {"variants": [{"name": "A", "rows": rows}]},
        include_all_examples=True,
    )

    assert result["groups"][0]["count"] == 5
    assert [example["row"]["case_id"] for example in result["groups"][0]["examples"]] == [
        f"case-{index}" for index in range(5)
    ]


def test_build_failure_clusters_can_select_a_variant_and_use_reason_fallbacks():
    evaluation = {
        "variants": [
            {"name": "A", "rows": [{"checks": [
                {"type": "contains", "passed": False, "reason": "Missing citation"},
                {"type": "exact", "passed": False},
            ]}]},
            {"name": "B", "rows": [{"checks": [{"type": "json", "passed": False}]}]},
        ],
    }

    result = build_failure_clusters(evaluation, variant_name="A")

    assert result["failure_count"] == 2
    assert [group["reason"] for group in result["groups"]] == ["contains", "exact"]
    assert result["groups"][0]["label"] == "内容包含"
    assert result["groups"][1]["label"] == "精确匹配"
    assert all(example["variant_name"] == "A" for group in result["groups"] for example in group["examples"])


def test_build_failure_clusters_returns_empty_result_when_no_checks_failed():
    evaluation = {
        "id": "eval-empty",
        "variants": [{"name": "A", "rows": [
            {"case_id": "passed", "passed": True, "checks": [{"passed": True}]},
            {"case_id": "unscored", "passed": False, "checks": []},
            {"case_id": "unknown", "checks": [{"passed": None}]},
        ]}],
    }

    result = build_failure_clusters(evaluation)

    assert result == {
        "evaluation_id": "eval-empty",
        "variant_name": None,
        "failure_count": 0,
        "group_count": 0,
        "groups": [],
    }


def test_build_failure_clusters_includes_provider_errors_as_a_distinct_group():
    error_row = {"case_id": "provider-error", "error": "provider unavailable"}
    evaluation = {"variants": [{"name": "A", "rows": [error_row]}]}

    result = build_failure_clusters(evaluation)

    assert result["failure_count"] == 1
    assert result["groups"] == [{
        "reason": "provider_error",
        "label": "模型调用失败",
        "count": 1,
        "examples": [{
            "variant_name": "A",
            "row": error_row,
            "checks": [],
            "check_index": None,
            "check": None,
        }],
    }]


def test_build_failure_clusters_keeps_provider_errors_with_malformed_checks():
    error_row = {"case_id": "provider-error", "error": "provider unavailable", "checks": {"unexpected": True}}

    result = build_failure_clusters({"variants": [{"name": "A", "rows": [error_row]}]})

    assert result["failure_count"] == 1
    assert result["groups"][0]["examples"][0]["row"] is error_row
    assert result["groups"][0]["examples"][0]["checks"] == []


def test_build_failure_clusters_rejects_invalid_representative_limit():
    evaluation = {"variants": []}

    for invalid_limit in (-1, True, 1.5):
        try:
            build_failure_clusters(evaluation, representative_limit=invalid_limit)
        except ValueError:
            pass
        else:
            raise AssertionError("expected invalid representative_limit to fail")

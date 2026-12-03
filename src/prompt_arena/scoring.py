"""Small, inspectable output checks used by the evaluation runner."""

import json
import re
from typing import Any


def score_response(response: str, checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for check in checks:
        kind = check["type"].lower().replace("-", "_")
        expected = check.get("expected", check.get("value", ""))
        passed = False
        detail = ""
        if kind in {"exact", "exact_match"}:
            passed = response.strip() == str(expected).strip()
            detail = f"expected exactly {expected!r}"
        elif kind == "contains":
            passed = str(expected) in response
            detail = f"expected response to contain {expected!r}"
        elif kind == "regex":
            pattern = check["pattern"]
            passed = re.search(pattern, response, re.IGNORECASE if check.get("ignore_case") else 0) is not None
            detail = f"expected pattern {pattern!r}"
        elif kind in {"json", "json_parse", "valid_json"}:
            try:
                json.loads(response)
                passed = True
            except (json.JSONDecodeError, TypeError):
                passed = False
            detail = "expected valid JSON"
        else:
            raise ValueError(f"Unsupported check type: {check['type']}")
        results.append({"type": kind, "passed": passed, "detail": detail})
    return results

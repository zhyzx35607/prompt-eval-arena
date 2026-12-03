"""Prompt template loading and rendering."""

from pathlib import Path
import re
from typing import Any

_PLACEHOLDER = re.compile(r"{{\s*([\w.-]+)\s*}}")


def load_templates(directory: Path | None) -> list[dict[str, str]]:
    if not directory or not directory.is_dir():
        return []
    templates = []
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.suffix.lower() in {".txt", ".md", ".prompt"}:
            templates.append({"name": path.stem.replace("_", " ").replace("-", " ").title(), "template": path.read_text(encoding="utf-8")})
    return templates


def render_template(template: str, case: dict[str, Any]) -> str:
    values: dict[str, Any] = dict(case)
    if isinstance(case.get("input"), dict):
        values.update(case["input"])
    elif "input" in case:
        values["input"] = case["input"]

    def resolve(path: str) -> str:
        current: Any = values
        for part in path.split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                raise ValueError(f"Case {case.get('id', '(unnamed)')!r}: missing template field {path!r}")
        if isinstance(current, (dict, list)):
            import json
            return json.dumps(current, ensure_ascii=False)
        return str(current)

    return _PLACEHOLDER.sub(lambda match: resolve(match.group(1)), template)

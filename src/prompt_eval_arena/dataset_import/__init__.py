"""CSV and JSONL helpers for importing question and reference-answer datasets."""

import csv
import io
import json
import re
from typing import Any


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"{value} 不是有效 JSON 值")


def _read_jsonl(content: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Read JSONL records or a JSON array while retaining malformed rows."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("JSONL 文件为空")

    content = content.removeprefix("\ufeff")
    stripped_content = content.strip()
    if stripped_content.startswith("["):
        try:
            values = json.loads(stripped_content, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError):
            values = None
        if isinstance(values, list):
            if not values:
                raise ValueError("JSON 数组没有数据行")
            headers: list[str] = []
            seen_headers: set[str] = set()
            records: list[dict[str, Any]] = []
            for row_number, value in enumerate(values, 1):
                raw_value = json.dumps(value, ensure_ascii=False)
                if isinstance(value, dict):
                    for key in value:
                        if key not in seen_headers:
                            headers.append(key)
                            seen_headers.add(key)
                    records.append({
                        "row_number": row_number,
                        "record": value,
                        "raw": raw_value,
                        "source_type": "json",
                    })
                else:
                    records.append({
                        "row_number": row_number,
                        "record": {},
                        "raw": raw_value,
                        "parse_error": "JSON 数组中的每个元素都必须是对象",
                        "source_type": "json",
                    })
            return headers, records

    headers: list[str] = []
    seen_headers: set[str] = set()
    records: list[dict[str, Any]] = []
    for row_number, raw_line in enumerate(content.splitlines(), 1):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as error:
            message = error.msg if isinstance(error, json.JSONDecodeError) else str(error)
            records.append({
                "row_number": row_number,
                "record": {},
                "raw": raw_line,
                "parse_error": f"JSON 格式错误：{message}",
                "source_type": "jsonl",
            })
            continue
        if not isinstance(value, dict):
            records.append({
                "row_number": row_number,
                "record": {},
                "raw": raw_line,
                "parse_error": "每行必须是 JSON 对象",
                "source_type": "jsonl",
            })
            continue
        for key in value:
            if key not in seen_headers:
                headers.append(key)
                seen_headers.add(key)
        records.append({"row_number": row_number, "record": value, "raw": raw_line,
                        "source_type": "jsonl"})

    if not records:
        raise ValueError("JSONL 文件没有数据行")
    return headers, records


def inspect_jsonl(content: str, preview_limit: int = 8) -> dict[str, Any]:
    """Return JSON object fields and a small preview without modifying data."""
    if not isinstance(preview_limit, int) or preview_limit < 0:
        raise ValueError("preview_limit 必须是非负整数")
    headers, records = _read_jsonl(content)
    return {
        "headers": headers,
        "preview": [
            {"row_number": item["row_number"], "values": item["record"],
             **({"error": item["parse_error"]} if item.get("parse_error") else {})}
            for item in records[:preview_limit]
        ],
        "row_count": len(records),
    }


def _is_empty_import_value(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == [] or value == {}


def map_jsonl(content: str, mapping: dict[str, Any],
              existing_ids: list[str] | set[str] | None = None) -> dict[str, Any]:
    """Map JSONL fields into Arena cases and report individual rows that cannot import."""
    if not isinstance(mapping, dict):
        raise TypeError("请提供字段映射")
    required = ("input", "expected")
    if any(not isinstance(mapping.get(key), str) or not mapping[key] for key in required):
        raise ValueError("请映射输入和期望答案字段")
    id_field = mapping.get("id")
    if id_field is not None and id_field != "" and not isinstance(id_field, str):
        raise ValueError("样本标识映射必须是 JSON 字段名")
    id_field = id_field or None
    mapped_fields = [mapping[key] for key in required] + ([id_field] if id_field else [])
    if len(set(mapped_fields)) != len(mapped_fields):
        raise ValueError("样本标识、输入和期望答案必须使用不同的字段")
    if existing_ids is not None and (
        not isinstance(existing_ids, (list, set))
        or any(not isinstance(item, str) for item in existing_ids)
    ):
        raise ValueError("existing_ids 必须是样本 ID 列表")

    headers, records = _read_jsonl(content)
    missing = [field for field in mapped_fields if field not in headers]
    if missing:
        raise ValueError(f"找不到映射字段：{', '.join(missing)}")

    occupied_ids = set(existing_ids or [])
    reserved_source_ids = set()
    if id_field:
        for item in records:
            value = item["record"].get(id_field)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
                reserved_source_ids.add(str(value).strip())

    cases: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in records:
        record = item["record"]
        row_number = item["row_number"]
        if item.get("parse_error"):
            failures.append({
                "row_number": row_number,
                "reason": item["parse_error"],
                "record": record,
                "raw": item["raw"],
            })
            continue

        reasons: list[str] = []
        absent_fields = [field for field in mapped_fields if field not in record]
        if absent_fields:
            reasons.append(f"缺少字段：{', '.join(absent_fields)}")
        input_value = record.get(mapping["input"])
        expected = record.get(mapping["expected"])
        if mapping["input"] in record and _is_empty_import_value(input_value):
            reasons.append("输入为空")
        elif mapping["input"] in record and not isinstance(input_value, (str, dict, list, int, float, bool)):
            reasons.append("输入必须是文本、对象、数组或数字/布尔值")
        if mapping["expected"] in record and _is_empty_import_value(expected):
            reasons.append("期望答案为空")

        original_id = record.get(id_field) if id_field else None
        if id_field:
            if id_field in record and (original_id is None or isinstance(original_id, bool)
                                       or not isinstance(original_id, (str, int, float))
                                       or not str(original_id).strip()):
                reasons.append("样本标识为空或格式不正确")
            sample_id = str(original_id).strip() if isinstance(original_id, (str, int, float)) and not isinstance(original_id, bool) else ""
        else:
            sample_id = f"{item.get('source_type', 'jsonl')}-row-{row_number}"
            suffix = 2
            while sample_id in reserved_source_ids or sample_id in seen_ids or sample_id in occupied_ids:
                sample_id = f"jsonl-row-{row_number}-{suffix}"
                suffix += 1
        if sample_id and (sample_id in seen_ids or sample_id in occupied_ids):
            reasons.append(f"样本标识重复：{sample_id}")
        if reasons:
            failures.append({
                "row_number": row_number,
                "reason": "；".join(reasons),
                "record": record,
                "raw": item["raw"],
            })
            continue

        seen_ids.add(sample_id)
        if isinstance(input_value, str):
            case_input: Any = {"text": input_value}
        elif isinstance(input_value, dict):
            case_input = input_value
        elif isinstance(input_value, list):
            case_input = {"text": json.dumps(input_value, ensure_ascii=False)}
        else:
            case_input = {"text": str(input_value)}
        check_expected = expected if isinstance(expected, str) else json.dumps(expected, ensure_ascii=False)
        cases.append({
            "id": sample_id,
            "input": case_input,
            "expected": expected,
            "checks": [{"type": "exact", "expected": check_expected}],
            "tags": [],
            "source": {"type": item.get("source_type", "jsonl"), "row_number": row_number,
                       "original_id": str(original_id) if original_id is not None else None},
        })
    return {"cases": cases, "failures": failures, "headers": headers}


def failures_jsonl(failures: list[dict[str, Any]]) -> str:
    """Render rejected JSONL rows with their import reason as downloadable JSONL."""
    source_keys = {
        key for failure in failures
        for key in (failure.get("record") if isinstance(failure.get("record"), dict) else {})
    }
    metadata_keys: set[str] = set()

    def unique_metadata_key(name: str) -> str:
        candidate = name
        suffix = 2
        while candidate in source_keys or candidate in metadata_keys:
            candidate = f"{name}_{suffix}"
            suffix += 1
        metadata_keys.add(candidate)
        return candidate

    row_number_key = unique_metadata_key("_row_number")
    error_key = unique_metadata_key("_import_error")
    raw_key = unique_metadata_key("_raw_line")
    output = io.StringIO()
    for failure in failures:
        item = dict(failure.get("record", {})) if isinstance(failure.get("record"), dict) else {}
        item[row_number_key] = failure.get("row_number")
        item[error_key] = failure.get("reason", "导入失败")
        if isinstance(failure.get("raw"), str):
            item[raw_key] = failure["raw"]
        output.write(json.dumps(item, ensure_ascii=False) + "\n")
    return output.getvalue()


def _read_csv(content: str) -> tuple[list[str], list[dict[str, Any]]]:
    if not isinstance(content, str) or not content.strip():
        raise ValueError("CSV 文件为空")
    content = content.removeprefix("\ufeff")
    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    try:
        headers = next(reader)
    except StopIteration:
        raise ValueError("CSV 文件没有表头") from None
    except csv.Error as error:
        raise ValueError(f"CSV 格式错误：{error}") from None
    headers = [header.strip() for header in headers]
    if not headers or any(not header for header in headers):
        raise ValueError("CSV 表头不能为空")
    if len(set(headers)) != len(headers):
        raise ValueError("CSV 表头不能重名")

    records = []
    try:
        for values in reader:
            row_number = reader.line_num
            if not values or not any(value.strip() for value in values):
                continue
            record = {header: values[index] if index < len(values) else ""
                      for index, header in enumerate(headers)}
            records.append({
                "row_number": row_number,
                "values": values,
                "record": record,
                "shape_error": len(values) != len(headers),
            })
    except csv.Error as error:
        raise ValueError(f"CSV 格式错误：{error}") from None
    return headers, records


def inspect_csv(content: str, preview_limit: int = 8) -> dict[str, Any]:
    """Return source headers and a small row preview without modifying data."""
    if not isinstance(preview_limit, int) or preview_limit < 0:
        raise ValueError("preview_limit 必须是非负整数")
    headers, records = _read_csv(content)
    return {
        "headers": headers,
        "preview": [
            {"row_number": item["row_number"], "values": item["record"]}
            for item in records[:preview_limit]
        ],
        "row_count": len(records),
    }


def map_csv(content: str, mapping: dict[str, Any], existing_ids: list[str] | set[str] | None = None) -> dict[str, Any]:
    """Convert mapped CSV rows into Arena cases and report rows that cannot import."""
    if not isinstance(mapping, dict):
        raise TypeError("请提供字段映射")
    required = ("question", "expected")
    if any(not isinstance(mapping.get(key), str) or not mapping[key] for key in required):
        raise ValueError("请映射问题和参考答案列")
    id_column = mapping.get("id")
    if id_column is not None and id_column != "" and not isinstance(id_column, str):
        raise ValueError("样本 ID 映射必须是 CSV 列名")
    id_column = id_column or None
    tags_column = mapping.get("tags")
    if tags_column is not None and tags_column != "" and not isinstance(tags_column, str):
        raise ValueError("标签映射必须是 CSV 列名")
    tags_column = tags_column or None
    if existing_ids is not None and (
        not isinstance(existing_ids, (list, set))
        or any(not isinstance(item, str) for item in existing_ids)
    ):
        raise ValueError("existing_ids 必须是样本 ID 列表")
    occupied_ids = set(existing_ids or [])
    mapped_columns = [mapping[key] for key in required] + ([id_column] if id_column else []) + ([tags_column] if tags_column else [])
    if len(set(mapped_columns)) != len(mapped_columns):
        raise ValueError("样本 ID、问题、参考答案和标签必须使用不同的列")

    headers, records = _read_csv(content)
    missing = [column for column in mapped_columns if column not in headers]
    if missing:
        raise ValueError(f"找不到映射列：{', '.join(missing)}")

    cases = []
    failures = []
    seen_ids = set()
    reserved_source_ids = {
        item["record"].get(id_column, "")
        for item in records
        if id_column and item["record"].get(id_column, "").strip()
    }
    for item in records:
        row = item["record"]
        reasons = []
        if item["shape_error"]:
            reasons.append(f"该行有 {len(item['values'])} 个字段，表头有 {len(headers)} 个")
        original_id = row[id_column] if id_column else None
        sample_id = original_id
        if sample_id is None:
            sample_id = f"csv-row-{item['row_number']}"
            suffix = 2
            while sample_id in reserved_source_ids or sample_id in seen_ids or sample_id in occupied_ids:
                sample_id = f"csv-row-{item['row_number']}-{suffix}"
                suffix += 1
        question = row[mapping["question"]]
        expected = row[mapping["expected"]]
        if original_id is not None and not original_id.strip():
            reasons.append("样本 ID 为空")
        elif original_id is not None and sample_id in seen_ids | occupied_ids:
            reasons.append(f"样本 ID 重复：{sample_id}")
        if not question.strip():
            reasons.append("问题为空")
        if not expected.strip():
            reasons.append("参考答案为空")
        if reasons:
            failures.append({
                "row_number": item["row_number"],
                "reason": "；".join(reasons),
                "record": row,
                "values": item["values"],
            })
            continue

        seen_ids.add(sample_id)
        cases.append({
            "id": sample_id,
            "input": {"text": question},
            "expected": expected,
            "checks": [{"type": "exact", "expected": expected}],
            "tags": list(dict.fromkeys(
                tag.strip() for tag in re.split(r"[,;|，；｜、]", row[tags_column]) if tag.strip()
            )) if tags_column else [],
            "source": {"type": "csv", "row_number": item["row_number"], "original_id": original_id},
        })
    return {"cases": cases, "failures": failures, "headers": headers}


def failures_csv(failures: list[dict[str, Any]], headers: list[str] | None = None) -> str:
    """Render rejected source rows as a downloadable UTF-8 CSV document."""
    source_headers = list(headers or [])
    if not source_headers:
        source_headers = list(dict.fromkeys(
            key for failure in failures for key in failure.get("record", {})
        ))
    used_headers = set(source_headers)

    def unique_header(header: str) -> str:
        name = header
        suffix = 1
        while name in used_headers:
            detail = "" if suffix == 1 else f" {suffix}"
            name = f"{header}（导入信息{detail}）"
            suffix += 1
        used_headers.add(name)
        return name

    row_number_header = unique_header("CSV 行号")
    reason_header = unique_header("失败原因")
    output_headers = [row_number_header, reason_header, *source_headers]
    extra_count = max(
        (max(0, len(failure.get("values", [])) - len(source_headers)) for failure in failures),
        default=0,
    )
    extra_headers = []
    for index in range(extra_count):
        header = f"超出表头字段 {index + 1}"
        suffix = 2
        while header in used_headers:
            header = f"超出表头字段 {index + 1}（{suffix}）"
            suffix += 1
        extra_headers.append(header)
        used_headers.add(header)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([*output_headers, *extra_headers])
    for failure in failures:
        record = failure.get("record", {})
        values = failure.get("values", [])
        extra_values = values[len(source_headers):]
        writer.writerow([
            failure.get("row_number", ""), failure.get("reason", ""),
            *(record.get(header, "") for header in source_headers),
            *extra_values,
        ])
    return output.getvalue()


__all__ = [
    "failures_csv", "failures_jsonl", "inspect_csv", "inspect_jsonl", "map_csv", "map_jsonl",
]

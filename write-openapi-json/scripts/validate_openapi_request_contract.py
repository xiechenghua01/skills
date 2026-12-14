#!/usr/bin/env python3
"""校验请求侧契约：参数说明与示例、请求体结构、示例完整性、嵌套字段元数据。

用法:
    python3 validate_openapi_request_contract.py [--json] <file.openapi.json> [更多文件...]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from _openapi_common import (
    SUPPORTED_BODY_MEDIA_TYPES,
    Issue,
    check_enum_contract,
    description_has_business_meaning,
    find_binary_field,
    has_chinese,
    iter_operations,
    load_document,
    run_cli,
    schema_type_is,
)

BODY_METHODS = {"post", "put", "patch", "delete"}


def check_example_shape(
    schema: Any,
    example: Any,
    location: str,
    op_key: tuple[str, str] | None = None,
) -> list[Issue]:
    """媒体类型级 example 的字段集合必须与 schema.properties 一致，并递归到嵌套结构。"""
    issues: list[Issue] = []
    if not isinstance(schema, dict):
        return issues

    properties = schema.get("properties")
    if isinstance(properties, dict):
        if not isinstance(example, dict):
            return [Issue("REQ-013", f"{location} 的 example 必须是对象", op_key=op_key)]

        expected = set(properties)
        actual = set(example)
        if actual != expected:
            missing = ", ".join(sorted(expected - actual))
            extra = ", ".join(sorted(actual - expected))
            details = []
            if missing:
                details.append(f"缺少字段: {missing}")
            if extra:
                details.append(f"多余字段: {extra}")
            issues.append(
                Issue("REQ-014", f"{location} 的 example 字段不完整（{'；'.join(details)}）", op_key=op_key)
            )

        for name, child in properties.items():
            if name in example:
                issues.extend(check_example_shape(child, example[name], f"{location}.{name}", op_key=op_key))
    elif isinstance(schema.get("additionalProperties"), dict) and isinstance(example, dict):
        add_props = schema["additionalProperties"]
        for ex_key, ex_val in example.items():
            issues.extend(check_example_shape(add_props, ex_val, f"{location}.{ex_key}", op_key=op_key))

    items = schema.get("items")
    if items is not None:
        if not isinstance(items, dict) or not items:
            issues.append(Issue("REQ-015", f"{location}.items 不能是空结构", op_key=op_key))
        elif isinstance(example, list):
            for index, item in enumerate(example):
                issues.extend(
                    check_example_shape(items, item, f"{location}.items[{index}]", op_key=op_key)
                )
    return issues


def check_schema_metadata(
    schema: Any,
    location: str,
    op_key: tuple[str, str] | None = None,
) -> list[Issue]:
    """请求字段的中文说明、字段级 example、嵌套与联合结构。"""
    issues: list[Issue] = []
    if not isinstance(schema, dict):
        return [Issue("REQ-016", f"{location} 必须是 schema 对象", op_key=op_key)]

    if schema.get("format") == "binary" and not schema_type_is(schema, "string"):
        issues.append(Issue("REQ-019", f"{location} 的 binary 字段 type 必须是 string", op_key=op_key))

    issues.extend(check_enum_contract(schema, location, op_key=op_key))

    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, child in properties.items():
            child_location = f"{location}.properties.{name}"
            if not isinstance(child, dict):
                issues.append(Issue("REQ-016", f"{child_location} 必须是对象", op_key=op_key))
                continue
            child_desc = child.get("description")
            if not has_chinese(child_desc):
                issues.append(Issue("REQ-018", f"{child_location} 缺少中文 description", op_key=op_key))
            elif isinstance(child_desc, str) and not description_has_business_meaning(child_desc):
                issues.append(
                    Issue(
                        "REQ-023",
                        f"{child_location} 的 description 缺少业务含义，不能只重复字段名或通用词",
                        severity="hint",
                        op_key=op_key,
                    )
                )
            if "example" not in child:
                issues.append(Issue("REQ-017", f"{child_location} 缺少字段级 example", op_key=op_key))
            issues.extend(check_schema_metadata(child, child_location, op_key=op_key))

    add_props = schema.get("additionalProperties")
    if isinstance(add_props, dict):
        add_desc = add_props.get("description")
        if not has_chinese(add_desc):
            issues.append(Issue("REQ-018", f"{location}.additionalProperties 缺少中文 description", op_key=op_key))
        elif isinstance(add_desc, str) and not description_has_business_meaning(add_desc):
            issues.append(
                Issue(
                    "REQ-023",
                    f"{location}.additionalProperties 的 description 缺少业务含义，不能只重复字段名或通用词",
                    severity="hint",
                    op_key=op_key,
                )
            )
        issues.extend(check_schema_metadata(add_props, f"{location}.additionalProperties", op_key=op_key))

    items = schema.get("items")
    if items is not None:
        if not isinstance(items, dict) or not items:
            issues.append(Issue("REQ-015", f"{location}.items 不能是空结构", op_key=op_key))
        else:
            issues.extend(check_schema_metadata(items, f"{location}.items", op_key=op_key))

    for key in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(key, [])
        if not isinstance(variants, list):
            issues.append(Issue("REQ-020", f"{location}.{key} 必须是数组", op_key=op_key))
            continue
        for index, child in enumerate(variants):
            issues.extend(check_schema_metadata(child, f"{location}.{key}[{index}]", op_key=op_key))

    return issues


def validate_media_contract(
    media: Any,
    media_key: str,
    operation_location: str,
    parameter_names: set[str],
    op_key: tuple[str, str],
) -> list[Issue]:
    """按统一规则校验单个已声明的 requestBody 媒体类型。"""
    issues: list[Issue] = []
    if not isinstance(media, dict):
        return [Issue("REQ-005", f"{operation_location}.requestBody.content.{media_key} 必须是对象", op_key=op_key)]

    schema = media.get("schema")
    if not isinstance(schema, dict) or not schema_type_is(schema, "object"):
        issues.append(Issue("REQ-005", f"{operation_location}.requestBody schema 必须是 object", op_key=op_key))
        return issues
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        issues.append(Issue("REQ-006", f"{operation_location}.requestBody schema.properties 不能为空", op_key=op_key))
        return issues
    if media_key == "multipart/form-data" and not find_binary_field(schema):
        issues.append(
            Issue(
                "REQ-007",
                f"{operation_location}.requestBody.content.multipart/form-data 必须至少声明一个 format: binary 文件字段",
                op_key=op_key,
            )
        )

    required = schema.get("required")
    if not isinstance(required, list):
        issues.append(Issue("REQ-008", f"{operation_location}.requestBody 缺少 required 数组", op_key=op_key))
    else:
        names = [name for name in required if isinstance(name, str)]
        if len(names) != len(required):
            issues.append(
                Issue("REQ-009", f"{operation_location}.requestBody.required 必须只包含字符串字段名", op_key=op_key)
            )
        if len(names) != len(set(names)):
            issues.append(Issue("REQ-010", f"{operation_location}.requestBody.required 不能包含重复字段", op_key=op_key))
        unknown = set(names) - set(properties)
        if unknown:
            issues.append(
                Issue(
                    "REQ-011",
                    f"{operation_location}.requestBody.required 包含未定义字段: {', '.join(sorted(unknown))}",
                    op_key=op_key,
                )
            )

    duplicated = parameter_names & set(properties)
    if duplicated:
        issues.append(
            Issue(
                "REQ-012",
                f"{operation_location} 的 Body 字段不能重复放入 parameters: {', '.join(sorted(duplicated))}",
                op_key=op_key,
            )
        )

    example = media.get("example")
    if not isinstance(example, dict):
        issues.append(
            Issue("REQ-022", f"{operation_location}.requestBody.content.{media_key} 缺少完整 example", op_key=op_key)
        )
    else:
        issues.extend(
            check_example_shape(schema, example, f"{operation_location}.requestBody.example", op_key=op_key)
        )

    issues.extend(check_schema_metadata(schema, f"{operation_location}.requestBody.content.{media_key}.schema", op_key=op_key))
    return issues


def validate(path: Path) -> list[Issue]:
    document, load_issues = load_document(path)
    if document is None:
        return load_issues

    issues: list[Issue] = []
    paths = document.get("paths", {})
    if not isinstance(paths, dict):
        return [Issue("PATH-001", "paths 必须是对象")]

    for route, method, operation, operation_location in iter_operations(document):
        op_key = (method.upper(), route)
        parameters = operation.get("parameters", [])
        if not isinstance(parameters, list):
            issues.append(Issue("PARAM-001", f"{operation_location}.parameters 必须是数组", op_key=op_key))
            parameters = []

        for index, parameter in enumerate(parameters):
            parameter_location = f"{operation_location}.parameters[{index}]"
            if not isinstance(parameter, dict):
                issues.append(Issue("PARAM-002", f"{parameter_location} 必须是对象", op_key=op_key))
                continue
            raw_param_desc = parameter.get("description")
            if not has_chinese(raw_param_desc):
                issues.append(Issue("PARAM-003", f"{parameter_location} 缺少中文 description", op_key=op_key))
            elif isinstance(raw_param_desc, str) and not description_has_business_meaning(raw_param_desc):
                issues.append(
                    Issue(
                        "PARAM-006",
                        f"{parameter_location} 的 description 缺少业务含义，不能只重复参数名或通用词",
                        severity="hint",
                        op_key=op_key,
                    )
                )
            schema = parameter.get("schema", {})
            if not isinstance(schema, dict):
                issues.append(Issue("PARAM-004", f"{parameter_location}.schema 必须是对象", op_key=op_key))
                continue
            if "example" not in parameter and "example" not in schema:
                issues.append(Issue("PARAM-005", f"{parameter_location} 缺少 example", op_key=op_key))
            param_desc = raw_param_desc if isinstance(raw_param_desc, str) else schema.get("description")
            has_ex = ("example" in parameter) or ("example" in schema)
            ex_val = parameter["example"] if "example" in parameter else schema.get("example")
            issues.extend(
                check_enum_contract(
                    schema,
                    parameter_location,
                    description=param_desc,
                    example=ex_val,
                    has_example=has_ex,
                    op_key=op_key,
                )
            )

        if method not in BODY_METHODS:
            continue

        request_body = operation.get("requestBody")
        if request_body is None:
            continue
        if not isinstance(request_body, dict):
            issues.append(Issue("REQ-001", f"{operation_location}.requestBody 必须是对象", op_key=op_key))
            continue
        if request_body.get("required") is not True:
            issues.append(Issue("REQ-002", f"{operation_location}.requestBody.required 必须为 true", op_key=op_key))

        content = request_body.get("content", {})
        if not isinstance(content, dict):
            issues.append(Issue("REQ-003", f"{operation_location}.requestBody.content 必须是对象", op_key=op_key))
            continue

        present_supported = [m for m in SUPPORTED_BODY_MEDIA_TYPES if isinstance(content.get(m), dict)]
        if len(present_supported) > 1:
            issues.append(
                Issue(
                    "REQ-021",
                    f"{operation_location} 同时声明了 {' 与 '.join(present_supported)}，"
                    "请核对接口是否真实支持多种请求形态，只支持一种时按真实情况删除多余形态",
                    severity="hint",
                    op_key=op_key,
                )
            )
        if not present_supported:
            issues.append(
                Issue(
                    "REQ-004",
                    f"{operation_location}.requestBody 缺少 application/json、multipart/form-data 或 application/x-www-form-urlencoded",
                    op_key=op_key,
                )
            )
            continue

        parameter_names = {
            parameter.get("name")
            for parameter in parameters
            if isinstance(parameter, dict) and isinstance(parameter.get("name"), str)
        }
        for media_key in present_supported:
            issues.extend(
                validate_media_contract(content[media_key], media_key, operation_location, parameter_names, op_key)
            )

    return issues


def main() -> int:
    return run_cli("OpenAPI 请求契约", sys.argv, validate)


if __name__ == "__main__":
    raise SystemExit(main())

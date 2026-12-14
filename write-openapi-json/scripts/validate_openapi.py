#!/usr/bin/env python3
"""校验 OpenAPI JSON 的结构契约：顶层形状、操作字段、禁止项、媒体类型。

用法:
    python3 validate_openapi.py [--json] <file.openapi.json> [更多文件...]

传多个文件时会额外比对跨文件重复路径（规则码 DUP-001）——同一接口只能在一份契约里定义。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from _openapi_common import (
    ALLOWED_APIFOX_STATUSES,
    APIFOX_STATUS_LABELS,
    DEPRECATED_COMPATIBLE_STATUSES,
    HTTP_METHODS,
    SUPPORTED_BODY_MEDIA_TYPES,
    Issue,
    find_binary_field,
    has_chinese,
    load_document,
    run_cli,
    schema_is_binary_download,
    schema_type_is,
)

FILENAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.openapi\.json$")
TOP_LEVEL_KEYS = {"openapi", "info", "tags", "paths", "webhooks", "servers"}
REQUIRED_OPERATION_KEYS = {
    "summary",
    "deprecated",
    "description",
    "tags",
    "parameters",
    "responses",
}
OPTIONAL_OPERATION_EXTENSIONS = {"x-apifox-status", "x-apifox-maintainer"}
OPERATION_KEYS = REQUIRED_OPERATION_KEYS | {"requestBody"} | OPTIONAL_OPERATION_EXTENSIONS
FORBIDDEN_KEYS = {"components", "schemas", "security", "securitySchemes", "$ref"}
AUTH_FIELD_NAMES = {
    "authorization",
    "token",
    "accesstoken",
    "xaccesstoken",
    "apikey",
    "xapikey",
    "appid",
    "appkey",
    "sign",
    "signature",
}
PRECHECK_ROUTE_RE = re.compile(r"(?:createoptions|precheck|checkcan|cancreate|options|eligibility)", re.IGNORECASE)
SOFT_BLOCK_FIELD_NAMES = {
    "can_create",
    "can_submit",
    "can_edit",
    "can_delete",
    "block_code",
    "block_reason",
    "allowed_types",
    "forced_type",
    "precheck",
}
_SECTION_HEADING_RE = re.compile(r"^#{2,6}\s+", re.MULTILINE)
_USAGE_HEADING_RE = re.compile(r"^#{2,6}\s*(?:使用场景|使用位置|调用时机|入口与调用时机|适用场景)", re.MULTILINE)
_ERR_HEADING_RE = re.compile(r"^#{2,6}\s*(?:参数校验|异常分支|校验与异常|业务阻断)", re.MULTILINE)


def collect_response_property_names(operation: dict[str, Any]) -> list[str]:
    """扫描 200 响应内的命中预检/软阻断关键词的字段名（排序返回）。"""
    responses = operation.get("responses")
    resp_200 = responses.get("200") if isinstance(responses, dict) else None
    if not isinstance(resp_200, dict):
        return []
    found: set[str] = set()
    for _, value in walk(resp_200):
        if isinstance(value, dict):
            props = value.get("properties")
            if isinstance(props, dict):
                for name in props:
                    if isinstance(name, str) and name in SOFT_BLOCK_FIELD_NAMES:
                        found.add(name)
    return sorted(found)


def check_operation_description_hints(
    route: str,
    operation: dict[str, Any],
    operation_location: str,
    op_key: tuple[str, str],
) -> list[Issue]:
    """按接口复杂度分层检查 operation.description 结构与前端接入/软阻断说明（DESC-001 hint）。"""
    op_desc = operation.get("description")
    if not isinstance(op_desc, str) or not op_desc.strip():
        return []

    has_any_section = bool(_SECTION_HEADING_RE.search(op_desc))
    has_usage_section = bool(_USAGE_HEADING_RE.search(op_desc))
    has_err_section = bool(_ERR_HEADING_RE.search(op_desc))
    soft_fields = collect_response_property_names(operation)
    is_precheck_like = bool(soft_fields) or bool(PRECHECK_ROUTE_RE.search(route))

    if is_precheck_like:
        has_usage_detail = has_usage_section or any(
            kw in op_desc for kw in ("入口", "页面", "调用时机", "重调", "缓存")
        )
        has_soft_block_detail = (not soft_fields) or any(
            kw in op_desc for kw in ("阻断", "block_code", "can_create", "can_", "HTTP 200", "200")
        )
        if not has_usage_detail or not has_soft_block_detail:
            field_note = f"（检测到预检/软阻断字段: {', '.join(soft_fields)}）" if soft_fields else "（命中预检类路径）"
            return [
                Issue(
                    "DESC-001",
                    f"{operation_location}.description{field_note} 建议补齐「### 使用场景与调用时机」"
                    "（入口×传参矩阵、何时触发/重调、不负责什么）及 HTTP 200 业务软阻断前端处理说明",
                    severity="hint",
                    op_key=op_key,
                )
            ]
        return []

    if not has_any_section:
        return [
            Issue(
                "DESC-001",
                f"{operation_location}.description 建议按固定 Markdown 小节组织"
                "（### 业务说明 / ### 使用场景与调用时机 / ### 前置依赖 / ### 参数校验与异常分支）",
                severity="hint",
                op_key=op_key,
            )
        ]

    missing_sections: list[str] = []
    if not has_usage_section:
        missing_sections.append("### 使用场景与调用时机")
    if not has_err_section:
        missing_sections.append("### 参数校验与异常分支")
    if missing_sections:
        return [
            Issue(
                "DESC-001",
                f"{operation_location}.description 缺少推荐小节: {', '.join(missing_sections)}",
                severity="hint",
                op_key=op_key,
            )
        ]
    return []


def walk(value: Any, location: str = "$"):
    """产出每个嵌套值与它的 JSON 位置。"""
    yield location, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from walk(child, f"{location}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk(child, f"{location}[{index}]")


def check_binary_type(schema: Any, location: str, op_key: tuple[str, str] | None = None) -> list[Issue]:
    if (
        isinstance(schema, dict)
        and schema.get("format") == "binary"
        and not schema_type_is(schema, "string")
    ):
        return [Issue("MP-005", f"{location} 的 binary 字段 type 必须是 string", op_key=op_key)]
    return []


def normalize_field_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").strip().lower())


def collect_auth_property_issues(
    node: Any,
    location: str,
    op_key: tuple[str, str],
    code: str,
    severity: str,
    message_tpl: str,
) -> list[Issue]:
    """在限定子树（requestBody 或 responses）内检查疑似鉴权/凭据字段名。"""
    issues: list[Issue] = []
    for loc, value in walk(node, location):
        if isinstance(value, dict):
            properties = value.get("properties")
            if isinstance(properties, dict):
                for property_name in properties:
                    if normalize_field_name(property_name) in AUTH_FIELD_NAMES:
                        issues.append(
                            Issue(
                                code,
                                message_tpl.format(loc=f"{loc}.properties", name=property_name),
                                severity=severity,
                                op_key=op_key,
                            )
                        )
    return issues


def validate_multipart_media(
    media: dict[str, Any],
    operation_location: str,
    op_key: tuple[str, str] | None = None,
) -> list[Issue]:
    """multipart/form-data 请求体的结构检查。"""
    issues: list[Issue] = []
    media_location = f"{operation_location}.requestBody.content.multipart/form-data"
    schema = media.get("schema")
    if not isinstance(schema, dict):
        return [Issue("MP-001", f"{operation_location}.requestBody 必须内联 multipart/form-data schema", op_key=op_key)]
    if not schema_type_is(schema, "object"):
        return [Issue("MP-002", f"{media_location}.schema 必须是 object", op_key=op_key)]
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        return [Issue("MP-003", f"{media_location}.schema.properties 不能为空", op_key=op_key)]

    required = schema.get("required")
    if isinstance(required, list):
        unknown = [name for name in required if name not in properties]
        if unknown:
            issues.append(
                Issue(
                    "MP-004",
                    f"{media_location}.schema.required 包含未定义字段: {', '.join(str(n) for n in unknown)}",
                    op_key=op_key,
                )
            )
    if not find_binary_field(schema):
        issues.append(Issue("MP-006", f"{media_location}.schema 必须至少声明一个 format: binary 文件字段", op_key=op_key))

    for name, child in properties.items():
        child_location = f"{media_location}.schema.properties.{name}"
        if not isinstance(child, dict):
            issues.append(Issue("MP-007", f"{child_location} 必须是对象", op_key=op_key))
            continue
        issues.extend(check_binary_type(child, child_location, op_key=op_key))
        if not has_chinese(child.get("description")):
            issues.append(Issue("MP-008", f"{child_location} 缺少中文 description", op_key=op_key))
        example = child.get("example")
        if example is None or example == "" or example == [] or example == {}:
            issues.append(Issue("MP-009", f"{child_location} 缺少非空 example", op_key=op_key))

    if not isinstance(media.get("example"), dict):
        issues.append(Issue("MP-010", f"{media_location} 缺少媒体类型级 example", op_key=op_key))
    return issues


def validate(path: Path) -> list[Issue]:
    issues: list[Issue] = []

    if not FILENAME_PATTERN.fullmatch(path.name):
        issues.append(
            Issue("NAME-001", "文件名必须是表达业务范围的 kebab-case，并以 .openapi.json 结尾")
        )

    document, load_issues = load_document(path)
    if document is None:
        return issues + load_issues

    actual_keys = set(document)
    missing_keys = TOP_LEVEL_KEYS - actual_keys
    extra_keys = actual_keys - TOP_LEVEL_KEYS
    if missing_keys:
        issues.append(Issue("TOP-001", f"缺少顶层字段: {', '.join(sorted(missing_keys))}"))
    if extra_keys:
        issues.append(
            Issue("TOP-002", f"存在不符合固定格式的顶层字段: {', '.join(sorted(extra_keys))}")
        )

    if document.get("openapi") != "3.1.0":
        issues.append(Issue("VER-001", 'openapi 必须为 "3.1.0"'))
    if document.get("webhooks") != {}:
        issues.append(Issue("HOOK-001", "webhooks 必须为空对象"))
    if document.get("servers") != []:
        issues.append(Issue("SRV-001", "servers 必须为空数组"))

    info = document.get("info")
    if not isinstance(info, dict):
        issues.append(Issue("INFO-001", "info 必须是对象"))
    else:
        for key in ("title", "description", "version"):
            if not isinstance(info.get(key), str) or not info[key].strip():
                issues.append(Issue("INFO-002", f"info.{key} 必须是非空字符串"))

    tags = document.get("tags")
    if not isinstance(tags, list) or not tags:
        issues.append(Issue("TAG-001", "tags 必须是非空数组"))

    for location, value in walk(document):
        if isinstance(value, dict):
            for key in sorted(FORBIDDEN_KEYS.intersection(value)):
                issues.append(Issue("FORBID-001", f"{location} 禁止包含字段 {key}"))

    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        issues.append(Issue("PATH-001", "paths 必须是非空对象"))
        return issues

    operation_count = 0
    for route, path_item in paths.items():
        if not isinstance(route, str) or not route.startswith("/"):
            issues.append(Issue("PATH-002", f"无效接口路径: {route}"))
            continue
        if not isinstance(path_item, dict) or not path_item:
            issues.append(Issue("PATH-003", f"paths.{route} 必须包含 HTTP 操作"))
            continue

        for method, operation in path_item.items():
            operation_location = f"paths.{route}.{method}"
            op_key = (method.upper(), route)
            if method not in HTTP_METHODS:
                issues.append(Issue("METHOD-001", f"{operation_location} 不是支持的 HTTP 操作", op_key=op_key))
                continue
            operation_count += 1
            if not isinstance(operation, dict):
                issues.append(Issue("OP-000", f"{operation_location} 必须是对象", op_key=op_key))
                continue

            operation_keys = set(operation)
            missing = REQUIRED_OPERATION_KEYS - operation_keys
            extra = operation_keys - OPERATION_KEYS
            if missing:
                issues.append(
                    Issue("OP-001", f"{operation_location} 缺少字段: {', '.join(sorted(missing))}", op_key=op_key)
                )
            if extra:
                issues.append(
                    Issue("OP-002", f"{operation_location} 存在不符合固定格式的字段: {', '.join(sorted(extra))}", op_key=op_key)
                )

            if not isinstance(operation.get("summary"), str) or not operation["summary"].strip():
                issues.append(Issue("OP-003", f"{operation_location}.summary 必须是非空字符串", op_key=op_key))
            if not isinstance(operation.get("description"), str) or not operation["description"].strip():
                issues.append(Issue("OP-004", f"{operation_location}.description 必须是非空字符串", op_key=op_key))
            deprecated = operation.get("deprecated")
            if deprecated is not True:
                issues.extend(check_operation_description_hints(route, operation, operation_location, op_key))
            if not isinstance(deprecated, bool):
                issues.append(Issue("OP-005", f"{operation_location}.deprecated 必须是布尔值 (true/false)", op_key=op_key))
            elif deprecated is True:
                op_desc = operation.get("description") if isinstance(operation.get("description"), str) else ""
                if not any(kw in op_desc.lower() for kw in ("废弃", "替代", "deprecated", "下线")):
                    issues.append(
                        Issue(
                            "OP-008",
                            f"{operation_location} 已标记 deprecated: true，description 须说明废弃原因、生效版本或替代接口",
                            op_key=op_key,
                        )
                    )
            if not isinstance(operation.get("tags"), list) or not operation["tags"]:
                issues.append(Issue("OP-006", f"{operation_location}.tags 必须是非空数组", op_key=op_key))
            if "x-apifox-status" in operation:
                apifox_status = operation.get("x-apifox-status")
                if not isinstance(apifox_status, str) or apifox_status not in APIFOX_STATUS_LABELS:
                    allowed = ", ".join(ALLOWED_APIFOX_STATUSES)
                    issues.append(
                        Issue(
                            "OP-009",
                            f"{operation_location}.x-apifox-status 取值 {apifox_status!r} 非法，仅允许: {allowed}",
                            op_key=op_key,
                        )
                    )
                elif isinstance(deprecated, bool):
                    if deprecated and apifox_status not in DEPRECATED_COMPATIBLE_STATUSES:
                        issues.append(
                            Issue(
                                "OP-009",
                                f"{operation_location} 已标记 deprecated: true，x-apifox-status 应为 deprecated 或 obsolete（当前为 {apifox_status!r}）",
                                op_key=op_key,
                            )
                        )
                    elif not deprecated and apifox_status in DEPRECATED_COMPATIBLE_STATUSES:
                        issues.append(
                            Issue(
                                "OP-009",
                                f"{operation_location} 为非废弃接口（deprecated: false），x-apifox-status 不得为 {apifox_status!r}",
                                op_key=op_key,
                            )
                        )
            if "x-apifox-maintainer" in operation:
                maintainer = operation.get("x-apifox-maintainer")
                if not isinstance(maintainer, str) or not maintainer.strip():
                    issues.append(
                        Issue(
                            "OP-010",
                            f"{operation_location}.x-apifox-maintainer 必须是非空字符串（对应 Apifox 成员昵称或用户名）",
                            op_key=op_key,
                        )
                    )
            parameters = operation.get("parameters")
            if not isinstance(parameters, list):
                issues.append(Issue("OP-007", f"{operation_location}.parameters 必须是数组", op_key=op_key))
            else:
                for idx, param in enumerate(parameters):
                    if isinstance(param, dict) and param.get("in") in {"header", "query", "cookie"}:
                        if normalize_field_name(param.get("name")) in AUTH_FIELD_NAMES:
                            issues.append(
                                Issue(
                                    "AUTH-001",
                                    f"$.{operation_location}.parameters[{idx}] 禁止包含鉴权参数 {param.get('name')}",
                                    op_key=op_key,
                                )
                            )

            responses = operation.get("responses")
            if not isinstance(responses, dict) or set(responses) != {"200"}:
                issues.append(Issue("RESP-001", f"{operation_location}.responses 只能包含 200", op_key=op_key))
            else:
                response = responses["200"]
                content = response.get("content") if isinstance(response, dict) else None
                media = content.get("application/json") if isinstance(content, dict) else None
                has_json = isinstance(media, dict) and bool({"schema", "example"} & set(media))
                has_binary = isinstance(content, dict) and any(
                    isinstance(mobj, dict) and schema_is_binary_download(mobj.get("schema"))
                    for mobj in content.values()
                )
                if has_binary and not has_json:
                    issues.append(
                        Issue(
                            "RESP-003",
                            f"{operation_location}.responses.200 返回二进制下载流，请确认代码确实直接输出文件流而非 JSON 包装",
                            severity="hint",
                            op_key=op_key,
                        )
                    )
                elif not has_json:
                    issues.append(
                        Issue(
                            "RESP-002",
                            f"{operation_location}.responses.200 必须内联 application/json schema 或 example",
                            op_key=op_key,
                        )
                    )
                if isinstance(response, dict):
                    issues.extend(
                        collect_auth_property_issues(
                            response,
                            f"$.{operation_location}.responses.200",
                            op_key,
                            "AUTH-003",
                            "hint",
                            "{loc} 包含类似鉴权凭据的响应字段 {name}，如属认证返回或配置实体字段请确认无脱敏隐患",
                        )
                    )

            request_body = operation.get("requestBody")
            if request_body is None:
                continue
            content = request_body.get("content") if isinstance(request_body, dict) else None
            content = content if isinstance(content, dict) else {}
            if not isinstance(request_body, dict) or request_body.get("required") is not True:
                issues.append(Issue("BODY-001", f"{operation_location}.requestBody.required 必须为 true", op_key=op_key))

            issues.extend(
                collect_auth_property_issues(
                    request_body,
                    f"$.{operation_location}.requestBody",
                    op_key,
                    "AUTH-002",
                    "error",
                    "{loc} 禁止包含鉴权字段 {name}",
                )
            )

            present_supported = [m for m in SUPPORTED_BODY_MEDIA_TYPES if m in content]
            if len(present_supported) > 1:
                issues.append(
                    Issue(
                        "BODY-005",
                        f"{operation_location} 同时声明了 {' 与 '.join(present_supported)}，"
                        "请核对接口是否真实支持多种请求形态，只支持一种时按真实情况删除多余形态",
                        severity="hint",
                        op_key=op_key,
                    )
                )

            if not present_supported:
                issues.append(
                    Issue(
                        "BODY-004",
                        f"{operation_location}.requestBody 必须内联 application/json、multipart/form-data 或 application/x-www-form-urlencoded schema",
                        op_key=op_key,
                    )
                )
                continue

            for media_type in present_supported:
                media_obj = content[media_type]
                if media_type == "application/json":
                    if not isinstance(media_obj, dict) or not isinstance(media_obj.get("schema"), dict):
                        issues.append(
                            Issue("BODY-002", f"{operation_location}.requestBody 必须内联 application/json schema", op_key=op_key)
                        )
                elif media_type == "multipart/form-data":
                    if isinstance(media_obj, dict):
                        issues.extend(validate_multipart_media(media_obj, operation_location, op_key=op_key))
                    else:
                        issues.append(
                            Issue("BODY-003", f"{operation_location}.requestBody 必须内联 multipart/form-data schema", op_key=op_key)
                        )
                elif media_type == "application/x-www-form-urlencoded":
                    if not isinstance(media_obj, dict) or not isinstance(media_obj.get("schema"), dict):
                        issues.append(
                            Issue(
                                "BODY-007",
                                f"{operation_location}.requestBody 必须内联 application/x-www-form-urlencoded schema",
                                op_key=op_key,
                            )
                        )
                    else:
                        issues.append(
                            Issue(
                                "BODY-006",
                                f"{operation_location} 使用 application/x-www-form-urlencoded 表单提交，请确认代码确实接收表单而非 JSON",
                                severity="hint",
                                op_key=op_key,
                            )
                        )

    if operation_count == 0:
        issues.append(Issue("OPS-001", "paths 中没有可用的 HTTP 操作"))

    return issues


def main() -> int:
    return run_cli("OpenAPI 结构", sys.argv, validate, cross_file=True)


if __name__ == "__main__":
    raise SystemExit(main())

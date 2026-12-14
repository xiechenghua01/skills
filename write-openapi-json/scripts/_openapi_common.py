#!/usr/bin/env python3
"""三个 OpenAPI 校验脚本共用的解析、判定与命令行输出。

只放「多个脚本都要用」的东西，不放业务规则：
- 文档读取与顶层形状校验
- 中文字符、类型数组、binary 字段等通用判定
- 统一的 Issue 结构、文本 / JSON 输出、退出码

退出码约定：0 通过 / 1 有问题 / 2 用法或文件错误。
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

CHINESE = re.compile(r"[\u3400-\u9fff]")
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
SUPPORTED_BODY_MEDIA_TYPES = (
    "application/json",
    "multipart/form-data",
    "application/x-www-form-urlencoded",
)
# 结构/解析红线不允许通过白名单静默屏蔽
NON_WAIVABLE_CODES = {"FILE-001", "FILE-002", "JSON-001", "JSON-002", "ROOT-001", "DUP-001", "FORBID-001"}
VERSION_TAG_RE = re.compile(r"^v\d+(?:\.\d+)+$")
LEADING_API_SEG_RE = re.compile(r"^(?:api|v\d+)$", re.IGNORECASE)
TOP_LEVEL_ORDER = ("openapi", "info", "tags", "paths", "webhooks", "servers")
APIFOX_STATUS_LABELS: dict[str, str] = {
    "developing": "开发中",
    "integrating": "联调中",
    "testing": "测试中",
    "released": "已发布",
    "deprecated": "将废弃",
    "exception": "有异常",
    "obsolete": "已废弃",
}
ALLOWED_APIFOX_STATUSES = tuple(APIFOX_STATUS_LABELS.keys())
DEPRECATED_COMPATIBLE_STATUSES = {"deprecated", "obsolete"}


class DuplicateKeyError(ValueError):
    """在严格解析 JSON 时发现同层存在重复键。"""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"JSON 存在重复键 {key!r}，普通解析会静默覆盖前置定义")


def strict_json_loads(raw: str, source: str = "<string>") -> Any:
    """解析 JSON 并在任意层级发现重复键时抛出 DuplicateKeyError。"""

    def check_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise DuplicateKeyError(key)
            obj[key] = value
        return obj

    return json.loads(raw, object_pairs_hook=check_pairs)


def dump_openapi_json(data: Any) -> str:
    """按项目规范输出 UTF-8 两空格缩进且末尾带换行的 JSON 文本。"""
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def is_version_tag(tag: str) -> bool:
    return bool(VERSION_TAG_RE.match(tag.strip()))


def primary_business_tag(operation: dict[str, Any]) -> str:
    """返回用于 Apifox 目录分组的业务首标签；不把版本标签当目录。"""
    tags = operation.get("tags") or []
    for tag in tags:
        if isinstance(tag, str) and tag.strip() and not is_version_tag(tag):
            return tag.strip()
    return str(tags[0]).strip() if tags else "default"


def route_controller_prefix(route: str) -> str:
    """提取路径的一级控制器/资源前缀（跳过开头的 api / vN 版本段），保留原始大小写。"""
    segs = [s for s in route.strip().split("/") if s]
    while len(segs) > 1 and LEADING_API_SEG_RE.fullmatch(segs[0]):
        segs = segs[1:]
    if not segs:
        return "/"
    return f"/{segs[0]}"


def module_top_domain(modules_dir: Path, contract_path: Path) -> str:
    """返回契约文件在 modules/ 下的顶级模块目录；平铺文件退回为去后缀文件名。"""
    rel = contract_path.resolve().relative_to(modules_dir.resolve())
    if len(rel.parts) >= 2:
        return rel.parts[0]
    name = rel.name
    return name[:-13] if name.endswith(".openapi.json") else rel.stem


def merge_operation_tags(
    existing_op: dict[str, Any],
    incoming_op: dict[str, Any],
    batch_tag: str | None = None,
    retag_primary: bool = False,
) -> tuple[list[str], str | None]:
    """修订已有接口时锁定原业务目录 tags[0] 并并集保留所有历史与新增版本标签。

    返回 (合并后的 tags 列表, 被拦截忽略的冲突主目录标签或 None)。
    """
    existing_tags = [t.strip() for t in (existing_op.get("tags") or []) if isinstance(t, str) and t.strip()]
    incoming_tags = [t.strip() for t in (incoming_op.get("tags") or []) if isinstance(t, str) and t.strip()]

    existing_non_ver = [t for t in existing_tags if not is_version_tag(t)]
    incoming_non_ver = [t for t in incoming_tags if not is_version_tag(t)]
    existing_primary = existing_non_ver[0] if existing_non_ver else (existing_tags[0] if existing_tags else "default")
    incoming_primary = incoming_non_ver[0] if incoming_non_ver else ""

    ignored_primary: str | None = None
    if retag_primary and incoming_primary:
        chosen_non_ver = list(dict.fromkeys(incoming_non_ver))
    else:
        chosen_non_ver = list(dict.fromkeys(existing_non_ver or [existing_primary]))
        if incoming_primary and incoming_primary != existing_primary and incoming_primary != "default":
            ignored_primary = incoming_primary

    merged_versions: list[str] = []
    for src in (existing_tags, incoming_tags, [batch_tag] if batch_tag else []):
        for tag in src:
            if not isinstance(tag, str):
                continue
            cleaned = tag.strip()
            if not cleaned:
                continue
            if cleaned in merged_versions or cleaned in chosen_non_ver:
                continue
            if is_version_tag(cleaned) or cleaned == (batch_tag or "").strip():
                merged_versions.append(cleaned)

    merged = chosen_non_ver + merged_versions
    return (merged or ["default"]), ignored_primary


def match_controller_split_exception(
    prefix: str, exceptions: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """检查 CTRL-001 控制器跨目录拆分是否在 validation_exceptions 中显式豁免。"""
    if not exceptions:
        return None
    norm = prefix.rstrip("/") or "/"
    candidates = (norm, "/") if norm == "/" else (norm, norm + "/")
    for rule in exceptions:
        if "CTRL-001" not in rule["codes"]:
            continue
        if rule["method"] not in ("*", ""):
            continue
        if any(fnmatch.fnmatchcase(cand, rule["path"]) for cand in candidates):
            return rule
    return None


def find_controller_prefix_splits(
    modules_dir: Path,
    documents: dict[Path, dict[str, Any]],
    exceptions: list[dict[str, Any]] | None = None,
) -> tuple[list[Issue], set[int]]:
    """检查同一控制器 URL 一级前缀是否散落在 2 个及以上顶层模块目录中。"""
    groups: dict[str, dict[str, Any]] = {}
    for file_path, document in sorted(documents.items(), key=lambda kv: str(kv[0])):
        domain = module_top_domain(modules_dir, file_path)
        rel_file = str(file_path.resolve().relative_to(modules_dir.resolve()))
        for route, method, _, _ in iter_operations(document):
            prefix = route_controller_prefix(route)
            bucket = groups.setdefault(prefix.lower(), {"display": prefix, "domains": {}})
            bucket["domains"].setdefault(domain, set()).add(rel_file)

    issues: list[Issue] = []
    matched_rule_ids: set[int] = set()
    for norm_key in sorted(groups):
        bucket = groups[norm_key]
        domains_map: dict[str, set[str]] = bucket["domains"]
        if len(domains_map) <= 1:
            continue
        prefix = bucket["display"]
        detail = "；".join(
            f"{dom} ({', '.join(sorted(files))})"
            for dom, files in sorted(domains_map.items())
        )
        msg = (
            f"控制器前缀 '{prefix}' 分散在 {len(domains_map)} 个顶层模块目录 ({detail})，"
            "须收拢到同一控制器/稳定业务域目录下，或在 project.json 登记 CTRL-001 例外"
        )
        rule = match_controller_split_exception(prefix, exceptions)
        if rule is not None:
            matched_rule_ids.add(id(rule))
            issues.append(
                Issue(
                    "CTRL-001",
                    f"{msg} [已豁免: {rule['reason']}]",
                    severity="waived",
                    op_key=("*", prefix),
                )
            )
        else:
            issues.append(Issue("CTRL-001", msg, severity="error", op_key=("*", prefix)))
    return issues, matched_rule_ids


def find_duplicate_operations(
    documents: dict[Any, dict[str, Any]],
) -> list[tuple[str, str, list[str]]]:
    """跨文档检查 (METHOD, path) 重复定义，返回排序后的冲突列表。"""
    seen: dict[tuple[str, str], list[str]] = {}
    for file_key, document in documents.items():
        for route, method, _, _ in iter_operations(document):
            seen.setdefault((method.upper(), route), []).append(str(file_key))
    return [
        (method, route, files)
        for (method, route), files in sorted(seen.items())
        if len(files) > 1
    ]


def index_project_operations(
    documents: dict[Any, dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """建立跨文件唯一索引 (METHOD, path) -> {file, operation}。"""
    dups = find_duplicate_operations(documents)
    if dups:
        summary = "；".join(f"{m} {r} ({len(fs)} 处)" for m, r, fs in dups)
        raise ValueError(f"存在跨文件重复接口，须先完成唯一归属去重: {summary}")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for file_key, document in documents.items():
        for route, method, operation, _ in iter_operations(document):
            index[(method.upper(), route)] = {
                "file": str(file_key),
                "operation": operation,
            }
    return index


def build_openapi_wrapper(
    base_doc: dict[str, Any],
    title: str,
    description: str,
    version: str,
    paths: dict[str, Any],
) -> dict[str, Any]:
    """构建符合格式规范六字段顺序的 OpenAPI 3.1 包装对象。"""
    used_tags: list[str] = []
    seen_tags: set[str] = set()
    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for method, op in path_item.items():
            if method in HTTP_METHODS and isinstance(op, dict):
                for tag in op.get("tags") or []:
                    if isinstance(tag, str) and tag not in seen_tags:
                        seen_tags.add(tag)
                        used_tags.append(tag)
    orig_tag_map = {
        t["name"]: t
        for t in (base_doc.get("tags") or [])
        if isinstance(t, dict) and isinstance(t.get("name"), str)
    }
    top_tags = [orig_tag_map.get(t, {"name": t}) for t in used_tags]
    return {
        "openapi": base_doc.get("openapi", "3.1.0"),
        "info": {
            "title": title,
            "description": description,
            "version": version,
        },
        "tags": top_tags or [{"name": "default"}],
        "paths": paths,
        "webhooks": base_doc.get("webhooks", {}),
        "servers": base_doc.get("servers", []),
    }


class Issue:
    """一条校验结果。code 稳定可引用，message 里已包含 JSON 位置。"""

    __slots__ = ("code", "message", "severity", "op_key")

    def __init__(
        self,
        code: str,
        message: str,
        severity: str = "error",
        op_key: tuple[str, str] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.severity = severity
        self.op_key = op_key

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "severity": self.severity}


_OP_LOC_RE = re.compile(r"(?:^|\$\.)paths\.(\/[^.\s]*)\.(get|put|post|delete|options|head|patch|trace)(?:\.|$)")


def infer_op_key(issue: Issue) -> tuple[str, str] | None:
    """优先取显式 op_key，必要时从定位消息反推 (METHOD, path)。"""
    if issue.op_key is not None:
        return issue.op_key
    m = _OP_LOC_RE.search(issue.message)
    if m:
        return (m.group(2).upper(), m.group(1))
    return None


def find_project_config_for_contract(contract_path: Path) -> Path | None:
    """沿父目录向上最多 4 层查找最近的 project.json（止步于仓库边界）。"""
    cur = contract_path.resolve().parent
    for _ in range(5):
        candidate = cur / "project.json"
        if candidate.is_file():
            return candidate
        if (cur / ".git").exists() or cur.parent == cur:
            break
        cur = cur.parent
    return None


def parse_validation_exceptions(raw_items: Any) -> list[dict[str, Any]]:
    """规范化 validation_exceptions 规则数组；结构红线永不可豁免。"""
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        codes = [
            str(c).strip()
            for c in (item.get("codes") or [])
            if isinstance(c, str) and str(c).strip() and str(c).strip() not in NON_WAIVABLE_CODES
        ]
        path_pat = str(item.get("path") or "").strip()
        if not codes or not path_pat:
            continue
        out.append(
            {
                "method": str(item.get("method") or "*").strip().upper(),
                "path": path_pat,
                "codes": set(codes),
                "reason": str(item.get("reason") or "已在项目配置登记合法契约例外").strip(),
            }
        )
    return out


def load_validation_exceptions(
    project_dir: Path | None = None,
    exceptions_file: Path | None = None,
) -> list[dict[str, Any]]:
    """读取项目或外部文件中的 validation_exceptions 白名单。"""
    source: Path | None = None
    if exceptions_file is not None:
        source = exceptions_file
    elif project_dir is not None:
        candidate = project_dir / "project.json"
        if candidate.is_file():
            source = candidate
    if source is None or not source.is_file():
        return []
    payload = strict_json_loads(source.read_text(encoding="utf-8"), str(source))
    if isinstance(payload, list):
        return parse_validation_exceptions(payload)
    if isinstance(payload, dict):
        return parse_validation_exceptions(payload.get("validation_exceptions"))
    return []


def match_validation_exception(
    issue: Issue, exceptions: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """命中白名单时返回对应规则条目；结构红线永不豁免。"""
    if issue.severity != "error" or issue.code in NON_WAIVABLE_CODES or not exceptions:
        return None
    op_key = infer_op_key(issue)
    if op_key is None:
        return None
    method, route = op_key
    for rule in exceptions:
        if issue.code not in rule["codes"]:
            continue
        rule_method = rule["method"]
        if rule_method != "*" and rule_method != method:
            continue
        if fnmatch.fnmatchcase(route, rule["path"]):
            return rule
    return None


def apply_validation_exceptions(
    issues: list[Issue], exceptions: list[dict[str, Any]]
) -> list[Issue]:
    """将白名单命中的错误降级为 severity='waived' 并附上原因。"""
    if not exceptions:
        return issues
    for issue in issues:
        matched = match_validation_exception(issue, exceptions)
        if matched is not None:
            issue.severity = "waived"
            reason = matched["reason"]
            if "[已豁免:" not in issue.message:
                issue.message = f"{issue.message} [已豁免: {reason}]"
    return issues


def schema_is_binary_download(schema: Any) -> bool:
    """判断响应 schema 是否显式描述二进制文件下载流。"""
    return isinstance(schema, dict) and schema.get("format") == "binary" and schema_type_is(schema, "string")


def parse_cli_flags(args: list[str]) -> tuple[bool, Path | None, Path | None, bool, list[str]]:
    """解析通用校验脚本参数，保持位置文件参数兼容。"""
    as_json = False
    no_exceptions = False
    project_dir: Path | None = None
    exceptions_file: Path | None = None
    files: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--json":
            as_json = True
        elif tok == "--no-exceptions":
            no_exceptions = True
        elif tok == "--project-dir" and i + 1 < len(args):
            project_dir = Path(args[i + 1]).expanduser().resolve()
            i += 1
        elif tok == "--exceptions" and i + 1 < len(args):
            exceptions_file = Path(args[i + 1]).expanduser().resolve()
            i += 1
        elif tok.startswith("--project-dir="):
            project_dir = Path(tok.split("=", 1)[1]).expanduser().resolve()
        elif tok.startswith("--exceptions="):
            exceptions_file = Path(tok.split("=", 1)[1]).expanduser().resolve()
        else:
            files.append(tok)
        i += 1
    return as_json, project_dir, exceptions_file, no_exceptions, files


def has_chinese(value: Any) -> bool:
    return isinstance(value, str) and bool(CHINESE.search(value))


# 只重复字段名或这些通用词的说明，等于没写业务含义。
GENERIC_WORDS = (
    "字段", "参数", "名称", "类型", "数据", "返回", "响应", "信息",
    "内容", "对象", "数组", "列表", "字符串", "整数", "数字", "数值", "枚举", "布尔",
)
_UNSET = object()


def description_has_business_meaning(description: str) -> bool:
    """去掉通用词后仍剩至少两个字，才算说明了业务含义。"""
    remaining = re.sub(r"[^\u3400-\u9fff]", "", description)
    for word in GENERIC_WORDS:
        remaining = remaining.replace(word, "")
    return len(remaining) >= 2


def _enum_value_in_description(value: Any, description: str) -> bool:
    """检查单个非空/非布尔枚举值是否在中文 description 中有对应提及。"""
    if isinstance(value, str):
        if value == "":
            return '""' in description or "空" in description
        pattern = rf"(?<![0-9A-Za-z_]){re.escape(value)}(?![0-9A-Za-z_])"
        return bool(re.search(pattern, description))
    if isinstance(value, (int, float)):
        text = str(value)
        if text.startswith("-"):
            pattern = rf"(?<![0-9A-Za-z_]){re.escape(text)}(?![0-9A-Za-z_])"
        else:
            pattern = rf"(?<![0-9A-Za-z_-]){re.escape(text)}(?![0-9A-Za-z_])"
        return bool(re.search(pattern, description))
    return str(value) in description


def check_enum_contract(
    schema: dict[str, Any],
    location: str,
    *,
    description: Any = _UNSET,
    example: Any = _UNSET,
    has_example: bool | None = None,
    op_key: tuple[str, str] | None = None,
) -> list[Issue]:
    """校验 enum 与 example 一致性（ENUM-001）及枚举中文解释覆盖（ENUM-002）。"""
    enum_values = schema.get("enum")
    if not isinstance(enum_values, list) or not enum_values:
        return []

    issues: list[Issue] = []

    if has_example is None:
        has_ex = "example" in schema
        ex_val = schema.get("example")
    else:
        has_ex = has_example
        ex_val = None if example is _UNSET else example

    if has_ex:
        if ex_val is None and schema_type_is(schema, "null"):
            pass
        elif not any(type(v) is type(ex_val) and v == ex_val for v in enum_values):
            issues.append(
                Issue(
                    "ENUM-001",
                    f"{location} 的 example ({ex_val!r}) 不在 enum 取值范围 {enum_values!r} 内（或类型不一致）",
                    severity="error",
                    op_key=op_key,
                )
            )

    desc = schema.get("description") if description is _UNSET else description
    if isinstance(desc, str) and has_chinese(desc) and description_has_business_meaning(desc):
        missing: list[Any] = []
        for v in enum_values:
            if v is None or isinstance(v, bool):
                continue
            if not _enum_value_in_description(v, desc):
                missing.append(v)
        if missing:
            preview = ", ".join(repr(x) for x in missing[:8])
            suffix = " 等" if len(missing) > 8 else ""
            issues.append(
                Issue(
                    "ENUM-002",
                    f"{location} 的 description 未覆盖全部 enum 取值（缺少说明: {preview}{suffix}），"
                    "请核对代码枚举全集并补全中文含义",
                    severity="hint",
                    op_key=op_key,
                )
            )

    return issues


def schema_type_is(schema: dict[str, Any], expected: str) -> bool:
    """OpenAPI 3.1 的类型可以是字符串或数组（如 ["string", "null"]）。"""
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return expected in schema_type
    return schema_type == expected


def find_binary_field(schema: Any) -> bool:
    """schema 树里是否至少声明了一个 format: binary 的文件字段。"""
    if not isinstance(schema, dict):
        return False
    if schema.get("format") == "binary":
        return True
    properties = schema.get("properties")
    if isinstance(properties, dict) and any(
        find_binary_field(child) for child in properties.values()
    ):
        return True
    if find_binary_field(schema.get("items")):
        return True
    for key in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(key, [])
        if isinstance(variants, list) and any(find_binary_field(child) for child in variants):
            return True
    return False


def load_document(path: Path) -> tuple[dict[str, Any] | None, list[Issue]]:
    """读取并确认根节点是对象，且不存在重复键。失败时返回 (None, issues)。"""
    try:
        document = strict_json_loads(path.read_text(encoding="utf-8"), str(path))
    except FileNotFoundError:
        return None, [Issue("FILE-001", f"文件不存在: {path}")]
    except UnicodeDecodeError:
        return None, [Issue("FILE-002", "文件不是 UTF-8 编码，或带有 BOM")]
    except DuplicateKeyError as exc:
        return None, [Issue("JSON-002", f"发现重复键 {exc.key!r}，普通解析会静默覆盖前置定义")]
    except json.JSONDecodeError as exc:
        return None, [
            Issue("JSON-001", f"JSON 无效: 第 {exc.lineno} 行第 {exc.colno} 列: {exc.msg}")
        ]
    if not isinstance(document, dict):
        return None, [Issue("ROOT-001", "OpenAPI 文档根节点必须是对象")]
    return document, []


def iter_operations(
    document: dict[str, Any],
) -> Iterable[tuple[str, str, dict[str, Any], str]]:
    """遍历所有 HTTP 操作，产出 (路径, 方法, 操作对象, 位置描述)。"""
    paths = document.get("paths")
    if not isinstance(paths, dict):
        return
    for route, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            yield route, method, operation, f"paths.{route}.{method}"


def route_keys(document: dict[str, Any]) -> set[str]:
    """用于跨文件重复路径检查：返回 {"GET /a/b"} 形式的集合。"""
    return {f"{method.upper()} {route}" for route, method, _, _ in iter_operations(document)}


def run_cli(
    check_name: str,
    argv: list[str],
    validate_one: Callable[[Path], list[Issue]],
    cross_file: bool = False,
) -> int:
    """统一处理参数、例外豁免、输出格式与退出码。

    用法: <script> [--json] [--project-dir <dir>] [--exceptions <file>] [--no-exceptions] <file> [more files...]
    cross_file=True 时，多文件会额外比对路径冲突。
    """
    as_json, project_dir, exceptions_file, no_exceptions, file_args = parse_cli_flags(list(argv[1:]))
    if not file_args:
        print(
            f"用法: {Path(argv[0]).name} [--json] [--project-dir <dir>] [--exceptions <file>] <file.openapi.json> [更多文件...]",
            file=sys.stderr,
        )
        return 2

    files = [Path(a).expanduser().resolve() for a in file_args]
    explicit_exceptions = (
        [] if no_exceptions else load_validation_exceptions(project_dir=project_dir, exceptions_file=exceptions_file)
    )
    cached_auto: dict[Path, list[dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    seen: dict[str, str] = {}

    for path in files:
        issues = validate_one(path)

        if cross_file:
            document, _ = load_document(path)
            if document is not None:
                for key in sorted(route_keys(document)):
                    if key in seen and seen[key] != str(path):
                        issues.append(
                            Issue(
                                "DUP-001",
                                f"路径冲突：{key} 同时出现在 {seen[key]} 与 {path}，"
                                f"同一接口只能在一份契约里定义",
                            )
                        )
                    else:
                        seen[key] = str(path)

        if not no_exceptions:
            if explicit_exceptions:
                apply_validation_exceptions(issues, explicit_exceptions)
            elif project_dir is None and exceptions_file is None:
                cfg_path = find_project_config_for_contract(path)
                if cfg_path is not None:
                    if cfg_path not in cached_auto:
                        cached_auto[cfg_path] = load_validation_exceptions(exceptions_file=cfg_path)
                    apply_validation_exceptions(issues, cached_auto[cfg_path])

        results.append(
            {
                "file": str(path),
                "ok": not any(i.severity == "error" for i in issues),
                "issues": [i.as_dict() for i in issues],
            }
        )

    ok = all(r["ok"] for r in results)

    if as_json:
        print(
            json.dumps(
                {"check": check_name, "ok": ok, "files": results},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for result in results:
            errors = [i for i in result["issues"] if i["severity"] == "error"]
            waived = [i for i in result["issues"] if i["severity"] == "waived"]
            hints = [i for i in result["issues"] if i["severity"] == "hint"]
            if errors:
                # 失败信息必须落在 stdout：多数 Agent 只采集 stdout，写 stderr 等于没报错。
                print(f"{check_name} 校验失败: {result['file']}")
                for item in errors:
                    print(f"- [{item['code']}] {item['message']}")
                print(f"问题总数: {len(errors)}")
            else:
                suffix = f"（已豁免 {len(waived)} 项）" if waived else ""
                print(f"{check_name} 校验通过: {result['file']}{suffix}")
            for item in waived:
                print(f"已豁免: [{item['code']}] {item['message']}")
            for item in hints:
                print(f"提示: [{item['code']}] {item['message']}")

    return 0 if ok else 1


def format_apifox_status_label(status: str | None) -> str:
    """将 Apifox 状态标识格式化为「中文 (code)」；空值返回空字符串。"""
    code = str(status or "").strip()
    if not code:
        return ""
    zh = APIFOX_STATUS_LABELS.get(code)
    return f"{zh} ({code})" if zh else code


def default_maintainer_profile_path() -> Path:
    """返回本机个人默认责任人配置文件路径（不放在技能目录或契约仓中）。"""
    override = os.environ.get("WRITE_OPENAPI_PROFILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "write-openapi-json" / "profile.json"


def load_maintainer_profile(profile_path: Path | None = None) -> dict[str, Any]:
    path = profile_path or default_maintainer_profile_path()
    if not path.exists():
        return {}
    try:
        data = strict_json_loads(path.read_text(encoding="utf-8"), str(path))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def get_default_maintainer(profile_path: Path | None = None) -> str | None:
    val = load_maintainer_profile(profile_path).get("x-apifox-maintainer")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def save_maintainer_profile(maintainer: str, profile_path: Path | None = None) -> Path:
    cleaned = maintainer.strip()
    if not cleaned:
        raise ValueError("x-apifox-maintainer 不能为空")
    path = profile_path or default_maintainer_profile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = load_maintainer_profile(path)
    payload["x-apifox-maintainer"] = cleaned
    payload["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    path.write_text(dump_openapi_json(payload), encoding="utf-8")
    return path

#!/usr/bin/env python3
"""跨文件语义级前后对照（old -> new）与面向前端 Agent 的联调增量包生成。

提供三类核心能力，全部仅使用 Python 标准库：
1. 字段级旧→新精确 Diff（参数、请求体、响应体、枚举、必填、字段说明、操作 description 段落）
2. 基于任意两个 Git 引用或当前工作区的跨文件语义对比
3. 导出面向前端 AI Agent 的紧凑联调包：diff.md + diff.json + changed-ops.openapi.json + sync-meta.json
"""

from __future__ import annotations

import difflib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from _openapi_common import (
    build_openapi_wrapper,
    dump_openapi_json,
    format_apifox_status_label,
    index_project_operations,
    primary_business_tag,
)


def _short_val(value: Any, max_len: int = 100) -> str:
    if value is None:
        return "（无）"
    if isinstance(value, str):
        compact = " ".join(value.split())
        if len(compact) > max_len:
            return repr(compact[: max_len - 1] + "…")
        return repr(compact)
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(raw) > max_len:
        return raw[: max_len - 1] + "…"
    return raw


def flatten_schema_props(schema: Any, prefix: str = "") -> dict[str, dict[str, Any]]:
    """展平内联 schema 字段及元属性，便于对比字段增删改与说明变更。"""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(schema, dict):
        return out
    props = schema.get("properties")
    req_set = set(schema.get("required") or [])
    if isinstance(props, dict):
        for name, child in props.items():
            fpath = f"{prefix}.{name}" if prefix else name
            if isinstance(child, dict):
                out[fpath] = {
                    "type": child.get("type"),
                    "required": name in req_set,
                    "enum": child.get("enum"),
                    "format": child.get("format"),
                    "const": child.get("const"),
                    "description": child.get("description"),
                    "example": child.get("example"),
                }
                out.update(flatten_schema_props(child, fpath))
    add_props = schema.get("additionalProperties")
    if isinstance(add_props, dict):
        add_prefix = f"{prefix}{{*}}" if prefix else "{*}"
        out[add_prefix] = {
            "type": add_props.get("type"),
            "required": False,
            "enum": add_props.get("enum"),
            "format": add_props.get("format"),
            "const": add_props.get("const"),
            "description": add_props.get("description"),
            "example": add_props.get("example"),
        }
        out.update(flatten_schema_props(add_props, add_prefix))
    items = schema.get("items")
    if isinstance(items, dict):
        out.update(flatten_schema_props(items, f"{prefix}[]"))
    for comb in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(comb)
        if isinstance(variants, list):
            for idx, variant in enumerate(variants):
                out.update(flatten_schema_props(variant, f"{prefix}.{comb}[{idx}]" if prefix else f"{comb}[{idx}]"))
    return out


def _param_props(param: dict[str, Any]) -> dict[str, Any]:
    sch = param.get("schema") if isinstance(param.get("schema"), dict) else {}
    return {
        "required": bool(param.get("required", False)),
        "type": sch.get("type"),
        "enum": sch.get("enum"),
        "format": sch.get("format"),
        "const": sch.get("const"),
        "description": param.get("description") if param.get("description") is not None else sch.get("description"),
        "example": param.get("example") if param.get("example") is not None else sch.get("example"),
    }


def _diff_attr_dict(old_meta: dict[str, Any], new_meta: dict[str, Any]) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """比较单个字段或参数的属性差异，同时产出可读描述与结构化 old/new 记录。"""
    parts: list[str] = []
    structured: dict[str, dict[str, Any]] = {}
    for attr in ("type", "required", "format", "enum", "const", "description", "example"):
        ov = old_meta.get(attr)
        nv = new_meta.get(attr)
        if ov != nv:
            parts.append(f"{attr}: {_short_val(ov)} -> {_short_val(nv)}")
            structured[attr] = {"old": ov, "new": nv}
    return parts, structured


def _diff_text_lines(old_text: str, new_text: str, max_lines: int = 10) -> list[str]:
    """提取操作级 description 文本行级净变更，控制上下文长度。"""
    diff_lines = [
        line
        for line in difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            lineterm="",
            n=0,
        )
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    if not diff_lines:
        return []
    preview = [f"`{line[:140]}{'…' if len(line) > 140 else ''}`" for line in diff_lines[:max_lines]]
    if len(diff_lines) > max_lines:
        preview.append(f"…（其余 {len(diff_lines) - max_lines} 行说明省略）")
    return preview


def diff_operation_details(
    old_op: dict[str, Any], new_op: dict[str, Any]
) -> tuple[list[str], list[dict[str, Any]]]:
    """提取单个接口从 old_op 到 new_op 的旧→新明细，返回 (可读条目列表, 结构化字段 diff)。"""
    changes: list[str] = []
    field_diffs: list[dict[str, Any]] = []

    if bool(old_op.get("deprecated", False)) != bool(new_op.get("deprecated", False)):
        ov, nv = bool(old_op.get("deprecated", False)), bool(new_op.get("deprecated", False))
        changes.append(f"deprecated: {ov} -> {nv}")
        field_diffs.append({"scope": "meta", "field": "deprecated", "action": "modified", "changes": {"deprecated": {"old": ov, "new": nv}}})

    old_tags = list(old_op.get("tags") or [])
    new_tags = list(new_op.get("tags") or [])
    if old_tags != new_tags:
        changes.append(f"tags 变更: {old_tags} -> {new_tags}")
        field_diffs.append({"scope": "meta", "field": "tags", "action": "modified", "changes": {"tags": {"old": old_tags, "new": new_tags}}})

    if old_op.get("summary") != new_op.get("summary"):
        ov, nv = old_op.get("summary"), new_op.get("summary")
        changes.append(f"summary: {_short_val(ov)} -> {_short_val(nv)}")
        field_diffs.append({"scope": "meta", "field": "summary", "action": "modified", "changes": {"summary": {"old": ov, "new": nv}}})

    for meta_key, meta_label in (("x-apifox-status", "状态"), ("x-apifox-maintainer", "责任人")):
        ov, nv = old_op.get(meta_key), new_op.get(meta_key)
        if ov != nv:
            disp_o = format_apifox_status_label(ov) if meta_key == "x-apifox-status" and ov else ov
            disp_n = format_apifox_status_label(nv) if meta_key == "x-apifox-status" and nv else nv
            changes.append(f"{meta_label}: {_short_val(disp_o)} -> {_short_val(disp_n)}")
            field_diffs.append({"scope": "meta", "field": meta_key, "action": "modified", "changes": {meta_key: {"old": ov, "new": nv}}})

    if old_op.get("description") != new_op.get("description"):
        old_d = str(old_op.get("description") or "")
        new_d = str(new_op.get("description") or "")
        snippets = _diff_text_lines(old_d, new_d)
        detail = f"（{'；'.join(snippets)}）" if snippets else ""
        changes.append(f"description 内容更新{detail}")
        field_diffs.append({"scope": "meta", "field": "description", "action": "modified", "changes": {"description": {"old": old_d, "new": new_d}}})

    old_params = {(p.get("in"), p.get("name")): p for p in (old_op.get("parameters") or []) if isinstance(p, dict)}
    new_params = {(p.get("in"), p.get("name")): p for p in (new_op.get("parameters") or []) if isinstance(p, dict)}
    for k in sorted(set(new_params) - set(old_params)):
        meta = _param_props(new_params[k])
        changes.append(f"入参参数新增 [{k[0]}] {k[1]} (required={meta['required']}, type={meta['type']}, desc={_short_val(meta['description'], 60)})")
        field_diffs.append({"scope": "parameter", "field": f"{k[0]}.{k[1]}", "action": "added", "new": meta})
    for k in sorted(set(old_params) - set(new_params)):
        meta = _param_props(old_params[k])
        changes.append(f"入参参数移除 [{k[0]}] {k[1]}（原 type={meta['type']}, desc={_short_val(meta['description'], 60)}）")
        field_diffs.append({"scope": "parameter", "field": f"{k[0]}.{k[1]}", "action": "removed", "old": meta})
    for k in sorted(set(old_params) & set(new_params)):
        if old_params[k] != new_params[k]:
            om, nm = _param_props(old_params[k]), _param_props(new_params[k])
            parts, structured = _diff_attr_dict(om, nm)
            suffix = f"（{'；'.join(parts)}）" if parts else "（校验约束或示例细节调整）"
            changes.append(f"入参参数修改 [{k[0]}] {k[1]}{suffix}")
            field_diffs.append({"scope": "parameter", "field": f"{k[0]}.{k[1]}", "action": "modified", "changes": structured})

    def body_props(op: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        content = (op.get("requestBody") or {}).get("content") or {}
        merged: dict[str, dict[str, Any]] = {}
        media_examples: dict[str, Any] = {}
        for media, mobj in content.items():
            if isinstance(mobj, dict):
                media_examples[media] = mobj.get("example")
                for fk, fv in flatten_schema_props(mobj.get("schema")).items():
                    merged[f"({media}) {fk}"] = fv
        return merged, media_examples

    old_b, old_b_ex = body_props(old_op)
    new_b, new_b_ex = body_props(new_op)
    for k in sorted(set(new_b) - set(old_b)):
        nv = new_b[k]
        changes.append(f"请求体新增字段 {k} (type={nv['type']}, required={nv['required']}, desc={_short_val(nv['description'], 60)})")
        field_diffs.append({"scope": "requestBody", "field": k, "action": "added", "new": nv})
    for k in sorted(set(old_b) - set(new_b)):
        ov = old_b[k]
        changes.append(f"请求体删除字段 {k}（原 type={ov['type']}, desc={_short_val(ov['description'], 60)}）")
        field_diffs.append({"scope": "requestBody", "field": k, "action": "removed", "old": ov})
    for k in sorted(set(old_b) & set(new_b)):
        if old_b[k] != new_b[k]:
            parts, structured = _diff_attr_dict(old_b[k], new_b[k])
            suffix = f"（{'；'.join(parts)}）" if parts else "（schema 约束细节调整）"
            changes.append(f"请求体修改字段 {k}{suffix}")
            field_diffs.append({"scope": "requestBody", "field": k, "action": "modified", "changes": structured})
    if old_b_ex != new_b_ex and not any(d["scope"] == "requestBody" for d in field_diffs):
        changes.append("请求体整体示例 example 更新")
        field_diffs.append({"scope": "requestBody", "field": "$example", "action": "modified", "changes": {}})

    def resp_props(op: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        content = ((op.get("responses") or {}).get("200") or {}).get("content") or {}
        if not isinstance(content, dict):
            return {}, {}
        merged: dict[str, dict[str, Any]] = {}
        media_examples: dict[str, Any] = {}
        for media, mobj in content.items():
            if not isinstance(mobj, dict):
                continue
            media_examples[media] = mobj.get("example")
            prefix_media = "" if media == "application/json" else f"({media}) "
            for fk, fv in flatten_schema_props(mobj.get("schema")).items():
                merged[f"{prefix_media}{fk}"] = fv
        return merged, media_examples

    old_r, old_r_ex = resp_props(old_op)
    new_r, new_r_ex = resp_props(new_op)
    for k in sorted(set(new_r) - set(old_r)):
        nv = new_r[k]
        changes.append(f"响应新增字段 {k} (type={nv['type']}, desc={_short_val(nv['description'], 60)})")
        field_diffs.append({"scope": "response", "field": k, "action": "added", "new": nv})
    for k in sorted(set(old_r) - set(new_r)):
        ov = old_r[k]
        changes.append(f"响应删除字段 {k}（原 type={ov['type']}, desc={_short_val(ov['description'], 60)}）")
        field_diffs.append({"scope": "response", "field": k, "action": "removed", "old": ov})
    for k in sorted(set(old_r) & set(new_r)):
        if old_r[k] != new_r[k]:
            parts, structured = _diff_attr_dict(old_r[k], new_r[k])
            suffix = f"（{'；'.join(parts)}）" if parts else "（schema 约束细节调整）"
            changes.append(f"响应修改字段 {k}{suffix}")
            field_diffs.append({"scope": "response", "field": k, "action": "modified", "changes": structured})
    if old_r_ex != new_r_ex and not any(d["scope"] == "response" for d in field_diffs):
        changes.append("响应整体示例 example 更新")
        field_diffs.append({"scope": "response", "field": "$example", "action": "modified", "changes": {}})

    if not changes:
        changes.append("请求/响应格式细节更新")

    return changes, field_diffs


def diff_operation_fields(old_op: dict[str, Any], new_op: dict[str, Any]) -> list[str]:
    """向后兼容的文本变更条目列表。"""
    changes, _ = diff_operation_details(old_op, new_op)
    return changes


def _op_collab_meta(op: dict[str, Any]) -> dict[str, str]:
    meta: dict[str, str] = {}
    st = op.get("x-apifox-status")
    maint = op.get("x-apifox-maintainer")
    if isinstance(st, str) and st.strip():
        meta["status"] = st.strip()
    if isinstance(maint, str) and maint.strip():
        meta["maintainer"] = maint.strip()
    return meta


SOFT_BLOCK_FIELDS = {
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
_MD_HEADING_RE = re.compile(r"^#{2,6}\s+(.+?)\s*$")
_USAGE_SECTION_TITLE_RE = re.compile(r"(?:使用场景|使用位置|调用时机|入口与调用时机|适用场景)")
_ERR_SECTION_TITLE_RE = re.compile(r"(?:参数校验|异常分支|校验与异常|业务阻断)")


def extract_markdown_sections(text: str) -> list[tuple[str, str]]:
    """按 Markdown 二至六级标题拆出 (标题, 正文) 列表。"""
    sections: list[tuple[str, str]] = []
    cur_title: str | None = None
    buf: list[str] = []
    for line in text.splitlines():
        m = _MD_HEADING_RE.match(line.strip())
        if m:
            if cur_title is not None:
                sections.append((cur_title, "\n".join(buf).strip()))
            cur_title = m.group(1).strip()
            buf = []
        elif cur_title is not None:
            buf.append(line)
    if cur_title is not None:
        sections.append((cur_title, "\n".join(buf).strip()))
    return sections


def _trim_guidance_block(body: str, max_lines: int = 12, max_chars: int = 600) -> str:
    lines = [ln.rstrip() for ln in body.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    clipped = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        clipped = True
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1].rstrip()
        clipped = True
    return f"{joined}…" if clipped else joined


def extract_consumer_guidance(op: dict[str, Any]) -> dict[str, Any]:
    """提炼面向前端/联调 Agent 的「使用场景与调用时机」与软阻断/枚举要点。"""
    desc = str(op.get("description") or "").strip()
    sections = extract_markdown_sections(desc) if desc else []

    usage_summary = ""
    biz_body = ""
    err_body = ""
    for title, body in sections:
        if not usage_summary and _USAGE_SECTION_TITLE_RE.search(title):
            usage_summary = _trim_guidance_block(body, max_lines=12, max_chars=600)
        elif not biz_body and "业务说明" in title:
            biz_body = body
        elif not err_body and _ERR_SECTION_TITLE_RE.search(title):
            err_body = body

    if not usage_summary and biz_body:
        usage_summary = _trim_guidance_block(biz_body, max_lines=3, max_chars=240)

    if biz_body:
        not_resp_lines = [
            ln.strip()
            for ln in biz_body.splitlines()
            if ln.strip() and any(kw in ln for kw in ("不负责", "不是", "不提供"))
        ]
        for ln in not_resp_lines:
            if ln not in usage_summary:
                usage_summary = f"{usage_summary}\n{ln}".strip() if usage_summary else ln

    soft_block_notes: list[str] = []
    seen_notes: set[str] = set()

    def add_note(note: str) -> None:
        cleaned = note.strip()
        if cleaned and cleaned not in seen_notes and len(soft_block_notes) < 6:
            seen_notes.add(cleaned)
            soft_block_notes.append(cleaned)

    resp_200 = ((op.get("responses") or {}).get("200") or {}).get("content") or {}
    if isinstance(resp_200, dict):
        for mobj in resp_200.values():
            if not isinstance(mobj, dict):
                continue
            flat = flatten_schema_props(mobj.get("schema"))
            for fpath, meta in flat.items():
                leaf = fpath.split(".")[-1].rstrip("[]")
                if leaf not in SOFT_BLOCK_FIELDS:
                    continue
                enum_vals = meta.get("enum")
                fdesc = " ".join(str(meta.get("description") or "").split())
                if isinstance(enum_vals, list) and enum_vals:
                    preview = ", ".join(str(x) for x in enum_vals[:6])
                    tail = " 等" if len(enum_vals) > 6 else ""
                    add_note(f"`{leaf}`（enum 共 {len(enum_vals)} 项：{preview}{tail}）")
                elif fdesc:
                    short_d = fdesc[:79] + "…" if len(fdesc) > 80 else fdesc
                    add_note(f"`{leaf}`：{short_d}")

    if err_body:
        err_hits = 0
        for ln in err_body.splitlines():
            s = ln.strip().lstrip("-* ").strip()
            if not s:
                continue
            if any(kw in s for kw in ("阻断", "block_code", "can_create", "HTTP 200", "不负责")):
                add_note(s[:140] + ("…" if len(s) > 140 else ""))
                err_hits += 1
                if err_hits >= 4:
                    break

    guidance: dict[str, Any] = {}
    if usage_summary:
        guidance["usage_summary"] = usage_summary
    if soft_block_notes:
        guidance["soft_block_notes"] = soft_block_notes
    return guidance


def compute_semantic_diff(
    base_idx: dict[tuple[str, str], dict[str, Any]],
    target_idx: dict[tuple[str, str], dict[str, Any]],
    base_ref: str,
    target_ref: str,
    base_file_count: int,
    target_file_count: int,
) -> dict[str, Any]:
    """统一执行两个版本操作索引的跨文件语义 Diff。"""
    added, removed, newly_deprecated, modified, existing_deprecated = [], [], [], [], []
    for k in sorted(set(target_idx) - set(base_idx)):
        op = target_idx[k]["operation"]
        item: dict[str, Any] = {
            "method": k[0],
            "path": k[1],
            "summary": op.get("summary", ""),
            "folder": primary_business_tag(op),
            "tags": list(op.get("tags") or []),
            **_op_collab_meta(op),
        }
        guidance = extract_consumer_guidance(op)
        if guidance:
            item["consumer_guidance"] = guidance
        added.append(item)
    for k in sorted(set(base_idx) - set(target_idx)):
        op = base_idx[k]["operation"]
        removed.append(
            {
                "method": k[0],
                "path": k[1],
                "summary": op.get("summary", ""),
                "folder": primary_business_tag(op),
                **_op_collab_meta(op),
            }
        )
    for k in sorted(set(base_idx) & set(target_idx)):
        old_op = base_idx[k]["operation"]
        new_op = target_idx[k]["operation"]
        if old_op != new_op:
            field_changes, field_diffs = diff_operation_details(old_op, new_op)
            scope = (
                "contract_changed"
                if any(
                    old_op.get(sk) != new_op.get(sk)
                    for sk in ("deprecated", "parameters", "requestBody", "responses", "summary", "description")
                )
                else "tags_or_meta_only"
            )
            item = {
                "method": k[0],
                "path": k[1],
                "summary": new_op.get("summary", ""),
                "folder": primary_business_tag(new_op),
                "change_scope": scope,
                **_op_collab_meta(new_op),
                "changes": field_changes,
                "field_diffs": field_diffs,
            }
            has_usage_or_soft_change = any(
                (d.get("scope") == "meta" and d.get("field") == "description")
                or ("enum" in (d.get("changes") or {}))
                or (str(d.get("field") or "").split(".")[-1].rstrip("[]") in SOFT_BLOCK_FIELDS)
                for d in field_diffs
            )
            if has_usage_or_soft_change:
                guidance = extract_consumer_guidance(new_op)
                if guidance:
                    item["consumer_guidance"] = guidance
            if not old_op.get("deprecated", False) and new_op.get("deprecated", False):
                newly_deprecated.append(item)
            else:
                modified.append(item)
        elif new_op.get("deprecated", False):
            existing_deprecated.append({"method": k[0], "path": k[1], "summary": new_op.get("summary", ""), **_op_collab_meta(new_op)})

    return {
        "base": base_ref,
        "target": target_ref,
        "base_files": base_file_count,
        "base_ops": len(base_idx),
        "target_files": target_file_count,
        "target_ops": len(target_idx),
        "added": added,
        "modified": modified,
        "newly_deprecated": newly_deprecated,
        "removed": removed,
        "still_deprecated": existing_deprecated,
    }


def _format_collab_suffix(item: dict[str, Any]) -> str:
    parts: list[str] = []
    if item.get("status"):
        parts.append(f"状态：{format_apifox_status_label(item['status'])}")
    if item.get("maintainer"):
        parts.append(f"责任人：{item['maintainer']}")
    return f" · {' | '.join(parts)}" if parts else ""


def _render_guidance_lines(guidance: dict[str, Any], *, updated: bool = False) -> list[str]:
    out: list[str] = []
    usage = str(guidance.get("usage_summary") or "").strip()
    notes = guidance.get("soft_block_notes") or []
    if usage:
        label = "最新使用场景与调用时机（供联调对照）" if updated else "使用场景与调用时机"
        out.append(f"  - **{label}**：")
        for ln in usage.splitlines():
            out.append(f"    > {ln}" if ln.strip() else "    >")
    if notes:
        label = "最新软阻断/关键枚举摘要" if updated else "软阻断/关键枚举要点"
        out.append(f"  - **{label}**：")
        for note in notes:
            out.append(f"    - {note}")
    return out


def render_semantic_diff_markdown(
    diff_data: dict[str, Any],
    title_prefix: str = "跨版本语义变更报告",
    *,
    include_consumer_guidance: bool = True,
    include_doc_sync_reminder: bool = False,
) -> str:
    """将 compute_semantic_diff 的输出渲染为易读且适合 Agent/MR 消费的 Markdown。"""
    added = diff_data["added"]
    modified = diff_data["modified"]
    newly_deprecated = diff_data["newly_deprecated"]
    removed = diff_data["removed"]
    existing_deprecated = diff_data["still_deprecated"]

    lines = [
        f"# {title_prefix}：`{diff_data['base']}` → `{diff_data['target']}`",
        "",
        f"- 基准快照：{diff_data['base_files']} 份文件 / {diff_data['base_ops']} 个接口",
        f"- 目标快照：{diff_data['target_files']} 份文件 / {diff_data['target_ops']} 个接口",
        f"- 变更汇总：新增 **{len(added)}** · 修改 **{len(modified)}** · 新标废弃 **{len(newly_deprecated)}** · 物理下线 **{len(removed)}**",
        "",
        "## 1. 新增接口",
    ]
    for item in added:
        lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}（目录：`{item['folder']}`{_format_collab_suffix(item)}）")
        if include_consumer_guidance and isinstance(item.get("consumer_guidance"), dict):
            lines.extend(_render_guidance_lines(item["consumer_guidance"], updated=False))
    if not added:
        lines.append("- （无）")

    lines += ["", "## 2. 更新接口（参数/返回值/字段解释前后对比）"]
    for item in modified:
        badge = " [仅标签/元信息]" if item.get("change_scope") == "tags_or_meta_only" else ""
        collab = _format_collab_suffix(item)
        collab_wrap = f"（{collab.lstrip(' · ')}）" if collab else ""
        lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}{collab_wrap}{badge}")
        for ch in item["changes"]:
            lines.append(f"  - {ch}")
        if include_consumer_guidance and isinstance(item.get("consumer_guidance"), dict):
            lines.extend(_render_guidance_lines(item["consumer_guidance"], updated=True))
    if not modified:
        lines.append("- （无）")

    lines += ["", "## 3. 本次标记废弃（deprecated: true）"]
    for item in newly_deprecated:
        collab = _format_collab_suffix(item)
        collab_wrap = f"（{collab.lstrip(' · ')}）" if collab else ""
        lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}{collab_wrap}")
        for ch in item["changes"]:
            lines.append(f"  - {ch}")
    if not newly_deprecated:
        lines.append("- （无）")

    lines += ["", "## 4. 物理下线接口"]
    for item in removed:
        lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}")
    if not removed:
        lines.append("- （无）")

    if existing_deprecated:
        lines += ["", "## 5. 存量仍处于废弃状态接口（提醒人工确认是否可退场）"]
        for item in existing_deprecated:
            collab = _format_collab_suffix(item)
            collab_wrap = f"（{collab.lstrip(' · ')}）" if collab else ""
            lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}{collab_wrap}")

    if include_doc_sync_reminder and (added or modified or newly_deprecated):
        lines += [
            "",
            "## 联调消费与关联文档同步提醒",
            "- 前端与联调 Agent 请直接以本报告及同目录 `changed-ops.openapi.json` 作为唯一变更事实源（已摘录使用场景、调用时机与软阻断要点），无需依赖独立手工维护的接口变更通知文档。",
            "- 若本次契约变更推翻了早期口径（例如范围从「本期不做」变为「已支持」、字段语义调整、或 `block_code`/状态枚举重构），请同步检查源码仓内历史需求基线、设计计划及旧版联调说明，及时修正或追加修正记录，避免多份文档口径冲突。",
        ]

    return "\n".join(lines) + "\n"


def resolve_git_ref(repo_root: Path, ref: str) -> str | None:
    """检查 Git ref 是否可解析，返回完整 40 位 SHA；不存在返回 None。"""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return None


def resolve_repo_root(proj: Path, repo_root_arg: str | None = None) -> Path:
    if repo_root_arg:
        return Path(repo_root_arg).expanduser().resolve()
    top = subprocess.run(
        ["git", "-C", str(proj), "rev-parse", "--show-toplevel"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(top).resolve()


def pick_default_base_ref(repo_root: Path, pconf: dict[str, Any], target_ref: str) -> str | None:
    """当未显式指定 --base 时，按主干分支 -> base_tag 顺序解析可用的对比基准。"""
    target_sha = resolve_git_ref(repo_root, "HEAD" if target_ref == "WORKTREE" else target_ref)
    candidates: list[str] = ["origin/main", "main", "origin/master", "master"]
    base_tag = str(pconf.get("base_tag") or "").strip()
    if base_tag:
        candidates.append(base_tag)

    fallback_same: str | None = None
    for cand in candidates:
        sha = resolve_git_ref(repo_root, cand)
        if sha:
            if target_sha and sha == target_sha:
                fallback_same = fallback_same or cand
                continue
            return cand
    # 如果已经在主干上刚合完 PR，优先退到上一父提交（如存在）
    if target_sha and resolve_git_ref(repo_root, f"{target_sha}^"):
        return f"{target_sha}^"
    return fallback_same


def export_agent_sync_bundle(
    proj: Path,
    pconf: dict[str, Any],
    base_docs: dict[Any, dict[str, Any]],
    target_docs: dict[Any, dict[str, Any]],
    base_ref: str,
    target_ref: str,
    out_dir: Path,
    base_commit: str | None,
    head_commit: str | None,
    since_docs: dict[Any, dict[str, Any]] | None = None,
    since_ref: str | None = None,
    since_commit: str | None = None,
) -> dict[str, Any]:
    """为前端 AI Agent 生成紧凑联调上下文目录。"""
    base_idx = index_project_operations(base_docs) if base_docs else {}
    target_idx = index_project_operations(target_docs) if target_docs else {}
    project_id = str(pconf.get("project_id") or proj.name)
    display_name = str(pconf.get("display_name") or project_id)
    version_label = str(pconf.get("latest_version") or "draft")

    out_dir.mkdir(parents=True, exist_ok=True)
    generated_files: dict[str, str] = {}

    def build_pair(
        left_idx: dict[tuple[str, str], dict[str, Any]],
        right_idx: dict[tuple[str, str], dict[str, Any]],
        left_ref: str,
        right_ref: str,
        left_cnt: int,
        right_cnt: int,
        md_name: str,
        json_name: str,
        ops_name: str,
        heading: str,
    ) -> dict[str, Any]:
        diff_data = compute_semantic_diff(left_idx, right_idx, left_ref, right_ref, left_cnt, right_cnt)
        md_text = render_semantic_diff_markdown(
            diff_data,
            title_prefix=heading,
            include_consumer_guidance=True,
            include_doc_sync_reminder=True,
        )
        md_path = out_dir / md_name
        md_path.write_text(md_text, encoding="utf-8")

        diff_json_path = out_dir / json_name
        diff_json_path.write_text(dump_openapi_json(diff_data), encoding="utf-8")

        changed_paths: dict[str, Any] = {}
        changed_targets = diff_data["added"] + diff_data["modified"] + diff_data["newly_deprecated"]
        for item in changed_targets:
            k = (item["method"].upper(), item["path"])
            if k in right_idx:
                changed_paths.setdefault(item["path"], {})[item["method"].lower()] = right_idx[k]["operation"]

        changed_doc = build_openapi_wrapper(
            {},
            f"{display_name}（联调变更切片）",
            f"面向前端 Agent 的紧凑增量切片（{left_ref} -> {right_ref}，含新增 {len(diff_data['added'])}、修改 {len(diff_data['modified'])}、新标废弃 {len(diff_data['newly_deprecated'])}，物理下线 {len(diff_data['removed'])}）。",
            version_label,
            changed_paths,
        )
        ops_path = out_dir / ops_name
        ops_path.write_text(dump_openapi_json(changed_doc), encoding="utf-8")

        generated_files[md_name] = str(md_path)
        generated_files[json_name] = str(diff_json_path)
        generated_files[ops_name] = str(ops_path)
        return diff_data

    primary_diff = build_pair(
        base_idx,
        target_idx,
        base_ref,
        target_ref,
        len(base_docs),
        len(target_docs),
        "diff-vs-base.md",
        "diff.json",
        "changed-ops.openapi.json",
        "前端 Agent 联调变更清单（相对版本基准）",
    )

    since_counts = None
    if since_docs is not None and since_ref:
        since_idx = index_project_operations(since_docs) if since_docs else {}
        since_diff = build_pair(
            since_idx,
            target_idx,
            since_ref,
            target_ref,
            len(since_docs),
            len(target_docs),
            "diff-since.md",
            "since-diff.json",
            "since-changed-ops.openapi.json",
            "前端 Agent 本轮增量变更（上次同步点至今）",
        )
        since_counts = {
            "added": len(since_diff["added"]),
            "modified": len(since_diff["modified"]),
            "newly_deprecated": len(since_diff["newly_deprecated"]),
            "removed": len(since_diff["removed"]),
        }

    meta = {
        "project_id": project_id,
        "display_name": display_name,
        "target": target_ref,
        "head_commit": head_commit,
        "base_ref": base_ref,
        "base_commit": base_commit,
        "since_ref": since_ref,
        "since_commit": since_commit,
        "counts_vs_base": {
            "added": len(primary_diff["added"]),
            "modified": len(primary_diff["modified"]),
            "newly_deprecated": len(primary_diff["newly_deprecated"]),
            "removed": len(primary_diff["removed"]),
            "changed_ops_exported": len(primary_diff["added"]) + len(primary_diff["modified"]) + len(primary_diff["newly_deprecated"]),
        },
        "counts_since": since_counts,
        "files": {k: Path(v).name for k, v in generated_files.items()},
    }
    meta_path = out_dir / "sync-meta.json"
    meta_path.write_text(dump_openapi_json(meta), encoding="utf-8")
    generated_files["sync-meta.json"] = str(meta_path)
    return meta

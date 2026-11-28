#!/usr/bin/env python3
"""OpenAPI 契约生命周期与上下文控制工具（Stage 1 核心实现）。

提供以下子命令，用于在独立契约仓中安全维护多项目 OpenAPI 文档：
- audit          盘点模块体积、单接口分布、重复键与跨文件重复路径
- index          生成轻量接口索引（不含 schema，控制模型上下文）
- extract-op     按 METHOD + path 提取单个接口用于小窗口修订
- upsert-op      校验并原子写回单个接口（支持大版本累积 tag 与不加 tag 补漏）
- deprecate-op   标记接口 deprecated: true 并写清废弃说明（不直接物理删除）
- split          按业务分组 + 语义路径名将超限模块拆分为 <= max-bytes 子文件
- semantic-diff  基于 Git 快照或目录跨文件语义比对，生成字段级变更报告
- export-batch   按批次清单导出单份合并交付文件（默认给 Apifox 一次导入）
- export-partner 按前缀/标签/路径裁剪导出外部对接 JSON 与 INTEGRATION.md
- gen-readme     确定性派生人类可读的项目入口 README.md
- compare-issues 比对校验 JSON 输出，确保没有隐藏的新增问题
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from _openapi_common import (
    build_openapi_wrapper,
    dump_openapi_json,
    find_duplicate_operations,
    index_project_operations,
    iter_operations,
    primary_business_tag,
    strict_json_loads,
)
import validate_openapi
import validate_openapi_request_contract
import validate_openapi_response_contract

DEFAULT_MAX_BYTES = 98304  # 96 KiB 首轮实验参考上限


def load_json_file(path: Path) -> Any:
    return strict_json_loads(path.read_text(encoding="utf-8"), str(path))


def load_modules_from_dir(modules_dir: Path) -> dict[Path, dict[str, Any]]:
    docs: dict[Path, dict[str, Any]] = {}
    if not modules_dir.exists():
        return docs
    for path in sorted(modules_dir.rglob("*.openapi.json")):
        docs[path] = load_json_file(path)
    return docs


def load_modules_from_git(
    repo_root: Path, ref: str, modules_rel: str
) -> dict[str, dict[str, Any]]:
    ls = subprocess.run(
        ["git", "-C", str(repo_root), "ls-tree", "-r", "--name-only", ref, modules_rel],
        check=True,
        capture_output=True,
        text=True,
    )
    docs: dict[str, dict[str, Any]] = {}
    for line in sorted(ls.stdout.splitlines()):
        rel_path = line.strip()
        if not rel_path.endswith(".openapi.json"):
            continue
        show = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{ref}:{rel_path}"],
            check=True,
            capture_output=True,
            text=True,
        )
        docs[rel_path] = strict_json_loads(show.stdout, f"{ref}:{rel_path}")
    return docs


def load_project_config(project_dir: Path) -> dict[str, Any]:
    cfg_path = project_dir / "project.json"
    if cfg_path.exists():
        return load_json_file(cfg_path)
    return {"project_id": project_dir.name, "display_name": project_dir.name}


def validate_contract_file(path: Path) -> list[dict[str, str]]:
    """运行全部三项契约校验，返回错误条目列表。"""
    issues = []
    for validator in (
        validate_openapi,
        validate_openapi_request_contract,
        validate_openapi_response_contract,
    ):
        for issue in validator.validate(path):
            if issue.severity == "error":
                issues.append(issue.as_dict())
    return issues


def validate_single_operation_doc(
    route: str, method: str, operation: dict[str, Any], file_name: str
) -> list[dict[str, str]]:
    """在临时规范文件中校验单个操作（跳过跨文件重复检查）。"""
    wrapper = build_openapi_wrapper(
        {},
        "单接口原子校验",
        "原子修订校验包装",
        "1.0.0",
        {route: {method.lower(): operation}},
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / file_name
        tmp_path.write_text(dump_openapi_json(wrapper), encoding="utf-8")
        return validate_contract_file(tmp_path)


def slugify_ascii(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def semantic_chunk_filename(
    stem_prefix: str,
    biz_tag: str,
    chunk_paths: dict[str, Any],
    used_names: set[str],
) -> str:
    """基于业务分组和路径语义生成严格符合 NAME-001 的文件名。"""
    route_tokens: list[str] = []
    for route in chunk_paths:
        parts = [slugify_ascii(seg) for seg in route.strip("/").split("/") if seg]
        parts = [p for p in parts if p and not p.startswith("{") and p not in {"api", "v1", "v2"}]
        if parts:
            route_tokens.append("-".join(parts[:2]))

    # 取路由高频业务前缀，避免纯中文 tag 退化为无意义的 -2/-3 后缀
    prefix_token = ""
    if route_tokens:
        unique_tokens = list(dict.fromkeys(route_tokens))
        prefix_token = unique_tokens[0]
        if len(unique_tokens) > 1:
            common_first = unique_tokens[0].split("-")[0]
            if all(t.startswith(common_first) for t in unique_tokens):
                prefix_token = common_first
    tag_ascii = slugify_ascii(biz_tag)
    if prefix_token and tag_ascii and prefix_token != tag_ascii:
        base_slug = f"{tag_ascii}-{prefix_token}"
    elif prefix_token:
        base_slug = prefix_token
    elif tag_ascii:
        base_slug = tag_ascii
    else:
        base_slug = "mod-" + hashlib.sha1(biz_tag.encode("utf-8")).hexdigest()[:8]

    candidate = f"{stem_prefix}-{base_slug}.openapi.json"
    if candidate not in used_names:
        return candidate

    # 同一业务分组因超限拆成多片时，取该片首个接口的动作路径区分
    first_route = next(iter(chunk_paths.keys()))
    detail_parts = [slugify_ascii(s) for s in first_route.strip("/").split("/") if s]
    detail = "-".join([p for p in detail_parts[-2:] if p]) or "part"
    candidate = f"{stem_prefix}-{base_slug}-{detail}.openapi.json"
    idx = 2
    while candidate in used_names:
        candidate = f"{stem_prefix}-{base_slug}-{detail}-{idx}.openapi.json"
        idx += 1
    return candidate


def make_split_doc(
    base_doc: dict[str, Any],
    base_title: str,
    base_desc: str,
    base_ver: str,
    biz_tag: str,
    paths: dict[str, Any],
) -> dict[str, Any]:
    """构建拆分后最终输出的包装文档（体积门禁直接度量该最终对象）。"""
    desc = f"{base_desc} [业务分组: {biz_tag}]".strip() if base_desc else f"业务分组: {biz_tag}"
    return build_openapi_wrapper(
        base_doc,
        f"{base_title}（{biz_tag}）",
        desc,
        base_ver,
        paths,
    )


def pack_operations_for_module(
    base_doc: dict[str, Any],
    ops: list[tuple[str, str, dict[str, Any]]],
    max_bytes: int,
    stem_prefix: str,
) -> list[tuple[str, dict[str, Any]]]:
    """在保证单操作原子性与内容完全守恒下，按业务分组拆分子文件。"""
    groups: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
    for route, method, op in ops:
        groups.setdefault(primary_business_tag(op), []).append((route, method, op))

    out_files: list[tuple[str, dict[str, Any]]] = []
    used_names: set[str] = set()
    info = base_doc.get("info") if isinstance(base_doc.get("info"), dict) else {}
    base_title = str(info.get("title") or stem_prefix)
    base_desc = str(info.get("description") or "")
    base_ver = str(info.get("version") or "1.0.0")

    for biz_tag, group_ops in groups.items():
        chunks: list[dict[str, Any]] = []
        current_paths: dict[str, Any] = {}
        for route, method, op in group_ops:
            candidate_paths = copy.deepcopy(current_paths)
            candidate_paths.setdefault(route, {})[method] = op
            candidate_doc = make_split_doc(
                base_doc, base_title, base_desc, base_ver, biz_tag, candidate_paths
            )
            cand_bytes = len(dump_openapi_json(candidate_doc).encode("utf-8"))
            if current_paths and cand_bytes > max_bytes:
                chunks.append(current_paths)
                current_paths = {route: {method: op}}
            else:
                current_paths = candidate_paths
        if current_paths:
            chunks.append(current_paths)

        for chunk_paths in chunks:
            fname = semantic_chunk_filename(stem_prefix, biz_tag, chunk_paths, used_names)
            used_names.add(fname)
            final_doc = make_split_doc(
                base_doc, base_title, base_desc, base_ver, biz_tag, chunk_paths
            )
            out_files.append((fname, final_doc))
    return out_files


def append_batch_tag_idempotent(op: dict[str, Any], batch_tag: str | None) -> None:
    if not batch_tag:
        return
    tags = [t for t in (op.get("tags") or []) if isinstance(t, str) and t.strip()]
    if not tags:
        tags = ["default"]
    if batch_tag not in tags:
        tags.append(batch_tag)
    op["tags"] = tags


def update_manifest(
    project_dir: Path,
    batch: str,
    category: str,
    item: dict[str, Any],
    base_tag: str | None = None,
) -> None:
    bdir = project_dir / "batches" / batch
    bdir.mkdir(parents=True, exist_ok=True)
    mpath = bdir / "manifest.json"
    if mpath.exists():
        manifest = load_json_file(mpath)
    else:
        manifest = {
            "batch": batch,
            "base_tag": base_tag or "",
            "status": "draft",
            "added": [],
            "modified": [],
            "deprecated": [],
            "removed": [],
        }
    if base_tag:
        manifest["base_tag"] = base_tag
    entries = manifest.setdefault(category, [])
    entries = [
        x
        for x in entries
        if not (x.get("method") == item["method"] and x.get("path") == item["path"])
    ]
    entries.append(item)
    manifest[category] = entries
    mpath.write_text(dump_openapi_json(manifest), encoding="utf-8")


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def cmd_audit(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    dups = find_duplicate_operations(docs)
    total_bytes = 0
    total_ops = 0
    op_sizes: list[int] = []
    for path, doc in docs.items():
        raw_bytes = len(path.read_bytes())
        total_bytes += raw_bytes
        cnt = 0
        for _, method, op, _ in iter_operations(doc):
            cnt += 1
            wrapped = build_openapi_wrapper({}, "single", "single", "1.0.0", {"/x": {method: op}})
            op_sizes.append(len(dump_openapi_json(wrapped).encode("utf-8")))
        total_ops += cnt
        ver = (doc.get("info") or {}).get("version", "")
        print(f"  - {path.relative_to(proj)}: {raw_bytes:,} B ({raw_bytes / 1024:.1f} KiB), {cnt} ops, info.version={ver}")

    op_sizes.sort()
    mid = op_sizes[len(op_sizes) // 2] if op_sizes else 0
    min_sz = op_sizes[0] if op_sizes else 0
    max_sz = op_sizes[-1] if op_sizes else 0
    print(f"Files: {len(docs)}, Raw ops: {total_ops}, Total bytes: {total_bytes:,} B ({total_bytes / 1024:.1f} KiB)")
    print(f"Single-op wrapped sizes: min={min_sz:,} B, median={mid:,} B, max={max_sz:,} B")
    if dups:
        print(f"Cross-file duplicate operations detected ({len(dups)}):")
        for m, r, files in dups:
            rels = [str(Path(f).relative_to(proj)) for f in files]
            print(f"  [DUP] {m} {r} -> {', '.join(rels)}")
        return 1
    print("Cross-file duplicate operations: 0")
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    rows = []
    for path, doc in docs.items():
        rel = str(path.relative_to(proj))
        fsize = len(path.read_bytes())
        for route, method, op, _ in iter_operations(doc):
            rows.append(
                {
                    "file": rel,
                    "file_bytes": fsize,
                    "method": method.upper(),
                    "path": route,
                    "summary": op.get("summary", ""),
                    "tags": op.get("tags", []),
                    "deprecated": bool(op.get("deprecated", False)),
                }
            )
    print(dump_openapi_json({"total": len(rows), "operations": rows}), end="")
    return 0


def cmd_extract_op(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)
    key = (args.method.upper(), args.path)
    if key not in idx:
        print(f"Operation not found: {key[0]} {key[1]}", file=sys.stderr)
        return 1
    entry = idx[key]
    payload = {
        "source_file": str(Path(entry["file"]).relative_to(proj)),
        "method": key[0].lower(),
        "path": key[1],
        "operation": entry["operation"],
    }
    text = dump_openapi_json(payload)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Extracted {key[0]} {key[1]} ({len(text.encode('utf-8')):,} B) -> {args.out}")
    else:
        print(text, end="")
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    modules_dir = proj / "modules"
    docs = load_modules_from_dir(modules_dir)
    before_idx = index_project_operations(docs)

    repacked = 0
    for path, doc in list(docs.items()):
        if len(path.read_bytes()) <= args.max_bytes:
            continue
        repacked += 1
        ops = [(route, method, op) for route, method, op, _ in iter_operations(doc)]
        stem = path.name.replace(".openapi.json", "")
        packed = pack_operations_for_module(doc, ops, args.max_bytes, stem)
        target_dir = path.parent / stem
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname, new_doc in packed:
            (target_dir / fname).write_text(dump_openapi_json(new_doc), encoding="utf-8")
        path.unlink()

    after_docs = load_modules_from_dir(modules_dir)
    after_idx = index_project_operations(after_docs)
    if set(before_idx.keys()) != set(after_idx.keys()):
        raise RuntimeError("拆分守恒校验失败：接口集合前后不一致")
    for k in before_idx:
        if before_idx[k]["operation"] != after_idx[k]["operation"]:
            raise RuntimeError(f"拆分守恒校验失败：接口内容发生变化 {k[0]} {k[1]}")
    max_file_bytes = max((len(p.read_bytes()) for p in after_docs), default=0)
    print(f"Split complete: repacked {repacked} oversized files -> now {len(after_docs)} total files.")
    print(f"Conservation check PASSED: {len(after_idx)}/{len(before_idx)} operations identical.")
    print(f"Max file size after split: {max_file_bytes:,} B ({max_file_bytes / 1024:.1f} KiB)")
    return 0


def cmd_upsert_op(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    payload = load_json_file(Path(args.op_file))
    method = str(payload["method"]).lower()
    route = str(payload["path"])
    op = payload["operation"]

    append_batch_tag_idempotent(op, args.batch)

    if not args.skip_validate:
        errors = validate_single_operation_doc(route, method, op, "single-op-check.openapi.json")
        if errors:
            print(f"原子写回被拦截：{method.upper()} {route} 未通过契约校验：", file=sys.stderr)
            for err in errors:
                print(f"  - [{err['code']}] {err['message']}", file=sys.stderr)
            return 1

    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)
    key = (method.upper(), route)

    if key in idx:
        target_path = Path(idx[key]["file"])
        category = "modified"
    else:
        rel = payload.get("target_file") or payload.get("source_file") or "modules/default.openapi.json"
        target_path = proj / rel
        category = "added"

    if target_path.exists():
        doc = docs[target_path]
    else:
        pconf = load_project_config(proj)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        doc = build_openapi_wrapper(
            {},
            str(pconf.get("display_name") or proj.name),
            "接口模块契约维护源",
            args.batch or str(pconf.get("latest_version") or "1.0.0"),
            {},
        )

    doc.setdefault("paths", {}).setdefault(route, {})[method] = op
    top_names = {t["name"] for t in doc.get("tags", []) if isinstance(t, dict) and "name" in t}
    for tag in op.get("tags") or []:
        if tag not in top_names:
            doc.setdefault("tags", []).append({"name": tag})
            top_names.add(tag)

    # 仅正式大版本变更才更新模块 info.version；日常补漏不修改版本号（C15）
    if args.batch:
        doc.setdefault("info", {})["version"] = args.batch

    target_path.write_text(dump_openapi_json(doc), encoding="utf-8")
    index_project_operations(load_modules_from_dir(proj / "modules"))

    if args.batch:
        update_manifest(
            proj,
            args.batch,
            category,
            {"method": method.upper(), "path": route, "module": str(target_path.relative_to(proj))},
            base_tag=args.base_tag,
        )

    print(f"Upserted {method.upper()} {route} ({category}) in {target_path.relative_to(proj)}")
    if args.max_bytes and len(target_path.read_bytes()) > args.max_bytes:
        print(f"Target exceeds {args.max_bytes:,} B; running semantic split...")
        return cmd_split(argparse.Namespace(project_dir=str(proj), max_bytes=args.max_bytes))
    return 0


def cmd_deprecate_op(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)
    key = (args.method.upper(), args.path)
    if key not in idx:
        print(f"Operation not found: {key[0]} {key[1]}", file=sys.stderr)
        return 1
    target_path = Path(idx[key]["file"])
    doc = docs[target_path]
    op = doc["paths"][args.path][args.method.lower()]
    op["deprecated"] = True

    dep_section = f"\n\n### 废弃说明\n- 废弃版本：{args.batch or '待定'}\n- 原因与替代方案：{args.reason}"
    desc = op.get("description", "")
    if "### 废弃说明" not in desc:
        op["description"] = desc.rstrip() + dep_section

    append_batch_tag_idempotent(op, args.batch)
    if args.batch:
        doc.setdefault("info", {})["version"] = args.batch
        top_names = {t["name"] for t in doc.get("tags", []) if isinstance(t, dict) and "name" in t}
        for tag in op.get("tags") or []:
            if tag not in top_names:
                doc.setdefault("tags", []).append({"name": tag})
                top_names.add(tag)
        update_manifest(
            proj,
            args.batch,
            "deprecated",
            {
                "method": key[0],
                "path": args.path,
                "module": str(target_path.relative_to(proj)),
                "reason": args.reason,
            },
            base_tag=args.base_tag,
        )

    target_path.write_text(dump_openapi_json(doc), encoding="utf-8")
    print(f"Deprecated {key[0]} {key[1]} in {target_path.relative_to(proj)}")
    return 0


def flatten_schema_props(schema: Any, prefix: str = "") -> dict[str, dict[str, Any]]:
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
                    "description": child.get("description"),
                }
                out.update(flatten_schema_props(child, fpath))
    items = schema.get("items")
    if isinstance(items, dict):
        out.update(flatten_schema_props(items, f"{prefix}[]"))
    for comb in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(comb)
        if isinstance(variants, list):
            for idx, variant in enumerate(variants):
                out.update(flatten_schema_props(variant, f"{prefix}.{comb}[{idx}]" if prefix else f"{comb}[{idx}]"))
    return out


def diff_operation_fields(old_op: dict[str, Any], new_op: dict[str, Any]) -> list[str]:
    changes: list[str] = []
    if bool(old_op.get("deprecated", False)) != bool(new_op.get("deprecated", False)):
        changes.append(f"deprecated: {bool(old_op.get('deprecated', False))} -> {bool(new_op.get('deprecated', False))}")
    if old_op.get("summary") != new_op.get("summary"):
        changes.append(f"summary: '{old_op.get('summary')}' -> '{new_op.get('summary')}'")
    if old_op.get("description") != new_op.get("description"):
        changes.append("description 内容更新")

    old_params = {(p.get("in"), p.get("name")): p for p in (old_op.get("parameters") or []) if isinstance(p, dict)}
    new_params = {(p.get("in"), p.get("name")): p for p in (new_op.get("parameters") or []) if isinstance(p, dict)}
    for k in sorted(set(new_params) - set(old_params)):
        p = new_params[k]
        changes.append(f"入参参数新增 [{k[0]}] {k[1]} (required={p.get('required')}, type={(p.get('schema') or {}).get('type')})")
    for k in sorted(set(old_params) - set(new_params)):
        changes.append(f"入参参数移除 [{k[0]}] {k[1]}")
    for k in sorted(set(old_params) & set(new_params)):
        if old_params[k] != new_params[k]:
            changes.append(f"入参参数修改 [{k[0]}] {k[1]}")

    def body_props(op: dict[str, Any]) -> dict[str, dict[str, Any]]:
        content = (op.get("requestBody") or {}).get("content") or {}
        merged: dict[str, dict[str, Any]] = {}
        for media, mobj in content.items():
            if isinstance(mobj, dict):
                for fk, fv in flatten_schema_props(mobj.get("schema")).items():
                    merged[f"({media}) {fk}"] = fv
        return merged

    old_b, new_b = body_props(old_op), body_props(new_op)
    for k in sorted(set(new_b) - set(old_b)):
        changes.append(f"请求体新增字段 {k} (type={new_b[k]['type']}, required={new_b[k]['required']})")
    for k in sorted(set(old_b) - set(new_b)):
        changes.append(f"请求体删除字段 {k}")
    for k in sorted(set(old_b) & set(new_b)):
        if old_b[k] != new_b[k]:
            changes.append(f"请求体修改字段 {k}")

    def resp_props(op: dict[str, Any]) -> dict[str, dict[str, Any]]:
        media = (((op.get("responses") or {}).get("200") or {}).get("content") or {}).get("application/json") or {}
        return flatten_schema_props(media.get("schema"))

    old_r, new_r = resp_props(old_op), resp_props(new_op)
    for k in sorted(set(new_r) - set(old_r)):
        changes.append(f"响应新增字段 {k} (type={new_r[k]['type']})")
    for k in sorted(set(old_r) - set(new_r)):
        changes.append(f"响应删除字段 {k}")
    for k in sorted(set(old_r) & set(new_r)):
        if old_r[k] != new_r[k]:
            changes.append(f"响应修改字段 {k}")

    return changes


def cmd_semantic_diff(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root)
    rel_modules = args.modules_rel
    base_ref = args.base
    if not base_ref:
        proj_dir = (repo_root / rel_modules).parent
        pconf = load_project_config(proj_dir)
        base_ref = str(pconf.get("base_tag") or "")
        if not base_ref:
            print("未指定 --base 且 project.json 中未记录 base_tag", file=sys.stderr)
            return 2

    base_docs = load_modules_from_git(repo_root, base_ref, rel_modules)
    if args.target == "WORKTREE":
        target_docs = load_modules_from_dir(repo_root / rel_modules)
    else:
        target_docs = load_modules_from_git(repo_root, args.target, rel_modules)

    base_idx = index_project_operations(base_docs)
    target_idx = index_project_operations(target_docs)

    added, removed, newly_deprecated, modified, existing_deprecated = [], [], [], [], []
    for k in sorted(set(target_idx) - set(base_idx)):
        op = target_idx[k]["operation"]
        added.append({"method": k[0], "path": k[1], "summary": op.get("summary", ""), "folder": primary_business_tag(op)})
    for k in sorted(set(base_idx) - set(target_idx)):
        op = base_idx[k]["operation"]
        removed.append({"method": k[0], "path": k[1], "summary": op.get("summary", "")})
    for k in sorted(set(base_idx) & set(target_idx)):
        old_op = base_idx[k]["operation"]
        new_op = target_idx[k]["operation"]
        if old_op != new_op:
            field_changes = diff_operation_fields(old_op, new_op)
            if not old_op.get("deprecated", False) and new_op.get("deprecated", False):
                newly_deprecated.append({"method": k[0], "path": k[1], "summary": new_op.get("summary", ""), "changes": field_changes})
            else:
                modified.append({"method": k[0], "path": k[1], "summary": new_op.get("summary", ""), "changes": field_changes})
        elif new_op.get("deprecated", False):
            existing_deprecated.append({"method": k[0], "path": k[1], "summary": new_op.get("summary", "")})

    if args.json:
        out_text = dump_openapi_json(
            {
                "base": base_ref,
                "target": args.target,
                "base_files": len(base_docs),
                "base_ops": len(base_idx),
                "target_files": len(target_docs),
                "target_ops": len(target_idx),
                "added": added,
                "modified": modified,
                "newly_deprecated": newly_deprecated,
                "removed": removed,
                "still_deprecated": existing_deprecated,
            }
        )
    else:
        lines = [
            f"# 跨版本语义变更报告：`{base_ref}` → `{args.target}`",
            "",
            f"- 基准快照：{len(base_docs)} 份文件 / {len(base_idx)} 个接口",
            f"- 目标快照：{len(target_docs)} 份文件 / {len(target_idx)} 个接口",
            f"- 变更汇总：新增 **{len(added)}** · 修改 **{len(modified)}** · 新标废弃 **{len(newly_deprecated)}** · 物理下线 **{len(removed)}**",
            "",
            "## 1. 新增接口",
        ]
        for item in added:
            lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}（目录：`{item['folder']}`）")
        if not added:
            lines.append("- （无）")

        lines += ["", "## 2. 更新接口（字段级变更）"]
        for item in modified:
            lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}")
            for ch in item["changes"]:
                lines.append(f"  - {ch}")
        if not modified:
            lines.append("- （无）")

        lines += ["", "## 3. 本版标记废弃（deprecated: true）"]
        for item in newly_deprecated:
            lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}")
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
                lines.append(f"- `{item['method']} {item['path']}` — {item['summary']}")

        out_text = "\n".join(lines) + "\n"

    if args.out:
        Path(args.out).write_text(out_text, encoding="utf-8")
    print(out_text, end="")
    return 0


def cmd_export_batch(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    pconf = load_project_config(proj)
    mpath = proj / "batches" / args.batch / "manifest.json"
    manifest = load_json_file(mpath)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)

    targets = manifest.get("added", []) + manifest.get("modified", []) + manifest.get("deprecated", [])
    merged_paths: dict[str, Any] = {}
    for item in targets:
        k = (item["method"].upper(), item["path"])
        if k not in idx:
            print(f"Manifest operation missing in modules: {k[0]} {k[1]}", file=sys.stderr)
            return 1
        merged_paths.setdefault(item["path"], {})[item["method"].lower()] = idx[k]["operation"]

    display_name = str(pconf.get("display_name") or proj.name)
    doc = build_openapi_wrapper(
        {},
        display_name,
        f"{display_name} 批次 {args.batch} 变更交付包。导入 Apifox 时请选择目标模块根目录并保持“不删除未包含资源”。",
        args.batch,
        merged_paths,
    )
    out_dir = proj / "exports" / "batches" / args.batch
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{proj.name}-batch-changes.openapi.json"
    out_text = dump_openapi_json(doc)
    out_file.write_text(out_text, encoding="utf-8")

    errors = validate_contract_file(out_file)
    print(f"Exported single merged batch file: {out_file} ({len(out_text.encode('utf-8')):,} B, {len(targets)} ops)")
    if errors:
        print(f"Validation reported {len(errors)} error(s) in batch export:")
        for err in errors:
            print(f"  - [{err['code']}] {err['message']}")
        return 1
    print("Batch export validation PASSED.")
    return 0


def cmd_export_partner(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    pconf = load_project_config(proj)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)

    prefixes = args.prefix or []
    wanted_tags = set(args.tag or [])
    wanted_paths: set[tuple[str, str]] = set()
    if args.paths_file:
        for line in Path(args.paths_file).read_text(encoding="utf-8").splitlines():
            parts = line.strip().split(maxsplit=1)
            if len(parts) == 2:
                wanted_paths.add((parts[0].upper(), parts[1].strip()))

    selected_paths: dict[str, Any] = {}
    selected_list: list[tuple[str, str, str]] = []
    for (method, route), entry in sorted(idx.items()):
        op = entry["operation"]
        if not args.include_deprecated and op.get("deprecated", False):
            continue
        match_prefix = any(route.startswith(p) for p in prefixes)
        match_tag = bool(wanted_tags & set(op.get("tags") or []))
        match_explicit = (method, route) in wanted_paths
        if match_prefix or match_tag or match_explicit:
            selected_paths.setdefault(route, {})[method.lower()] = op
            selected_list.append((method, route, op.get("summary", "")))

    if not selected_list:
        print("没有匹配到可导出的外部对接接口", file=sys.stderr)
        return 1

    partner_cfg = pconf.get("partner_defaults") or {}
    display_name = str(pconf.get("display_name") or proj.name)
    base_ver = str(pconf.get("latest_version") or "1.0.0")
    info_desc = (
        f"对外对接裁剪包（{args.partner_name}，基线 {base_ver}）。"
        f"测试环境：{partner_cfg.get('staging_url', 'TBD')}；"
        f"鉴权方式：{partner_cfg.get('auth_scheme', 'TBD')}；"
        f"完整接入协议见随包 INTEGRATION.md。"
    )
    doc = build_openapi_wrapper(
        {},
        f"{display_name} - {args.partner_name}",
        info_desc,
        base_ver,
        selected_paths,
    )
    out_dir = proj / "exports" / "partners" / args.partner_name
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{args.partner_name}-api.openapi.json"
    json_path.write_text(dump_openapi_json(doc), encoding="utf-8")

    md = [
        f"# {display_name} — {args.partner_name} 接口对接说明",
        "",
        f"- 基线版本：`{base_ver}`",
        f"- 对接接口数：{len(selected_list)} 个",
        "",
        "## 一、公共环境与地址",
        f"- 测试环境 Base URL：`{partner_cfg.get('staging_url', 'TBD')}`",
        f"- 生产环境 Base URL：`{partner_cfg.get('prod_url', 'TBD')}`",
        "",
        "## 二、公共鉴权与请求头",
        f"- 鉴权方式：{partner_cfg.get('auth_scheme', 'TBD')}",
        f"- 公共请求头：`{', '.join(partner_cfg.get('headers', [])) or '无'}`",
        "",
        "## 三、通用响应包装与错误码约定",
        f"- {partner_cfg.get('response_envelope', '统一返回 HTTP 200 JSON：{code, trace_id, message, data}')}",
        "",
        "## 四、本次授权对接接口清单",
    ] + [f"- `{m} {r}` — {s}" for m, r, s in selected_list]
    md_path = out_dir / "INTEGRATION.md"
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    errors = validate_contract_file(json_path)
    print(f"Exported partner bundle -> {json_path} + {md_path} ({len(selected_list)} ops)")
    if errors:
        print(f"Validation reported {len(errors)} error(s) in partner export:")
        for err in errors:
            print(f"  - [{err['code']}] {err['message']}")
        return 1
    print("Partner export validation PASSED.")
    return 0


def cmd_gen_readme(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    pconf = load_project_config(proj)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)

    by_folder: dict[str, list[tuple[str, str, dict[str, Any], str]]] = {}
    deprecated_items: list[tuple[str, str, str]] = []
    for (method, route), entry in sorted(idx.items()):
        op = entry["operation"]
        folder = primary_business_tag(op)
        rel_file = str(Path(entry["file"]).relative_to(proj))
        by_folder.setdefault(folder, []).append((method, route, op, rel_file))
        if op.get("deprecated", False):
            deprecated_items.append((method, route, op.get("summary", "")))

    batches = sorted((proj / "batches").glob("*/manifest.json")) if (proj / "batches").exists() else []
    lines = [
        f"# {pconf.get('display_name', proj.name)} 接口契约入口目录",
        "",
        "> 本文件由工具从 `modules/`、`project.json` 与 `batches/` 自动派生，**禁止手工修改**。",
        "",
        f"- 技术栈适配器：`{pconf.get('stack', 'php-hyperf')}`",
        f"- 当前最新大版本：`{pconf.get('latest_version', 'N/A')}`（上一版本基线：`{pconf.get('base_tag', 'N/A')}`）",
        f"- 维护文件数：{len(docs)} 份 · 活跃接口：{len(idx) - len(deprecated_items)} 个 · 待确认退场废弃接口：{len(deprecated_items)} 个",
        "",
        "## 各业务模块接口清单（按 Apifox 目录聚合）",
        "",
    ]
    for folder, items in sorted(by_folder.items()):
        lines.append(f"### {folder}（{len(items)}）")
        lines.append("")
        lines.append("| 方法 | 路径 | 接口名称 | 状态 | 版本标签 | 所属维护文件 |")
        lines.append("|---|---|---|---|---|---|")
        for method, route, op, rel in items:
            st = "已废弃 (deprecated)" if op.get("deprecated") else "正常"
            vtags = ", ".join(t for t in (op.get("tags") or [])[1:]) or "—"
            lines.append(f"| `{method}` | `{route}` | {op.get('summary', '')} | {st} | {vtags} | `{rel}` |")
        lines.append("")

    if deprecated_items:
        lines += ["## 待人工确认退场的历史废弃接口", ""]
        for m, r, s in deprecated_items:
            lines.append(f"- `{m} {r}` — {s}")
        lines.append("")

    if batches:
        lines += ["## 大版本批次记录", "", "| 批次 | 状态 | 基线 tag | 新增 | 修改 | 标废弃 | 下线 |", "|---|---|---|---:|---:|---:|---:|"]
        for mp in batches:
            m = load_json_file(mp)
            lines.append(
                f"| `{m.get('batch')}` | {m.get('status', 'draft')} | `{m.get('base_tag', '—')}` | "
                f"{len(m.get('added', []))} | {len(m.get('modified', []))} | "
                f"{len(m.get('deprecated', []))} | {len(m.get('removed', []))} |"
            )
        lines.append("")

    out = proj / "README.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Generated project catalog README -> {out} ({len(idx)} ops)")
    return 0


def cmd_compare_issues(args: argparse.Namespace) -> int:
    """逐条比对前后两次 --json 校验输出，防止修复时旧报错与新报错数量相抵。"""
    before = load_json_file(Path(args.before))
    after = load_json_file(Path(args.after))

    def collect(payload: dict[str, Any]) -> set[tuple[str, str, str]]:
        sigs: set[tuple[str, str, str]] = set()
        for f in payload.get("files") or []:
            fname = Path(f.get("file", "")).name
            for issue in f.get("issues") or []:
                if issue.get("severity", "error") == "error":
                    sigs.add((fname, issue.get("code", ""), issue.get("message", "")))
        return sigs

    old_sigs = collect(before)
    new_sigs = collect(after)
    added = sorted(new_sigs - old_sigs)
    resolved = sorted(old_sigs - new_sigs)

    print(f"基线错误数: {len(old_sigs)}，当前错误数: {len(new_sigs)}，已消除: {len(resolved)}，净新增: {len(added)}")
    if added:
        print("净新增错误清单：")
        for fname, code, msg in added:
            print(f"  - {fname} [{code}] {msg}")
        return 1
    print("无净新增错误。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="write-openapi-json 契约生命周期工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("--project-dir", required=True)

    p_idx = sub.add_parser("index")
    p_idx.add_argument("--project-dir", required=True)

    p_ext = sub.add_parser("extract-op")
    p_ext.add_argument("--project-dir", required=True)
    p_ext.add_argument("--method", required=True)
    p_ext.add_argument("--path", required=True)
    p_ext.add_argument("--out")

    p_split = sub.add_parser("split")
    p_split.add_argument("--project-dir", required=True)
    p_split.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)

    p_ups = sub.add_parser("upsert-op")
    p_ups.add_argument("--project-dir", required=True)
    p_ups.add_argument("--op-file", required=True)
    p_ups.add_argument("--batch")
    p_ups.add_argument("--base-tag")
    p_ups.add_argument("--max-bytes", type=int, default=0)
    p_ups.add_argument("--skip-validate", action="store_true")

    p_dep = sub.add_parser("deprecate-op")
    p_dep.add_argument("--project-dir", required=True)
    p_dep.add_argument("--method", required=True)
    p_dep.add_argument("--path", required=True)
    p_dep.add_argument("--batch")
    p_dep.add_argument("--base-tag")
    p_dep.add_argument("--reason", required=True)

    p_diff = sub.add_parser("semantic-diff")
    p_diff.add_argument("--repo-root", required=True)
    p_diff.add_argument("--modules-rel", required=True)
    p_diff.add_argument("--base")
    p_diff.add_argument("--target", default="WORKTREE")
    p_diff.add_argument("--json", action="store_true")
    p_diff.add_argument("--out")

    p_eb = sub.add_parser("export-batch")
    p_eb.add_argument("--project-dir", required=True)
    p_eb.add_argument("--batch", required=True)

    p_ep = sub.add_parser("export-partner")
    p_ep.add_argument("--project-dir", required=True)
    p_ep.add_argument("--partner-name", required=True)
    p_ep.add_argument("--prefix", action="append", default=[])
    p_ep.add_argument("--tag", action="append", default=[])
    p_ep.add_argument("--paths-file")
    p_ep.add_argument("--include-deprecated", action="store_true")

    p_rm = sub.add_parser("gen-readme")
    p_rm.add_argument("--project-dir", required=True)

    p_cmp = sub.add_parser("compare-issues")
    p_cmp.add_argument("--before", required=True)
    p_cmp.add_argument("--after", required=True)

    args = parser.parse_args()
    handlers = {
        "audit": cmd_audit,
        "index": cmd_index,
        "extract-op": cmd_extract_op,
        "split": cmd_split,
        "upsert-op": cmd_upsert_op,
        "deprecate-op": cmd_deprecate_op,
        "semantic-diff": cmd_semantic_diff,
        "export-batch": cmd_export_batch,
        "export-partner": cmd_export_partner,
        "gen-readme": cmd_gen_readme,
        "compare-issues": cmd_compare_issues,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())

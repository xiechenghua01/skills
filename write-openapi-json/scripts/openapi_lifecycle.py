#!/usr/bin/env python3
"""OpenAPI 契约生命周期与上下文控制工具（Stage 1 核心实现）。

提供以下子命令，用于在独立契约仓中安全维护多项目 OpenAPI 文档：
- init-project     初始化跨项目总索引与单项目目录脚手架
- ingest-check     入仓前批量体检多份 Apifox 导出（重复路径、抓取鉴权头、非 200、疑似出站）
- audit            盘点模块体积、单接口超限分布、重复键与跨文件重复路径
- validate-project 一键运行三项校验（支持 project.json 例外白名单）
- index            生成轻量接口索引（不含 schema，控制模型上下文）
- extract-op       按 METHOD + path 提取单个接口用于小窗口修订
- upsert-op        校验并原子写回单个接口（支持大版本累积 tag 与不加 tag 补漏）
- maintainer-profile 查看/设置/校验本机个人默认 x-apifox-maintainer 配置
- backfill-meta    按源码控制器 git blame 多数行与状态策略回填 x-apifox-* 元数据
- deprecate-op     标记接口 deprecated: true 并写清废弃说明（不直接物理删除）
- remove-op        仅对已标废弃（或 --force）的接口执行物理移除并记录清单
- retag-batch      安全批量替换/清理版本标签并验证语义守恒
- release-batch    将批次清单从 draft 转为 released 并推进基线配置
- split            按业务分组 + 语义路径名将超限模块拆分为 <= max-bytes 子文件
- semantic-diff    基于 Git 快照或目录跨文件语义比对，生成字段与标签级变更报告
- export-batch     按批次清单导出单份合并交付文件（默认给 Apifox 一次导入）
- export-full      无损合并项目全部 modules/ 导出单份全量包（支持指定 WORKTREE 或 Git ref）
- export-agent-sync 为前端 AI Agent 导出紧凑增量联调包（精确旧→新 Diff + 仅变动接口 JSON）
- export-partner   支持声明式白名单与脱敏清洗导出第三方开放 JSON 与 INTEGRATION.md
- export-docs      生成自包含单页静态文档 HTML（Scalar + 离线零依赖回退查看器）
- export-docs-portal 生成跨项目静态文档门户导航 index.html
- sync-apifox      通过 Apifox Open API 将 OpenAPI JSON 推送同步到目标项目
- gen-readme       确定性派生项目入口 README.md 及可选跨项目总索引 README.md
- compare-issues   比对校验 JSON 输出，确保没有隐藏的新增问题
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from _openapi_common import (
    ALLOWED_APIFOX_STATUSES,
    DEPRECATED_COMPATIBLE_STATUSES,
    apply_validation_exceptions,
    build_openapi_wrapper,
    default_maintainer_profile_path,
    dump_openapi_json,
    find_controller_prefix_splits,
    find_duplicate_operations,
    format_apifox_status_label,
    get_default_maintainer,
    index_project_operations,
    is_version_tag,
    iter_operations,
    load_maintainer_profile,
    load_validation_exceptions,
    match_controller_split_exception,
    match_validation_exception,
    merge_operation_tags,
    module_top_domain,
    parse_validation_exceptions,
    primary_business_tag,
    route_controller_prefix,
    save_maintainer_profile,
    strict_json_loads,
)
from _openapi_ownership import build_source_route_ownership_index
from _openapi_delivery import (
    load_partner_configs,
    parse_operation_ref_list,
    render_portal_html,
    render_scalar_docs_html,
    select_partner_operations,
    sync_apifox_openapi,
    validate_partner_configs,
)
from _openapi_diff import (
    compute_semantic_diff,
    diff_operation_fields,
    export_agent_sync_bundle,
    flatten_schema_props,
    pick_default_base_ref,
    render_semantic_diff_markdown,
    resolve_git_ref,
    resolve_repo_root,
)
import validate_openapi
import validate_openapi_request_contract
import validate_openapi_response_contract

DEFAULT_MAX_BYTES = 98304  # 96 KiB 首轮实验参考上限
KEBAB_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
CAPTURE_HEADER_NAMES = {
    "cookie",
    "idsrvsession",
    "useragent",
    "host",
    "accept",
    "acceptencoding",
    "acceptlanguage",
    "connection",
    "referer",
    "origin",
    "contentlength",
}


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


def run_all_validators_on_files(
    files: list[Path],
    exceptions: list[dict[str, Any]] | None = None,
    modules_dir: Path | None = None,
    docs_by_path: dict[Path, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """对一批规范文件运行三项契约校验与可选控制器聚拢校验，统一应用例外白名单。"""
    exc_list = exceptions or []
    seen: dict[str, str] = {}
    file_results: list[dict[str, Any]] = []
    matched_rule_ids: set[int] = set()
    total_errors = 0
    total_waived = 0
    total_hints = 0

    for path in files:
        issues: list[validate_openapi.Issue] = []
        for validator in (
            validate_openapi,
            validate_openapi_request_contract,
            validate_openapi_response_contract,
        ):
            issues.extend(validator.validate(path))

        doc = None
        try:
            doc = load_json_file(path)
        except Exception:
            doc = None
        if isinstance(doc, dict):
            for route, method, _, _ in iter_operations(doc):
                rkey = f"{method.upper()} {route}"
                if rkey in seen and seen[rkey] != str(path):
                    issues.append(
                        validate_openapi.Issue(
                            "DUP-001",
                            f"路径冲突：{rkey} 同时出现在 {seen[rkey]} 与 {path}，同一接口只能在一份契约里定义",
                        )
                    )
                else:
                    seen[rkey] = str(path)

        if exc_list:
            for iss in issues:
                rule = match_validation_exception(iss, exc_list)
                if rule is not None:
                    matched_rule_ids.add(id(rule))
            apply_validation_exceptions(issues, exc_list)

        errs = [i.as_dict() for i in issues if i.severity == "error"]
        waived = [i.as_dict() for i in issues if i.severity == "waived"]
        hints = [i.as_dict() for i in issues if i.severity == "hint"]
        total_errors += len(errs)
        total_waived += len(waived)
        total_hints += len(hints)
        file_results.append(
            {
                "file": str(path),
                "ok": len(errs) == 0,
                "errors": errs,
                "waived": waived,
                "hints": hints,
            }
        )

    project_issues: list[dict[str, str]] = []
    if modules_dir is not None and docs_by_path is not None:
        ctrl_issues, ctrl_matched_ids = find_controller_prefix_splits(
            modules_dir, docs_by_path, exceptions=exc_list
        )
        matched_rule_ids.update(ctrl_matched_ids)
        for iss in ctrl_issues:
            project_issues.append(iss.as_dict())
            if iss.severity == "error":
                total_errors += 1
            elif iss.severity == "waived":
                total_waived += 1
            elif iss.severity == "hint":
                total_hints += 1

        proj_root = modules_dir.parent
        if (proj_root / "partners").exists():
            safe_idx: dict[tuple[str, str], dict[str, Any]] = {}
            for fkey, doc in docs_by_path.items():
                if isinstance(doc, dict):
                    for route, method, op, _ in iter_operations(doc):
                        safe_idx[(method.upper(), route)] = {"file": str(fkey), "operation": op}
            for piss in validate_partner_configs(proj_root, safe_idx):
                project_issues.append(piss.as_dict())
                if piss.severity == "error":
                    total_errors += 1
                elif piss.severity == "waived":
                    total_waived += 1
                elif piss.severity == "hint":
                    total_hints += 1

    unused_rules = [
        {
            "method": r["method"],
            "path": r["path"],
            "codes": sorted(r["codes"]),
            "reason": r["reason"],
        }
        for r in exc_list
        if id(r) not in matched_rule_ids
    ]

    return {
        "ok": total_errors == 0,
        "total_errors": total_errors,
        "total_waived": total_waived,
        "total_hints": total_hints,
        "files": file_results,
        "project_issues": project_issues,
        "unused_exceptions": unused_rules,
    }


def validate_contract_file(
    path: Path,
    exceptions: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """运行全部三项契约校验，应用例外白名单后返回未豁免的错误条目列表。"""
    res = run_all_validators_on_files([path], exceptions=exceptions)
    return res["files"][0]["errors"] if res["files"] else []


def validate_single_operation_doc(
    route: str,
    method: str,
    operation: dict[str, Any],
    file_name: str,
    exceptions: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """在临时规范文件中校验单个操作（跳过跨文件重复检查并继承项目白名单）。"""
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
        return validate_contract_file(tmp_path, exceptions=exceptions)


def sync_doc_top_tags(doc: dict[str, Any]) -> None:
    """根据当前文档实际保留的操作重构/去重顶层 tags 声明。"""
    existing_meta = {
        t["name"]: t
        for t in (doc.get("tags") or [])
        if isinstance(t, dict) and isinstance(t.get("name"), str)
    }
    ordered: list[str] = []
    seen: set[str] = set()
    for _, _, op, _ in iter_operations(doc):
        for tag in op.get("tags") or []:
            if isinstance(tag, str) and tag.strip() and tag not in seen:
                seen.add(tag)
                ordered.append(tag)
    doc["tags"] = [existing_meta.get(t, {"name": t}) for t in ordered] or [{"name": "default"}]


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
    max_bytes = getattr(args, "max_bytes", DEFAULT_MAX_BYTES)
    docs = load_modules_from_dir(proj / "modules")
    dups = find_duplicate_operations(docs)
    total_bytes = 0
    total_ops = 0
    op_sizes: list[tuple[int, str, str, str]] = []
    splittable_oversized: list[tuple[str, int, int]] = []
    single_oversized: list[tuple[str, int, str]] = []

    for path, doc in docs.items():
        raw_bytes = len(path.read_bytes())
        total_bytes += raw_bytes
        cnt = 0
        ops_in_file: list[tuple[str, str]] = []
        for route, method, op, _ in iter_operations(doc):
            cnt += 1
            ops_in_file.append((method.upper(), route))
            wrapped = build_openapi_wrapper({}, "single", "single", "1.0.0", {"/x": {method: op}})
            sz = len(dump_openapi_json(wrapped).encode("utf-8"))
            op_sizes.append((sz, method.upper(), route, str(path.relative_to(proj))))
        total_ops += cnt
        ver = (doc.get("info") or {}).get("version", "")
        rel = str(path.relative_to(proj))
        print(f"  - {rel}: {raw_bytes:,} B ({raw_bytes / 1024:.1f} KiB), {cnt} ops, info.version={ver}")
        if raw_bytes > max_bytes:
            if cnt > 1:
                splittable_oversized.append((rel, raw_bytes, cnt))
            elif cnt == 1:
                m, r = ops_in_file[0]
                single_oversized.append((rel, raw_bytes, f"{m} {r}"))

    op_sizes.sort(key=lambda x: x[0])
    mid = op_sizes[len(op_sizes) // 2][0] if op_sizes else 0
    min_sz = op_sizes[0][0] if op_sizes else 0
    max_sz = op_sizes[-1][0] if op_sizes else 0
    print(f"Files: {len(docs)}, Raw ops: {total_ops}, Total bytes: {total_bytes:,} B ({total_bytes / 1024:.1f} KiB)")
    print(f"Single-op wrapped sizes: min={min_sz:,} B, median={mid:,} B, max={max_sz:,} B (cap={max_bytes:,} B)")
    if splittable_oversized:
        print(f"Splittable oversized files ({len(splittable_oversized)}):")
        for rel, b, c in splittable_oversized:
            print(f"  [SPLIT-CANDIDATE] {rel}: {b:,} B ({c} ops)")
    if single_oversized:
        print(f"Single-op oversized exceptions ({len(single_oversized)}):")
        for rel, b, op_desc in single_oversized:
            print(f"  [SINGLE-OP-EXCEED] {rel}: {b:,} B ({op_desc})")
    if dups:
        print(f"Cross-file duplicate operations detected ({len(dups)}):")
        for m, r, files in dups:
            rels = [str(Path(f).relative_to(proj)) for f in files]
            print(f"  [DUP] {m} {r} -> {', '.join(rels)}")
    else:
        print("Cross-file duplicate operations: 0")

    exceptions = load_validation_exceptions(project_dir=proj)
    ctrl_issues, _ = find_controller_prefix_splits(proj / "modules", docs, exceptions=exceptions)
    ctrl_errs = [i for i in ctrl_issues if i.severity == "error"]
    ctrl_waived = [i for i in ctrl_issues if i.severity == "waived"]
    if ctrl_waived:
        print(f"Waived controller prefix splits ({len(ctrl_waived)}):")
        for iss in ctrl_waived:
            print(f"  [WAIVED-CTRL] {iss.message}")
    if ctrl_errs:
        print(f"Controller prefix splits detected ({len(ctrl_errs)}):")
        for iss in ctrl_errs:
            print(f"  [SPLIT-CTRL] {iss.message}")
    else:
        print("Controller prefix splits across dirs: 0")

    return 1 if (dups or ctrl_errs) else 0


def cmd_validate_project(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    modules_dir = proj / "modules"
    docs = load_modules_from_dir(modules_dir)
    if not docs:
        print(f"未在 {modules_dir} 下找到任何 *.openapi.json 文件", file=sys.stderr)
        return 2
    exceptions = load_validation_exceptions(project_dir=proj)
    res = run_all_validators_on_files(
        list(docs.keys()), exceptions=exceptions, modules_dir=modules_dir, docs_by_path=docs
    )
    unused_fail = bool(args.strict_exceptions and res["unused_exceptions"])

    if args.json:
        payload = dict(res)
        payload["project_dir"] = str(proj)
        if unused_fail:
            payload["ok"] = False
        print(dump_openapi_json(payload), end="")
        return 0 if payload["ok"] else 1

    print(
        f"Project validation: {len(res['files'])} files, "
        f"errors={res['total_errors']}, waived={res['total_waived']}, hints={res['total_hints']}"
    )
    for f in res["files"]:
        rel = str(Path(f["file"]).relative_to(proj))
        for err in f["errors"]:
            print(f"  [ERROR] {rel} [{err['code']}] {err['message']}")
        for w in f["waived"]:
            print(f"  [WAIVED] {rel} [{w['code']}] {w['message']}")
    for piss in res.get("project_issues", []):
        tag = "ERROR" if piss["severity"] == "error" else "WAIVED"
        print(f"  [{tag}] modules/ [{piss['code']}] {piss['message']}")
    if res["unused_exceptions"]:
        print(f"Unused validation_exceptions rules ({len(res['unused_exceptions'])}):")
        for u in res["unused_exceptions"]:
            print(f"  [UNUSED] {u['method']} {u['path']} {u['codes']} — {u['reason']}")
    if res["total_errors"] or unused_fail:
        print("Project validation FAILED.")
        return 1
    print("Project validation PASSED.")
    return 0


def cmd_init_project(args: argparse.Namespace) -> int:
    project_id = args.project_id.strip()
    if not KEBAB_ID_RE.fullmatch(project_id):
        print(f"project_id 必须是 kebab-case: {project_id}", file=sys.stderr)
        return 2
    repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else Path.cwd().resolve()
    proj = repo_root / "projects" / project_id
    mods = proj / "modules"
    mods.mkdir(parents=True, exist_ok=True)

    gitignore = repo_root / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(".DS_Store\n__pycache__/\n*.pyc\ntmp/\n.idea/\n.vscode/\n", encoding="utf-8")

    cfg_path = proj / "project.json"
    if cfg_path.exists():
        print(f"project.json already exists (preserved): {cfg_path}")
    else:
        cfg = {
            "project_id": project_id,
            "display_name": args.display_name,
            "stack": args.stack,
            "source_repo": args.source_repo or "",
            "latest_version": args.latest_version or "v1.0.0",
            "base_tag": "",
            "validation_exceptions": [],
            "partner_defaults": {
                "staging_url": "TBD",
                "prod_url": "TBD",
                "auth_scheme": "Bearer JWT（不写入单接口契约）",
                "headers": ["Authorization: Bearer <token>"],
                "response_envelope": "统一 HTTP 200 JSON：{code, trace_id, message, data}",
            },
        }
        cfg_path.write_text(dump_openapi_json(cfg), encoding="utf-8")
        print(f"Initialized project config -> {cfg_path}")

    cmd_gen_readme(argparse.Namespace(project_dir=str(proj), repo_root=str(repo_root)))
    return 0


def cmd_ingest_check(args: argparse.Namespace) -> int:
    input_paths: list[Path] = []
    for raw in args.inputs or []:
        input_paths.append(Path(raw).expanduser().resolve())
    if args.input_dir:
        input_dir = Path(args.input_dir).expanduser().resolve()
        input_paths.extend(sorted(input_dir.glob("*.json")))
    unique_paths = list(dict.fromkeys(input_paths))
    if not unique_paths:
        print("请通过 --inputs 或 --input-dir 提供至少一个导出 JSON 文件", file=sys.stderr)
        return 2

    op_sources: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    file_summaries: list[dict[str, Any]] = []
    suspicious_headers: list[dict[str, str]] = []
    non_200_ops: list[dict[str, Any]] = []
    outbound_candidates: list[dict[str, str]] = []
    forbidden_hits: list[dict[str, Any]] = []

    for path in unique_paths:
        try:
            doc = strict_json_loads(path.read_text(encoding="utf-8"), str(path))
        except Exception as exc:
            file_summaries.append({"file": str(path), "error": str(exc), "ops": 0})
            continue
        if not isinstance(doc, dict):
            file_summaries.append({"file": str(path), "error": "根节点不是对象", "ops": 0})
            continue

        top_forbid = sorted(set(validate_openapi.FORBIDDEN_KEYS) & set(doc))
        if top_forbid or doc.get("servers"):
            forbidden_hits.append(
                {
                    "file": path.name,
                    "top_forbidden": top_forbid,
                    "has_servers": bool(doc.get("servers")),
                }
            )

        cnt = 0
        for route, method, op, _ in iter_operations(doc):
            cnt += 1
            m_up = method.upper()
            op_sources.setdefault((m_up, route), []).append((path.name, op))

            for param in op.get("parameters") or []:
                if isinstance(param, dict) and param.get("in") == "header":
                    norm = validate_openapi.normalize_field_name(param.get("name"))
                    if norm in validate_openapi.AUTH_FIELD_NAMES or norm in CAPTURE_HEADER_NAMES:
                        suspicious_headers.append(
                            {
                                "file": path.name,
                                "method": m_up,
                                "path": route,
                                "header": str(param.get("name")),
                            }
                        )

            resps = op.get("responses") or {}
            extra_codes = [str(k) for k in resps if str(k) != "200"] if isinstance(resps, dict) else []
            if "200" not in (resps if isinstance(resps, dict) else {}) or extra_codes:
                non_200_ops.append(
                    {"file": path.name, "method": m_up, "path": route, "codes": sorted(str(k) for k in resps)}
                )

            text_blob = f"{route} {op.get('summary', '')} {op.get('description', '')}".lower()
            if "http://" in text_blob or "https://" in text_blob or "/openapi/" in route.lower():
                outbound_candidates.append(
                    {"file": path.name, "method": m_up, "path": route, "summary": str(op.get("summary", ""))}
                )

        file_summaries.append({"file": path.name, "ops": cnt, "bytes": len(path.read_bytes())})

    duplicates: list[dict[str, Any]] = []
    for (m_up, route), occ in sorted(op_sources.items()):
        if len(occ) > 1:
            first_op = occ[0][1]
            identical = all(o == first_op for _, o in occ[1:])
            sources = [
                {
                    "file": fn,
                    "summary": str(o.get("summary") or ""),
                    "primary_tag": primary_business_tag(o),
                    "version_tags": [t for t in (o.get("tags") or []) if isinstance(t, str) and is_version_tag(t)],
                }
                for fn, o in occ
            ]
            primaries = list(dict.fromkeys(s["primary_tag"] for s in sources))
            duplicates.append(
                {
                    "method": m_up,
                    "path": route,
                    "files": [fn for fn, _ in occ],
                    "identical": identical,
                    "primary_tag_conflict": len(primaries) > 1,
                    "primary_tags": primaries,
                    "sources": sources,
                }
            )

    existing_collisions: list[dict[str, Any]] = []
    prefix_buckets: dict[str, dict[str, Any]] = {}
    for (m_up, route), occ in sorted(op_sources.items()):
        pref = route_controller_prefix(route)
        pb = prefix_buckets.setdefault(pref.lower(), {"prefix": pref, "top_roots": {}, "project_domains": {}})
        for fn, o in occ:
            ptag = primary_business_tag(o)
            top_root = ptag.split("/", 1)[0]
            pb["top_roots"].setdefault(top_root, set()).add(fn)

    proj_arg = getattr(args, "project_dir", None)
    if proj_arg:
        proj = Path(proj_arg).expanduser().resolve()
        modules_dir = proj / "modules"
        existing_docs = load_modules_from_dir(modules_dir)
        existing_idx = index_project_operations(existing_docs)
        for (m_up, route), ex in sorted(existing_idx.items()):
            pref = route_controller_prefix(route)
            pb = prefix_buckets.setdefault(pref.lower(), {"prefix": pref, "top_roots": {}, "project_domains": {}})
            ex_rel = str(Path(ex["file"]).relative_to(proj))
            ex_primary = primary_business_tag(ex["operation"])
            pb["top_roots"].setdefault(ex_primary.split("/", 1)[0], set()).add(f"[project] {ex_rel}")
            pb["project_domains"].setdefault(module_top_domain(modules_dir, Path(ex["file"])), set()).add(ex_rel)
            if (m_up, route) in op_sources:
                incoming_sources = [
                    {
                        "file": fn,
                        "primary_tag": primary_business_tag(o),
                        "version_tags": [t for t in (o.get("tags") or []) if isinstance(t, str) and is_version_tag(t)],
                    }
                    for fn, o in op_sources[(m_up, route)]
                ]
                tag_conflict = any(s["primary_tag"] != ex_primary for s in incoming_sources)
                existing_collisions.append(
                    {
                        "method": m_up,
                        "path": route,
                        "existing_file": ex_rel,
                        "existing_primary_tag": ex_primary,
                        "existing_tags": ex["operation"].get("tags", []),
                        "primary_tag_conflict": tag_conflict,
                        "incoming": incoming_sources,
                    }
                )

    prefix_conflicts: list[dict[str, Any]] = []
    for norm_pref in sorted(prefix_buckets):
        pb = prefix_buckets[norm_pref]
        if len(pb["top_roots"]) > 1 or len(pb["project_domains"]) > 1:
            prefix_conflicts.append(
                {
                    "prefix": pb["prefix"],
                    "top_tag_roots": {k: sorted(v) for k, v in sorted(pb["top_roots"].items())},
                    "project_domains": {k: sorted(v) for k, v in sorted(pb["project_domains"].items())},
                }
            )

    report = {
        "files": file_summaries,
        "unique_operations": len(op_sources),
        "duplicates": duplicates,
        "existing_project_collisions": existing_collisions,
        "controller_prefix_conflicts": prefix_conflicts,
        "suspicious_headers": suspicious_headers,
        "non_200_operations": non_200_ops,
        "outbound_candidates": outbound_candidates,
        "top_level_cleanup": forbidden_hits,
    }

    if args.json:
        out_text = dump_openapi_json(report)
    else:
        lines = [
            "# Apifox 导出入仓预检报告（ingest-check）",
            "",
            f"- 扫描文件数：{len(file_summaries)} 份 · 去重后唯一接口：{len(op_sources)} 个",
            f"- 跨导出重复接口：{len(duplicates)} 个 · 与现有项目重名：{len(existing_collisions)} 个 · 控制器前缀分裂：{len(prefix_conflicts)} 组 · 疑似抓包/鉴权头：{len(suspicious_headers)} 处 · 含非 200 响应：{len(non_200_ops)} 个 · 疑似出站调用候选：{len(outbound_candidates)} 个",
            "",
            "## 1. 输入文件盘点",
        ]
        for fs in file_summaries:
            if "error" in fs:
                lines.append(f"- `{fs['file']}` — 解析失败：{fs['error']}")
            else:
                lines.append(f"- `{fs['file']}` — {fs['ops']} ops ({fs['bytes']:,} B)")
        lines += ["", "## 2. 跨导出重复接口（主目录标签冲突须保留原所属模块）"]
        for d in duplicates:
            tag = "内容完全一致" if d["identical"] else "定义存在差异，须回代码裁决"
            pt = f"；**tags[0] 冲突**: {' vs '.join(d['primary_tags'])}" if d["primary_tag_conflict"] else ""
            lines.append(f"- `{d['method']} {d['path']}`（{tag}{pt}）-> {', '.join(d['files'])}")
        if not duplicates:
            lines.append("- （无）")
        if proj_arg:
            lines += ["", "## 2.1 与已有项目契约仓重叠（锁定原文件与原 tags[0]，仅并集追加版本）"]
            for ec in existing_collisions:
                flag = "【主目录冲突：严禁覆盖】" if ec["primary_tag_conflict"] else "主目录一致"
                inc_desc = ", ".join(f"{s['file']}:{s['primary_tag']}" for s in ec["incoming"])
                lines.append(
                    f"- `{ec['method']} {ec['path']}` {flag}：现有 `{ec['existing_file']}` (`{ec['existing_primary_tag']}`) vs 导入 ({inc_desc})"
                )
            if not existing_collisions:
                lines.append("- （无）")
        lines += ["", "## 2.2 控制器前缀跨顶层分组冲突（防止同控制器拆散）"]
        for pc in prefix_conflicts:
            roots = "；".join(f"{r} ({', '.join(fs)})" for r, fs in pc["top_tag_roots"].items())
            lines.append(f"- `{pc['prefix']}*` 跨越多个顶层目录/标签根：{roots}")
        if not prefix_conflicts:
            lines.append("- （无）")
        lines += ["", "## 3. 疑似抓包/网关鉴权 Header（入仓前核查清理）"]
        for sh in suspicious_headers:
            lines.append(f"- `{sh['method']} {sh['path']}` (`{sh['file']}`): header `{sh['header']}`")
        if not suspicious_headers:
            lines.append("- （无）")
        lines += ["", "## 4. 非 200 / 缺失 200 响应清单"]
        for nr in non_200_ops:
            lines.append(f"- `{nr['method']} {nr['path']}` (`{nr['file']}`): codes={nr['codes']}")
        if not non_200_ops:
            lines.append("- （无）")
        lines += ["", "## 5. 疑似出站/三方外调候选（人工核对路由表后决定保留或剔除）"]
        for oc in outbound_candidates:
            lines.append(f"- `{oc['method']} {oc['path']}` — {oc['summary']} (`{oc['file']}`)")
        if not outbound_candidates:
            lines.append("- （无）")
        out_text = "\n".join(lines) + "\n"

    if args.out:
        Path(args.out).write_text(out_text, encoding="utf-8")
    print(out_text, end="")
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
    op = copy.deepcopy(payload["operation"])

    modules_dir = proj / "modules"
    docs = load_modules_from_dir(modules_dir)
    idx = index_project_operations(docs)
    key = (method.upper(), route)
    exceptions = load_validation_exceptions(project_dir=proj)

    profile_maintainer = get_default_maintainer()
    arg_maintainer = (getattr(args, "maintainer", None) or "").strip()
    arg_status = (getattr(args, "status", None) or "").strip()

    if key in idx:
        existing_op = idx[key]["operation"]
        target_path = Path(idx[key]["file"])
        category = "modified"
        merged_tags, ignored_primary = merge_operation_tags(
            existing_op,
            op,
            batch_tag=args.batch,
            retag_primary=bool(getattr(args, "retag_primary", False)),
        )
        op["tags"] = merged_tags
        if ignored_primary:
            print(
                f"提示：{method.upper()} {route} 锁定原有主目录标签 {merged_tags[0]!r}，"
                f"已忽略冲突目录标签 {ignored_primary!r}（如需主动迁移主目录请显式传入 --retag-primary）",
                file=sys.stderr,
            )
        # 修订已有接口：默认保留原责任人与原状态，防止协作修改误抢原作者归属
        if arg_maintainer:
            op["x-apifox-maintainer"] = arg_maintainer
        elif not str(op.get("x-apifox-maintainer") or "").strip():
            prev_maint = str(existing_op.get("x-apifox-maintainer") or "").strip()
            if prev_maint:
                op["x-apifox-maintainer"] = prev_maint
            elif profile_maintainer:
                op["x-apifox-maintainer"] = profile_maintainer
        if arg_status:
            op["x-apifox-status"] = arg_status
        elif not str(op.get("x-apifox-status") or "").strip() and str(existing_op.get("x-apifox-status") or "").strip():
            op["x-apifox-status"] = existing_op["x-apifox-status"]
    else:
        if arg_maintainer:
            op["x-apifox-maintainer"] = arg_maintainer
        elif not str(op.get("x-apifox-maintainer") or "").strip() and profile_maintainer:
            op["x-apifox-maintainer"] = profile_maintainer
        if arg_status:
            op["x-apifox-status"] = arg_status
        elif not str(op.get("x-apifox-status") or "").strip() and profile_maintainer:
            op["x-apifox-status"] = "deprecated" if bool(op.get("deprecated", False)) else "developing"
        append_batch_tag_idempotent(op, args.batch)
        rel = payload.get("target_file") or payload.get("source_file") or "modules/default.openapi.json"
        target_path = proj / rel
        category = "added"
        if modules_dir.exists() and target_path.resolve().is_relative_to(modules_dir.resolve()):
            prefix = route_controller_prefix(route)
            target_domain = module_top_domain(modules_dir, target_path)
            other_domains = sorted(
                {
                    module_top_domain(modules_dir, Path(p))
                    for p, d in docs.items()
                    for r, _, _, _ in iter_operations(d)
                    if route_controller_prefix(r).lower() == prefix.lower()
                    and module_top_domain(modules_dir, Path(p)) != target_domain
                }
            )
            if (
                other_domains
                and not getattr(args, "allow_split_controller", False)
                and match_controller_split_exception(prefix, exceptions) is None
            ):
                print(
                    f"原子写回被拦截：[CTRL-001] 控制器前缀 {prefix!r} 已归属于 {', '.join(other_domains)}/，"
                    f"禁止拆散写入 {target_domain}/；请合并到原控制器目录下（或登记 CTRL-001 例外 / 传入 --allow-split-controller）",
                    file=sys.stderr,
                )
                return 1

    if not args.skip_validate:
        errors = validate_single_operation_doc(route, method, op, "single-op-check.openapi.json", exceptions=exceptions)
        if errors:
            print(f"原子写回被拦截：{method.upper()} {route} 未通过契约校验：", file=sys.stderr)
            for err in errors:
                print(f"  - [{err['code']}] {err['message']}", file=sys.stderr)
            return 1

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
    sync_doc_top_tags(doc)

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
    dep_status = (getattr(args, "status", None) or "").strip()
    if dep_status:
        op["x-apifox-status"] = dep_status
    elif "x-apifox-status" in op:
        op["x-apifox-status"] = "deprecated"

    dep_section = f"\n\n### 废弃说明\n- 废弃版本：{args.batch or '待定'}\n- 原因与替代方案：{args.reason}"
    desc = op.get("description", "")
    if "### 废弃说明" not in desc:
        op["description"] = desc.rstrip() + dep_section

    append_batch_tag_idempotent(op, args.batch)
    if args.batch:
        doc.setdefault("info", {})["version"] = args.batch
        sync_doc_top_tags(doc)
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


def cmd_remove_op(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    idx = index_project_operations(docs)
    key = (args.method.upper(), args.path)
    if key not in idx:
        print(f"Operation not found: {key[0]} {key[1]}", file=sys.stderr)
        return 1
    target_path = Path(idx[key]["file"])
    doc = docs[target_path]
    method_low = args.method.lower()
    op = doc["paths"][args.path][method_low]
    if not args.force and not bool(op.get("deprecated", False)):
        print(
            f"拒绝直接物理删除未标废弃的接口 {key[0]} {key[1]}；请先运行 deprecate-op 或在确认下线后传 --force",
            file=sys.stderr,
        )
        return 1

    del doc["paths"][args.path][method_low]
    if not doc["paths"][args.path]:
        del doc["paths"][args.path]

    rel_mod = str(target_path.relative_to(proj))
    if not doc["paths"]:
        target_path.unlink()
        print(f"Removed {key[0]} {key[1]} and deleted empty module {rel_mod}")
    else:
        sync_doc_top_tags(doc)
        if args.batch:
            doc.setdefault("info", {})["version"] = args.batch
        target_path.write_text(dump_openapi_json(doc), encoding="utf-8")
        print(f"Removed {key[0]} {key[1]} from {rel_mod}")

    if args.batch:
        mpath = proj / "batches" / args.batch / "manifest.json"
        if mpath.exists():
            manifest = load_json_file(mpath)
            for cat in ("added", "modified", "deprecated"):
                manifest[cat] = [
                    x
                    for x in (manifest.get(cat) or [])
                    if not (x.get("method") == key[0] and x.get("path") == args.path)
                ]
            mpath.write_text(dump_openapi_json(manifest), encoding="utf-8")
        update_manifest(
            proj,
            args.batch,
            "removed",
            {
                "method": key[0],
                "path": args.path,
                "module": rel_mod,
                "reason": args.reason,
            },
            base_tag=args.base_tag,
        )
    return 0


def cmd_retag_batch(args: argparse.Namespace) -> int:
    if not args.remove and not args.to_tag:
        print("必须指定 --to <新标签> 或 --remove", file=sys.stderr)
        return 2
    proj = Path(args.project_dir)
    docs = load_modules_from_dir(proj / "modules")
    before_idx = index_project_operations(docs)

    def strip_tags(op_obj: dict[str, Any]) -> dict[str, Any]:
        c = copy.deepcopy(op_obj)
        c.pop("tags", None)
        return c

    before_core = {k: strip_tags(v["operation"]) for k, v in before_idx.items()}
    from_tag = args.from_tag.strip()
    to_tag = "" if args.remove else str(args.to_tag).strip()

    changed_ops = 0
    changed_files: list[str] = []
    updated_docs: dict[Path, dict[str, Any]] = {}

    for path, doc in docs.items():
        file_dirty = False
        new_doc = copy.deepcopy(doc)
        for _, _, op, _ in iter_operations(new_doc):
            orig_tags = [t for t in (op.get("tags") or []) if isinstance(t, str) and t.strip()]
            if from_tag in orig_tags:
                new_tags: list[str] = []
                for t in orig_tags:
                    cand = to_tag if t == from_tag else t
                    if cand and cand not in new_tags:
                        new_tags.append(cand)
                if not new_tags:
                    new_tags = ["default"]
                if new_tags != orig_tags:
                    op["tags"] = new_tags
                    changed_ops += 1
                    file_dirty = True

        if not args.no_info_version:
            info = new_doc.get("info")
            if isinstance(info, dict) and info.get("version") == from_tag:
                info["version"] = to_tag or "1.0.0"
                file_dirty = True

        if file_dirty:
            sync_doc_top_tags(new_doc)
            updated_docs[path] = new_doc
            changed_files.append(str(path.relative_to(proj)))

    after_merged = {**docs, **updated_docs}
    after_idx = index_project_operations(after_merged)
    if set(before_idx.keys()) != set(after_idx.keys()):
        raise RuntimeError("标签替换守恒校验失败：接口集合发生变化")
    for k in before_core:
        if before_core[k] != strip_tags(after_idx[k]["operation"]):
            raise RuntimeError(f"标签替换守恒校验失败：除标签外字段发生变化 {k[0]} {k[1]}")

    if not args.dry_run:
        for path, new_doc in updated_docs.items():
            path.write_text(dump_openapi_json(new_doc), encoding="utf-8")

        cfg_path = proj / "project.json"
        if cfg_path.exists():
            pconf = load_json_file(cfg_path)
            if pconf.get("latest_version") == from_tag and to_tag:
                pconf["latest_version"] = to_tag
                cfg_path.write_text(dump_openapi_json(pconf), encoding="utf-8")
            base_tag_val = str(pconf.get("base_tag") or "")
            if from_tag and from_tag in base_tag_val:
                print(f"Note: project.json base_tag ({base_tag_val}) still references '{from_tag}'; update manually if git tag was renamed.")

        if args.migrate_manifest and to_tag:
            old_m = proj / "batches" / from_tag / "manifest.json"
            new_dir = proj / "batches" / to_tag
            new_m = new_dir / "manifest.json"
            if old_m.exists():
                if new_m.exists():
                    print(f"目标清单已存在，未覆盖：{new_m}", file=sys.stderr)
                    return 1
                manifest = load_json_file(old_m)
                manifest["batch"] = to_tag
                new_dir.mkdir(parents=True, exist_ok=True)
                new_m.write_text(dump_openapi_json(manifest), encoding="utf-8")
                old_m.unlink()
                try:
                    old_m.parent.rmdir()
                except OSError:
                    pass

    action_label = f"'{from_tag}' -> {'(removed)' if not to_tag else repr(to_tag)}"
    mode_label = "[DRY-RUN] " if args.dry_run else ""
    print(f"{mode_label}Retagged {action_label}: {changed_ops} ops across {len(changed_files)} files (conservation PASSED).")
    return 0


def cmd_release_batch(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir)
    pconf = load_project_config(proj)
    project_id = str(pconf.get("project_id") or proj.name)
    batch = args.batch.strip()
    mpath = proj / "batches" / batch / "manifest.json"
    if not mpath.exists():
        print(f"批次清单不存在：{mpath}", file=sys.stderr)
        return 1

    docs = load_modules_from_dir(proj / "modules")
    exceptions = load_validation_exceptions(project_dir=proj)
    val_res = run_all_validators_on_files(list(docs.keys()), exceptions=exceptions)
    if not val_res["ok"]:
        print(f"发版拦截：存在 {val_res['total_errors']} 项未豁免校验错误，请先修复后再发布", file=sys.stderr)
        return 1

    git_tag = (args.git_tag or f"{project_id}/{batch}").strip()
    manifest = load_json_file(mpath)
    promoted_ops = 0
    if not getattr(args, "keep_status", False):
        batch_refs = {
            (str(item.get("method") or "").upper(), str(item.get("path") or ""))
            for item in [*(manifest.get("added") or []), *(manifest.get("modified") or [])]
            if isinstance(item, dict)
        }
        promotable = {"developing", "integrating", "testing", "exception"}
        for doc_path, doc in sorted(docs.items()):
            doc_changed = False
            for route, method, op, _ in iter_operations(doc):
                in_batch = batch in (op.get("tags") or []) or (method.upper(), route) in batch_refs
                if not in_batch or bool(op.get("deprecated", False)):
                    continue
                if op.get("x-apifox-status") in promotable:
                    op["x-apifox-status"] = "released"
                    doc_changed = True
                    promoted_ops += 1
            if doc_changed and not args.dry_run:
                doc_path.write_text(dump_openapi_json(doc), encoding="utf-8")

    if not args.dry_run:
        manifest["status"] = "released"
        manifest["released_tag"] = git_tag
        manifest["released_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        mpath.write_text(dump_openapi_json(manifest), encoding="utf-8")

        pconf["latest_version"] = batch
        pconf["base_tag"] = git_tag
        (proj / "project.json").write_text(dump_openapi_json(pconf), encoding="utf-8")
        cmd_gen_readme(argparse.Namespace(project_dir=str(proj), repo_root=None))

    mode = "[DRY-RUN] " if args.dry_run else ""
    promo_note = f", promoted_to_released={promoted_ops}" if promoted_ops else ""
    print(f"{mode}Released batch '{batch}' -> manifest status=released, base_tag={git_tag} (waived={val_res['total_waived']}{promo_note}).")
    print(f"Suggested git commands (run manually after review):")
    print(f"  git add projects/{project_id}")
    print(f"  git commit -m \"chore({project_id}): release {batch}\"")
    print(f"  git tag -a {git_tag} -m \"{project_id} {batch}\"")
    return 0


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

    base_idx = index_project_operations(base_docs) if base_docs else {}
    target_idx = index_project_operations(target_docs) if target_docs else {}
    diff_data = compute_semantic_diff(
        base_idx, target_idx, base_ref, args.target, len(base_docs), len(target_docs)
    )

    if args.json:
        out_text = dump_openapi_json(diff_data)
    else:
        out_text = render_semantic_diff_markdown(diff_data)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_text, encoding="utf-8")
    print(out_text, end="")
    return 0


def write_and_validate_export(
    out_file: Path,
    doc: dict[str, Any],
    exceptions: list[dict[str, Any]],
    label: str,
    op_count: int,
    extra_note: str = "",
) -> int:
    """写盘导出文件并统一执行三项契约校验与白名单汇总。"""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_text = dump_openapi_json(doc)
    out_file.write_text(out_text, encoding="utf-8")

    val = run_all_validators_on_files([out_file], exceptions=exceptions)
    errors = val["files"][0]["errors"]
    waived = val["files"][0]["waived"]
    byte_len = len(out_text.encode("utf-8"))
    print(f"Exported {label}: {out_file} ({byte_len:,} B / {byte_len / 1024 / 1024:.2f} MiB, {op_count} ops)")
    if extra_note:
        print(extra_note)
    if waived:
        print(f"Export waived {len(waived)} registered exception(s).")
    if errors:
        print(f"Validation reported {len(errors)} error(s) in {label}:")
        for err in errors:
            print(f"  - [{err['code']}] {err['message']}")
        return 1
    print(f"{label} validation PASSED.")
    return 0


def load_modules_and_config_at_ref(
    proj: Path, ref: str, repo_root_arg: str | None = None
) -> tuple[dict[Any, dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """从 WORKTREE 或指定 Git ref 加载模块文档、项目配置与校验例外。"""
    if ref == "WORKTREE":
        docs = load_modules_from_dir(proj / "modules")
        pconf = load_project_config(proj)
        exceptions = load_validation_exceptions(project_dir=proj)
        return docs, pconf, exceptions

    if repo_root_arg:
        repo_root = Path(repo_root_arg).expanduser().resolve()
    else:
        top = subprocess.run(
            ["git", "-C", str(proj), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        repo_root = Path(top).resolve()

    rel_proj = proj.resolve().relative_to(repo_root).as_posix()
    docs = load_modules_from_git(repo_root, ref, f"{rel_proj}/modules")
    show_cfg = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{ref}:{rel_proj}/project.json"],
        capture_output=True,
        text=True,
    )
    if show_cfg.returncode == 0 and show_cfg.stdout.strip():
        pconf = strict_json_loads(show_cfg.stdout, f"{ref}:{rel_proj}/project.json")
        if "validation_exceptions" in pconf:
            exceptions = parse_validation_exceptions(pconf.get("validation_exceptions"))
        else:
            exceptions = load_validation_exceptions(project_dir=proj)
    else:
        pconf = load_project_config(proj)
        exceptions = load_validation_exceptions(project_dir=proj)
    return docs, pconf, exceptions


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
    out_file = proj / "exports" / "batches" / args.batch / f"{proj.name}-batch-changes.openapi.json"
    exceptions = load_validation_exceptions(project_dir=proj)
    return write_and_validate_export(out_file, doc, exceptions, "Batch export", len(targets))


def _build_full_openapi_doc(
    proj: Path,
    ref: str = "WORKTREE",
    repo_root_arg: str | None = None,
    version_override: str | None = None,
    exclude_deprecated: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """无损合成完整 OpenAPI 文档及统计元信息，供 export-full / export-docs / sync-apifox 共用。"""
    docs, pconf, exceptions = load_modules_and_config_at_ref(proj, ref, repo_root_arg)
    if not docs:
        return None, pconf, exceptions, {}
    idx = index_project_operations(docs)

    merged_paths: dict[str, Any] = {}
    active_count = 0
    deprecated_count = 0
    for (method, route), entry in sorted(idx.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        op = entry["operation"]
        is_dep = bool(op.get("deprecated", False))
        if exclude_deprecated and is_dep:
            continue
        if is_dep:
            deprecated_count += 1
        else:
            active_count += 1
        merged_paths.setdefault(route, {})[method.lower()] = op

    total_ops = active_count + deprecated_count
    if total_ops == 0:
        return None, pconf, exceptions, {"empty_ops": True}

    project_id = str(pconf.get("project_id") or proj.name)
    display_name = str(pconf.get("display_name") or project_id)
    out_version = version_override
    if not out_version:
        if ref == "WORKTREE" and (proj / "batches").exists():
            draft_batches = []
            for mp in sorted((proj / "batches").glob("*/manifest.json")):
                m = load_json_file(mp)
                if m.get("status") == "draft" and m.get("batch"):
                    draft_batches.append(str(m["batch"]))
            if draft_batches:
                out_version = draft_batches[-1]
        if not out_version and ref != "WORKTREE" and "/" in ref:
            tail = ref.rsplit("/", 1)[-1]
            if re.match(r"^v\d+(?:\.\d+)+$", tail):
                out_version = tail
        if not out_version:
            out_version = str(pconf.get("latest_version") or "1.0.0")

    doc = build_openapi_wrapper(
        {},
        display_name,
        f"{display_name} 全量接口契约合并包（版本 {out_version}，来源 {ref}，共 {total_ops} 个接口）。导入 Apifox 时请选择目标模块根目录并采用默认覆盖模式；本文件仅供导入，维护源仍在 modules/。",
        out_version,
        merged_paths,
    )
    meta = {
        "project_id": project_id,
        "display_name": display_name,
        "version": out_version,
        "ref": ref,
        "active_count": active_count,
        "deprecated_count": deprecated_count,
        "total_ops": total_ops,
    }
    return doc, pconf, exceptions, meta


def cmd_export_full(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir).resolve()
    ref = (args.ref or "WORKTREE").strip()
    doc, _, exceptions, meta = _build_full_openapi_doc(
        proj,
        ref=ref,
        repo_root_arg=args.repo_root,
        version_override=args.version,
        exclude_deprecated=bool(args.exclude_deprecated),
    )
    if doc is None:
        msg = "没有可导出的接口" if meta.get("empty_ops") else f"在 {ref} 未找到任何模块契约文件"
        print(msg, file=sys.stderr)
        return 1

    out_version = meta["version"]
    project_id = meta["project_id"]
    out_file = (
        Path(args.out).expanduser().resolve()
        if args.out
        else proj / "exports" / "full" / out_version / f"{project_id}-full.openapi.json"
    )
    note = (
        f"Summary: version={out_version}, ref={ref}, active={meta['active_count']}, deprecated={meta['deprecated_count']} "
        f"(Apifox 导入提示：选目标模块「根目录」并采用默认覆盖模式)"
    )
    return write_and_validate_export(out_file, doc, exceptions, "Full export", meta["total_ops"], extra_note=note)


def cmd_export_agent_sync(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir).resolve()
    repo_root = resolve_repo_root(proj, args.repo_root)
    rel_proj = proj.relative_to(repo_root).as_posix()
    rel_modules = f"{rel_proj}/modules"
    target_ref = (args.target or "WORKTREE").strip()

    if target_ref == "WORKTREE":
        target_docs = load_modules_from_dir(proj / "modules")
        pconf = load_project_config(proj)
        head_commit = resolve_git_ref(repo_root, "HEAD")
    else:
        target_docs, pconf, _ = load_modules_and_config_at_ref(proj, target_ref, str(repo_root))
        head_commit = resolve_git_ref(repo_root, target_ref)
    if not target_docs:
        print(f"在 {target_ref} 未找到任何模块契约文件", file=sys.stderr)
        return 1

    explicit_base = (args.base or "").strip()
    if explicit_base.upper() == "EMPTY":
        base_ref = "EMPTY"
        base_commit = None
        base_docs: dict[Any, dict[str, Any]] = {}
    else:
        base_ref = explicit_base or (pick_default_base_ref(repo_root, pconf, target_ref) or "")
        if not base_ref:
            base_ref = "EMPTY"
            base_commit = None
            base_docs = {}
        else:
            base_commit = resolve_git_ref(repo_root, base_ref)
            if base_commit is None:
                print(f"指定的 --base Git 引用不存在: {base_ref}", file=sys.stderr)
                return 2
            if head_commit and base_commit == head_commit and not explicit_base:
                base_ref = "EMPTY"
                base_commit = None
                base_docs = {}
            else:
                base_docs = load_modules_from_git(repo_root, base_ref, rel_modules)

    since_docs: dict[Any, dict[str, Any]] | None = None
    since_commit: str | None = None
    since_ref = (args.since or "").strip() or None
    if since_ref:
        if since_ref.upper() == "EMPTY":
            since_docs = {}
        else:
            since_commit = resolve_git_ref(repo_root, since_ref)
            if since_commit is None:
                print(f"指定的 --since Git 引用不存在: {since_ref}", file=sys.stderr)
                return 2
            since_docs = load_modules_from_git(repo_root, since_ref, rel_modules)

    target_slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", target_ref).strip("-") or "worktree"
    out_dir = (
        Path(args.out_dir).expanduser().resolve()
        if args.out_dir
        else proj / "exports" / "agent-sync" / target_slug
    )
    meta = export_agent_sync_bundle(
        proj,
        pconf,
        base_docs,
        target_docs,
        base_ref,
        target_ref,
        out_dir,
        base_commit,
        head_commit,
        since_docs=since_docs,
        since_ref=since_ref,
        since_commit=since_commit,
    )
    c = meta["counts_vs_base"]
    print(
        f"Exported frontend agent sync bundle: {out_dir} "
        f"(base={base_ref}, +{c['added']} ~{c['modified']} dep={c['newly_deprecated']} -{c['removed']})"
    )
    if meta["counts_since"] is not None:
        sc = meta["counts_since"]
        print(
            f"Since {since_ref}: +{sc['added']} ~{sc['modified']} dep={sc['newly_deprecated']} -{sc['removed']}"
        )
    return 0


def _export_single_partner(
    proj: Path,
    pconf: dict[str, Any],
    idx: dict[tuple[str, str], dict[str, Any]],
    exceptions: list[dict[str, Any]],
    partner_id: str,
    partner_cfg: dict[str, Any],
    out_dir_override: str | None = None,
) -> int:
    selected_paths, selected_list = select_partner_operations(idx, partner_cfg)
    if not selected_list:
        print(f"合作方 {partner_id} 没有匹配到可导出的外部对接接口", file=sys.stderr)
        return 1

    partner_defaults = pconf.get("partner_defaults") or {}
    display_name = str(pconf.get("display_name") or proj.name)
    partner_display = str(partner_cfg.get("display_name") or partner_id)
    base_ver = str(pconf.get("latest_version") or "1.0.0")
    staging_url = str(partner_cfg.get("staging_url") or partner_defaults.get("staging_url") or "TBD")
    prod_url = str(partner_cfg.get("prod_url") or partner_defaults.get("prod_url") or "TBD")
    auth_scheme = str(partner_cfg.get("auth_scheme") or partner_defaults.get("auth_scheme") or "TBD")
    headers = partner_cfg.get("headers") if partner_cfg.get("headers") is not None else partner_defaults.get("headers", [])
    envelope = str(
        partner_cfg.get("response_envelope")
        or partner_defaults.get("response_envelope")
        or "统一返回 HTTP 200 JSON：{code, trace_id, message, data}"
    )
    custom_desc = str(partner_cfg.get("description") or "").strip()
    info_desc = (
        custom_desc
        or (
            f"对外对接裁剪包（{partner_display}，基线 {base_ver}）。"
            f"测试环境：{staging_url}；鉴权方式：{auth_scheme}；完整接入协议见随包 INTEGRATION.md。"
        )
    )
    servers = partner_cfg.get("servers") if isinstance(partner_cfg.get("servers"), list) else []
    doc = build_openapi_wrapper(
        {},
        f"{display_name} - {partner_display}",
        info_desc,
        base_ver,
        selected_paths,
    )
    out_dir = (
        Path(out_dir_override).expanduser().resolve()
        if out_dir_override
        else proj / "exports" / "partners" / partner_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{partner_id}-api.openapi.json"

    md = [
        f"# {display_name} — {partner_display} 接口对接说明",
        "",
        f"- 合作方标识：`{partner_id}`",
        f"- 基线版本：`{base_ver}`",
        f"- 对接接口数：{len(selected_list)} 个",
        "",
        "## 一、公共环境与地址",
        f"- 测试环境 Base URL：`{staging_url}`",
        f"- 生产环境 Base URL：`{prod_url}`",
        "",
        "## 二、公共鉴权与请求头",
        f"- 鉴权方式：{auth_scheme}",
        f"- 公共请求头：`{', '.join(str(h) for h in headers) or '无'}`",
        "",
        "## 三、通用响应包装与错误码约定",
        f"- {envelope}",
        "",
        "## 四、本次授权对接接口清单",
    ] + [f"- `{m} {r}` — {s}" for m, r, s in selected_list]
    md_path = out_dir / "INTEGRATION.md"
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    rc = write_and_validate_export(
        json_path,
        doc,
        exceptions,
        f"Partner export ({partner_id})",
        len(selected_list),
        extra_note=f"Integration guide: {md_path}",
    )
    if rc == 0 and servers:
        doc["servers"] = servers
        json_path.write_text(dump_openapi_json(doc), encoding="utf-8")
    return rc


def cmd_export_partner(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir).resolve()
    ref = (args.ref or "WORKTREE").strip()
    docs, pconf, exceptions = load_modules_and_config_at_ref(proj, ref, args.repo_root)
    if not docs:
        print(f"在 {ref} 未找到任何模块契约文件", file=sys.stderr)
        return 1
    idx = index_project_operations(docs)

    if args.validate_only:
        issues = validate_partner_configs(proj, idx)
        if issues:
            for iss in issues:
                print(f"[ERROR] [{iss.code}] {iss.message}", file=sys.stderr)
            return 1
        configs, _ = load_partner_configs(proj)
        print(f"Partner whitelist validation PASSED ({len(configs)} partner config(s)).")
        return 0

    configs, cfg_issues = load_partner_configs(proj)
    if cfg_issues:
        for iss in cfg_issues:
            print(f"[ERROR] [{iss.code}] {iss.message}", file=sys.stderr)
        return 1

    if args.all:
        if not configs:
            print(f"未在 {proj / 'partners'} 下找到任何合作方配置文件", file=sys.stderr)
            return 1
        rc = 0
        for pid, cfg in configs.items():
            out_sub = str(Path(args.out_dir).expanduser().resolve() / pid) if args.out_dir else None
            rc |= _export_single_partner(proj, pconf, idx, exceptions, pid, cfg, out_dir_override=out_sub)
        return 1 if rc else 0

    if not args.partner_name:
        print("必须提供 --partner-name 或使用 --all", file=sys.stderr)
        return 2

    cfg: dict[str, Any] = {}
    if args.partner_config:
        cfg = load_json_file(Path(args.partner_config).expanduser().resolve())
    elif args.partner_name in configs:
        cfg = copy.deepcopy(configs[args.partner_name])
    else:
        cfg = {"partner_id": args.partner_name, "strip_version_tags": False, "strip_internal_notes": False}

    if args.prefix:
        cfg["allowed_prefixes"] = list(args.prefix)
    if args.tag:
        cfg["allowed_tags"] = list(args.tag)
    if args.paths_file:
        lines = Path(args.paths_file).read_text(encoding="utf-8").splitlines()
        ops_set = parse_operation_ref_list(lines)
        cfg["allowed_operations"] = sorted(f"{m} {r}" for m, r in ops_set)
    if args.include_deprecated:
        cfg["include_deprecated"] = True

    return _export_single_partner(proj, pconf, idx, exceptions, args.partner_name, cfg, out_dir_override=args.out_dir)


def cmd_export_docs(args: argparse.Namespace) -> int:
    ref = (args.ref or "WORKTREE").strip()
    doc: dict[str, Any] | None = None
    out_file: Path
    ref_label = ref
    if args.openapi_file:
        src = Path(args.openapi_file).expanduser().resolve()
        doc = load_json_file(src)
        out_file = Path(args.out).expanduser().resolve() if args.out else src.with_name("index.html")
    elif args.project_dir:
        proj = Path(args.project_dir).resolve()
        doc, _, _, meta = _build_full_openapi_doc(
            proj,
            ref=ref,
            repo_root_arg=args.repo_root,
            version_override=args.version,
            exclude_deprecated=bool(args.exclude_deprecated),
        )
        if doc is None:
            print(f"在 {ref} 未找到可用于生成静态文档的接口", file=sys.stderr)
            return 1
        out_file = (
            Path(args.out).expanduser().resolve()
            if args.out
            else proj / "exports" / "docs" / meta["version"] / "index.html"
        )
    else:
        print("必须至少提供 --project-dir 或 --openapi-file", file=sys.stderr)
        return 2

    inline_js: str | None = None
    if args.embed_js:
        inline_js = Path(args.embed_js).expanduser().resolve().read_text(encoding="utf-8")

    html_text = render_scalar_docs_html(
        doc,
        title=args.title,
        ref_label=args.ref_label or ref_label,
        scalar_url=args.scalar_url,
        inline_scalar_js=inline_js,
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(html_text, encoding="utf-8")
    op_cnt = sum(1 for _ in iter_operations(doc))
    byte_len = len(html_text.encode("utf-8"))
    print(f"Exported static API docs HTML: {out_file} ({byte_len:,} B / {byte_len / 1024 / 1024:.2f} MiB, {op_cnt} ops)")
    return 0


def cmd_export_docs_portal(args: argparse.Namespace) -> int:
    docs_root = Path(args.docs_root).expanduser().resolve()
    if not docs_root.exists():
        print(f"目录不存在: {docs_root}", file=sys.stderr)
        return 2

    entries: list[dict[str, Any]] = []
    for sub in sorted(p for p in docs_root.iterdir() if p.is_dir()):
        index_html = sub / "index.html"
        json_candidates = sorted(sub.glob("*-full.openapi.json")) or sorted(sub.glob("*.openapi.json"))
        diff_candidates = [sub / "frontend-sync" / "diff-vs-base.md", sub / "diff-vs-base.md"]
        if not index_html.exists() and not json_candidates:
            continue
        display_name = sub.name
        version = ""
        op_count = 0
        if json_candidates:
            doc = load_json_file(json_candidates[0])
            info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
            display_name = str(info.get("title") or sub.name)
            version = str(info.get("version") or "")
            op_count = sum(1 for _ in iter_operations(doc))
        diff_rel = ""
        for dc in diff_candidates:
            if dc.exists():
                diff_rel = dc.relative_to(docs_root).as_posix()
                break
        entries.append(
            {
                "project_id": sub.name,
                "display_name": display_name,
                "version": version,
                "ref": args.ref_label or "",
                "op_count": op_count,
                "docs_href": index_html.relative_to(docs_root).as_posix() if index_html.exists() else "",
                "json_href": json_candidates[0].relative_to(docs_root).as_posix() if json_candidates else "",
                "diff_href": diff_rel,
            }
        )

    out_file = Path(args.out).expanduser().resolve() if args.out else docs_root / "index.html"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(render_portal_html(entries, portal_title=args.title), encoding="utf-8")
    print(f"Exported docs portal: {out_file} ({len(entries)} project(s))")
    return 0


def cmd_sync_apifox(args: argparse.Namespace) -> int:
    proj = Path(args.project_dir).resolve() if args.project_dir else None
    pconf = load_project_config(proj) if proj else {}
    af_cfg = pconf.get("apifox") if isinstance(pconf.get("apifox"), dict) else {}

    branch_targets = af_cfg.get("branch_targets") if isinstance(af_cfg.get("branch_targets"), dict) else {}
    git_branch = (getattr(args, "git_branch", None) or "").strip()
    branch_override: dict[str, Any] = {}
    if git_branch and branch_targets:
        if isinstance(branch_targets.get(git_branch), dict):
            branch_override = branch_targets[git_branch]
        else:
            for pat, rule in branch_targets.items():
                if isinstance(rule, dict) and fnmatch.fnmatchcase(git_branch, str(pat)):
                    branch_override = rule
                    break

    if getattr(args, "require_branch_target", False) and not branch_override and args.branch_id is None and args.module_id is None:
        print(f"[SKIP] sync-apifox: 分支 {git_branch or '(unknown)'} 未在 project.json 的 apifox.branch_targets 中配置目标映射，跳过同步以保护主分支")
        return 0

    apifox_pid = str(
        args.apifox_project_id
        or os.environ.get("APIFOX_PROJECT_ID")
        or branch_override.get("project_id")
        or af_cfg.get("project_id")
        or ""
    ).strip()
    token = os.environ.get(args.token_env, "").strip()

    if not apifox_pid:
        msg = "未配置 Apifox project_id（可在 project.json 的 apifox.project_id 或环境变量 APIFOX_PROJECT_ID 中提供）"
        if args.skip_if_unconfigured:
            print(f"[SKIP] sync-apifox: {msg}")
            return 0
        print(msg, file=sys.stderr)
        return 2

    if not token and not args.dry_run:
        msg = f"未提供环境变量 {args.token_env}，无法调用 Apifox Open API"
        if args.skip_if_unconfigured:
            print(f"[SKIP] sync-apifox: {msg}")
            return 0
        print(msg, file=sys.stderr)
        return 2

    if args.openapi_file:
        openapi_text = Path(args.openapi_file).expanduser().resolve().read_text(encoding="utf-8")
    elif proj is not None:
        doc, _, _, meta = _build_full_openapi_doc(
            proj,
            ref=(args.ref or "WORKTREE").strip(),
            repo_root_arg=args.repo_root,
            version_override=args.version,
            exclude_deprecated=bool(args.exclude_deprecated),
        )
        if doc is None:
            print("没有可同步的 OpenAPI 接口文档", file=sys.stderr)
            return 1
        openapi_text = dump_openapi_json(doc)
    else:
        print("必须至少提供 --project-dir 或 --openapi-file", file=sys.stderr)
        return 2

    folder_id = args.folder_id if args.folder_id is not None else branch_override.get("target_endpoint_folder_id", af_cfg.get("target_endpoint_folder_id"))
    branch_id = args.branch_id if args.branch_id is not None else branch_override.get("target_branch_id", af_cfg.get("target_branch_id"))
    module_id = args.module_id if args.module_id is not None else branch_override.get("module_id", af_cfg.get("module_id"))
    delete_unmatched = (
        bool(args.delete_unmatched)
        if args.delete_unmatched is not None
        else bool(branch_override.get("delete_unmatched_resources", af_cfg.get("delete_unmatched_resources", False)))
    )
    overwrite = str(args.overwrite_behavior or branch_override.get("endpoint_overwrite_behavior") or af_cfg.get("endpoint_overwrite_behavior") or "OVERWRITE_EXISTING")
    schema_overwrite = str(branch_override.get("schema_overwrite_behavior") or af_cfg.get("schema_overwrite_behavior") or "OVERWRITE_EXISTING")
    api_base = args.api_base or str(branch_override.get("api_base") or af_cfg.get("api_base") or "https://api.apifox.com")
    api_version = str(af_cfg.get("api_version") or "2024-03-28")
    update_folder = bool(branch_override.get("update_folder_of_changed_endpoint", af_cfg.get("update_folder_of_changed_endpoint", True)))

    rc, result = sync_apifox_openapi(
        openapi_text=openapi_text,
        apifox_project_id=apifox_pid,
        token=token or "DRY_RUN",
        api_base=api_base,
        api_version=api_version,
        target_endpoint_folder_id=folder_id,
        target_branch_id=branch_id,
        module_id=module_id,
        endpoint_overwrite_behavior=overwrite,
        schema_overwrite_behavior=schema_overwrite,
        update_folder_of_changed_endpoint=update_folder,
        delete_unmatched_resources=delete_unmatched,
        dry_run=bool(args.dry_run),
    )
    print(dump_openapi_json(result), end="")
    return rc


def render_repo_readme(repo_root: Path) -> None:
    """扫描 projects/* 确定性刷新契约仓根目录 README.md 跨项目总索引。"""
    projects_dir = repo_root / "projects"
    rows: list[str] = []
    if projects_dir.exists():
        for pdir in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
            pconf = load_project_config(pdir)
            docs = load_modules_from_dir(pdir / "modules")
            op_cnt = sum(1 for doc in docs.values() for _ in iter_operations(doc))
            pid = str(pconf.get("project_id") or pdir.name)
            dname = str(pconf.get("display_name") or pid)
            stack = str(pconf.get("stack") or "php-hyperf")
            ver = str(pconf.get("latest_version") or "—")
            btag = str(pconf.get("base_tag") or "—")
            rows.append(
                f"| `{pid}` | [{dname}](projects/{pid}/README.md) | `{stack}` | `{ver}` | `{btag}` | {len(docs)} 份 / {op_cnt} 个 |"
            )

    lines = [
        "# API Contracts 多项目接口契约仓库",
        "",
        "> 本文件跨项目汇总表可由 `openapi_lifecycle.py gen-readme --repo-root .` 自动更新。",
        "",
        "## 项目列表",
        "",
        "| 项目 ID | 入口目录 | 技术栈 | 最新版本 | 基线 Git Tag | 规模 |",
        "|---|---|---|---|---|---|",
    ]
    lines.extend(rows or ["| — | 尚无项目 | — | — | — | — |"])
    lines.append("")
    out = repo_root / "README.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Generated repository root catalog README -> {out} ({len(rows)} project(s))")


def generate_single_project_readme(proj: Path) -> None:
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
    exceptions = load_validation_exceptions(project_dir=proj)
    lines = [
        f"# {pconf.get('display_name', proj.name)} 接口契约入口目录",
        "",
        "> 本文件由工具从 `modules/`、`project.json` 与 `batches/` 自动派生，**禁止手工修改**。",
        "",
        f"- 技术栈适配器：`{pconf.get('stack', 'php-hyperf')}`",
        f"- 当前最新大版本：`{pconf.get('latest_version', 'N/A')}`（上一版本基线：`{pconf.get('base_tag', 'N/A')}`）",
        f"- 维护文件数：{len(docs)} 份 · 活跃接口：{len(idx) - len(deprecated_items)} 个 · 待确认退场废弃接口：{len(deprecated_items)} 个 · 已登记校验例外：{len(exceptions)} 条",
        "",
        "## 各业务模块接口清单（按 Apifox 目录聚合）",
        "",
    ]
    for folder, items in sorted(by_folder.items()):
        lines.append(f"### {folder}（{len(items)}）")
        lines.append("")
        lines.append("| 方法 | 路径 | 接口名称 | 状态 | 责任人 | 版本标签 | 所属维护文件 |")
        lines.append("|---|---|---|---|---|---|---|")
        for method, route, op, rel in items:
            raw_st = op.get("x-apifox-status")
            st = format_apifox_status_label(raw_st) if raw_st else ("已废弃 (deprecated)" if op.get("deprecated") else "正常")
            maint = str(op.get("x-apifox-maintainer") or "").strip() or "—"
            vtags = ", ".join(t for t in (op.get("tags") or [])[1:]) or "—"
            lines.append(f"| `{method}` | `{route}` | {op.get('summary', '')} | {st} | {maint} | {vtags} | `{rel}` |")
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

    if exceptions:
        lines += ["## 已登记的合法校验例外", "", "| 方法 | 路径模式 | 例外规则码 | 原因说明 |", "|---|---|---|---|"]
        for ex in exceptions:
            lines.append(f"| `{ex['method']}` | `{ex['path']}` | {', '.join(sorted(ex['codes']))} | {ex['reason']} |")
        lines.append("")

    out = proj / "README.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Generated project catalog README -> {out} ({len(idx)} ops)")


def cmd_gen_readme(args: argparse.Namespace) -> int:
    proj_arg = getattr(args, "project_dir", None)
    repo_arg = getattr(args, "repo_root", None)
    if not proj_arg and not repo_arg:
        print("必须至少提供 --project-dir 或 --repo-root", file=sys.stderr)
        return 2
    if proj_arg:
        generate_single_project_readme(Path(proj_arg))
    if repo_arg:
        render_repo_readme(Path(repo_arg))
    return 0


def cmd_compare_issues(args: argparse.Namespace) -> int:
    """逐条比对前后两次 --json 校验输出，防止修复时旧报错与新报错数量相抵。"""
    before = load_json_file(Path(args.before))
    after = load_json_file(Path(args.after))

    def collect(payload: dict[str, Any]) -> set[tuple[str, str, str]]:
        sigs: set[tuple[str, str, str]] = set()
        for f in payload.get("files") or []:
            fname = Path(f.get("file", "")).name
            for issue in f.get("issues") or f.get("errors") or []:
                if issue.get("severity", "error") == "error":
                    sigs.add((fname, issue.get("code", ""), issue.get("message", "")))
        for issue in payload.get("project_issues") or []:
            if issue.get("severity", "error") == "error":
                sigs.add(("modules/", issue.get("code", ""), issue.get("message", "")))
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


def cmd_maintainer_profile(args: argparse.Namespace) -> int:
    """查看、设置或校验本机个人默认 x-apifox-maintainer 配置。"""
    profile_path = default_maintainer_profile_path()
    if getattr(args, "clear", False):
        data = load_maintainer_profile(profile_path)
        data.pop("x-apifox-maintainer", None)
        if data:
            profile_path.write_text(dump_openapi_json(data), encoding="utf-8")
        elif profile_path.exists():
            profile_path.unlink()
    elif getattr(args, "set", None):
        save_maintainer_profile(args.set, profile_path)

    current = get_default_maintainer(profile_path)
    payload = {
        "configured": bool(current),
        "x-apifox-maintainer": current,
        "profile_path": str(profile_path),
    }
    if getattr(args, "json", False):
        print(dump_openapi_json(payload), end="")
    elif current:
        print(f"本机默认责任人 x-apifox-maintainer = {current!r}（配置路径：{profile_path}）")
    else:
        print(
            f"未配置本机默认责任人 x-apifox-maintainer（配置路径：{profile_path}）。"
            '请先询问用户的 Apifox 成员昵称，再运行 maintainer-profile --set "<昵称>" 保存。'
        )
    if getattr(args, "require", False) and not current:
        return 1
    return 0


def _load_author_map_arg(pconf: dict[str, Any], author_map_arg: str | None) -> dict[str, str]:
    merged: dict[str, str] = {}
    if isinstance(pconf.get("author_map"), dict):
        merged.update({str(k): str(v) for k, v in pconf["author_map"].items()})
    if author_map_arg:
        cand = Path(author_map_arg).expanduser()
        raw = cand.read_text(encoding="utf-8") if cand.exists() and cand.is_file() else author_map_arg
        parsed = strict_json_loads(raw, "--author-map")
        if not isinstance(parsed, dict):
            raise ValueError("--author-map 必须是 JSON 对象")
        merged.update({str(k): str(v) for k, v in parsed.items()})
    return merged


def _op_without_collab_meta(op: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in op.items() if k not in {"x-apifox-status", "x-apifox-maintainer"}}


def cmd_backfill_meta(args: argparse.Namespace) -> int:
    """结合源码 git blame 多数行归属与生命周期规则，批量回填 x-apifox-status / x-apifox-maintainer。"""
    proj = Path(args.project_dir).resolve()
    pconf = load_project_config(proj)
    docs = load_modules_from_dir(proj / "modules")
    if not docs:
        print("未找到模块契约文件", file=sys.stderr)
        return 1

    target_ops: set[tuple[str, str]] | None = None
    if getattr(args, "only_changed_vs", None):
        repo_root = resolve_repo_root(proj, getattr(args, "repo_root", None))
        modules_rel = str((proj / "modules").resolve().relative_to(repo_root))
        base_docs = load_modules_from_git(repo_root, args.only_changed_vs, modules_rel)
        base_idx = index_project_operations(base_docs) if base_docs else {}
        cur_idx = index_project_operations(docs)
        target_ops = {
            k
            for k, entry in cur_idx.items()
            if k not in base_idx or _op_without_collab_meta(entry["operation"]) != _op_without_collab_meta(base_idx[k]["operation"])
        }

    ownership_idx: dict[tuple[str, str], dict[str, Any]] = {}
    if getattr(args, "source_repo", None):
        source_repo = Path(args.source_repo).expanduser().resolve()
        refs = [r.strip() for r in (args.source_refs or "HEAD").split(",") if r.strip()]
        author_map = _load_author_map_arg(pconf, getattr(args, "author_map", None))
        ownership_idx = build_source_route_ownership_index(source_repo, source_refs=refs, author_map=author_map)

    default_status = (getattr(args, "default_status", None) or "").strip()
    deprecated_status = (getattr(args, "deprecated_status", None) or "").strip()
    fallback_maint = (getattr(args, "fallback_maintainer", None) or "").strip()
    overwrite_status = bool(getattr(args, "overwrite_status", False))
    overwrite_maint = bool(getattr(args, "overwrite_maintainer", False))

    if default_status and default_status not in ALLOWED_APIFOX_STATUSES:
        print(f"--default-status {default_status!r} 非法，允许值：{', '.join(ALLOWED_APIFOX_STATUSES)}", file=sys.stderr)
        return 2
    if deprecated_status and deprecated_status not in DEPRECATED_COMPATIBLE_STATUSES:
        print(f"--deprecated-status {deprecated_status!r} 非法，仅允许 deprecated 或 obsolete", file=sys.stderr)
        return 2

    status_counts: dict[str, int] = {}
    maint_counts: dict[str, int] = {}
    updated_files = 0
    updated_status_ops = 0
    updated_maint_ops = 0
    matched_source_ops = 0
    unmatched_routes: list[dict[str, Any]] = []
    other_author_routes: list[dict[str, Any]] = []
    scanned_ops = 0

    for doc_path, doc in sorted(docs.items()):
        file_dirty = False
        for route, method, op, _ in iter_operations(doc):
            key = (method.upper(), route)
            if target_ops is not None and key not in target_ops:
                continue
            scanned_ops += 1

            is_dep = bool(op.get("deprecated", False))
            desired_st = (deprecated_status or "deprecated") if is_dep else default_status
            if desired_st and (overwrite_status or not str(op.get("x-apifox-status") or "").strip()):
                if op.get("x-apifox-status") != desired_st:
                    op["x-apifox-status"] = desired_st
                    file_dirty = True
                    updated_status_ops += 1

            if ownership_idx or fallback_maint:
                src_info = ownership_idx.get(key)
                resolved_maint = src_info["maintainer"] if src_info else None
                if src_info is not None:
                    matched_source_ops += 1
                    winner = str(src_info.get("winner_raw_or_mapped") or "")
                    if not resolved_maint and winner.startswith("UNMAPPED:"):
                        other_author_routes.append(
                            {"method": key[0], "path": route, "module": str(doc_path.relative_to(proj)), "winner": winner[9:], "votes": src_info["raw_votes"]}
                        )
                else:
                    unmatched_routes.append(
                        {"method": key[0], "path": route, "deprecated": is_dep, "module": str(doc_path.relative_to(proj))}
                    )

                final_maint = resolved_maint or fallback_maint
                if final_maint and (overwrite_maint or not str(op.get("x-apifox-maintainer") or "").strip()):
                    if op.get("x-apifox-maintainer") != final_maint:
                        op["x-apifox-maintainer"] = final_maint
                        file_dirty = True
                        updated_maint_ops += 1

            cur_st = str(op.get("x-apifox-status") or "<unset>")
            cur_maint = str(op.get("x-apifox-maintainer") or "<unset>")
            status_counts[cur_st] = status_counts.get(cur_st, 0) + 1
            maint_counts[cur_maint] = maint_counts.get(cur_maint, 0) + 1

        if file_dirty:
            updated_files += 1
            if not args.dry_run:
                doc_path.write_text(dump_openapi_json(doc), encoding="utf-8")

    summary = {
        "dry_run": bool(args.dry_run),
        "scanned_ops": scanned_ops,
        "updated_files": updated_files,
        "updated_status_ops": updated_status_ops,
        "updated_maintainer_ops": updated_maint_ops,
        "matched_source_ops": matched_source_ops,
        "status_breakdown": dict(sorted(status_counts.items())),
        "maintainer_breakdown": dict(sorted(maint_counts.items())),
        "other_author_routes": other_author_routes,
        "unmatched_routes": unmatched_routes,
    }
    if getattr(args, "report_out", None):
        rpt = Path(args.report_out).expanduser().resolve()
        rpt.parent.mkdir(parents=True, exist_ok=True)
        rpt.write_text(dump_openapi_json(summary), encoding="utf-8")

    if getattr(args, "json", False):
        print(dump_openapi_json(summary), end="")
    else:
        mode = "[DRY-RUN] " if args.dry_run else ""
        print(
            f"{mode}backfill-meta scanned={scanned_ops}, updated_files={updated_files}, "
            f"status_updated={updated_status_ops}, maintainer_updated={updated_maint_ops}, "
            f"source_matched={matched_source_ops}, unmatched={len(unmatched_routes)}, unmapped_other={len(other_author_routes)}"
        )
        print(f"  status_breakdown={summary['status_breakdown']}")
        print(f"  maintainer_breakdown={summary['maintainer_breakdown']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="write-openapi-json 契约生命周期工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init-project")
    p_init.add_argument("--repo-root")
    p_init.add_argument("--project-id", required=True)
    p_init.add_argument("--display-name", required=True)
    p_init.add_argument("--stack", default="php-hyperf")
    p_init.add_argument("--source-repo")
    p_init.add_argument("--latest-version")

    p_ing = sub.add_parser("ingest-check")
    p_ing.add_argument("--inputs", nargs="+")
    p_ing.add_argument("--input-dir")
    p_ing.add_argument("--project-dir")
    p_ing.add_argument("--json", action="store_true")
    p_ing.add_argument("--out")

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("--project-dir", required=True)
    p_audit.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)

    p_vp = sub.add_parser("validate-project")
    p_vp.add_argument("--project-dir", required=True)
    p_vp.add_argument("--json", action="store_true")
    p_vp.add_argument("--strict-exceptions", action="store_true")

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
    p_ups.add_argument("--maintainer")
    p_ups.add_argument("--status", choices=ALLOWED_APIFOX_STATUSES)
    p_ups.add_argument("--max-bytes", type=int, default=0)
    p_ups.add_argument("--skip-validate", action="store_true")
    p_ups.add_argument("--retag-primary", action="store_true")
    p_ups.add_argument("--allow-split-controller", action="store_true")

    p_dep = sub.add_parser("deprecate-op")
    p_dep.add_argument("--project-dir", required=True)
    p_dep.add_argument("--method", required=True)
    p_dep.add_argument("--path", required=True)
    p_dep.add_argument("--batch")
    p_dep.add_argument("--base-tag")
    p_dep.add_argument("--reason", required=True)
    p_dep.add_argument("--status", choices=sorted(DEPRECATED_COMPATIBLE_STATUSES))

    p_rem = sub.add_parser("remove-op")
    p_rem.add_argument("--project-dir", required=True)
    p_rem.add_argument("--method", required=True)
    p_rem.add_argument("--path", required=True)
    p_rem.add_argument("--batch")
    p_rem.add_argument("--base-tag")
    p_rem.add_argument("--reason", required=True)
    p_rem.add_argument("--force", action="store_true")

    p_ret = sub.add_parser("retag-batch")
    p_ret.add_argument("--project-dir", required=True)
    p_ret.add_argument("--from", dest="from_tag", required=True)
    p_ret.add_argument("--to", dest="to_tag")
    p_ret.add_argument("--remove", action="store_true")
    p_ret.add_argument("--no-info-version", action="store_true")
    p_ret.add_argument("--migrate-manifest", action="store_true")
    p_ret.add_argument("--dry-run", action="store_true")

    p_rel = sub.add_parser("release-batch")
    p_rel.add_argument("--project-dir", required=True)
    p_rel.add_argument("--batch", required=True)
    p_rel.add_argument("--git-tag")
    p_rel.add_argument("--keep-status", action="store_true")
    p_rel.add_argument("--dry-run", action="store_true")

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

    p_ef = sub.add_parser("export-full")
    p_ef.add_argument("--project-dir", required=True)
    p_ef.add_argument("--ref", default="WORKTREE")
    p_ef.add_argument("--repo-root")
    p_ef.add_argument("--version")
    p_ef.add_argument("--exclude-deprecated", action="store_true")
    p_ef.add_argument("--out")

    p_as = sub.add_parser("export-agent-sync")
    p_as.add_argument("--project-dir", required=True)
    p_as.add_argument("--repo-root")
    p_as.add_argument("--base")
    p_as.add_argument("--since")
    p_as.add_argument("--target", default="WORKTREE")
    p_as.add_argument("--out-dir")

    p_ep = sub.add_parser("export-partner")
    p_ep.add_argument("--project-dir", required=True)
    p_ep.add_argument("--partner-name")
    p_ep.add_argument("--partner-config")
    p_ep.add_argument("--all", action="store_true")
    p_ep.add_argument("--validate-only", action="store_true")
    p_ep.add_argument("--ref", default="WORKTREE")
    p_ep.add_argument("--repo-root")
    p_ep.add_argument("--out-dir")
    p_ep.add_argument("--prefix", action="append", default=[])
    p_ep.add_argument("--tag", action="append", default=[])
    p_ep.add_argument("--paths-file")
    p_ep.add_argument("--include-deprecated", action="store_true")

    p_ed = sub.add_parser("export-docs")
    p_ed.add_argument("--project-dir")
    p_ed.add_argument("--openapi-file")
    p_ed.add_argument("--ref", default="WORKTREE")
    p_ed.add_argument("--repo-root")
    p_ed.add_argument("--version")
    p_ed.add_argument("--exclude-deprecated", action="store_true")
    p_ed.add_argument("--title")
    p_ed.add_argument("--ref-label")
    p_ed.add_argument("--scalar-url", default="https://cdn.jsdelivr.net/npm/@scalar/api-reference")
    p_ed.add_argument("--embed-js")
    p_ed.add_argument("--out")

    p_edp = sub.add_parser("export-docs-portal")
    p_edp.add_argument("--docs-root", required=True)
    p_edp.add_argument("--title", default="API Contracts 接口文档导航中心")
    p_edp.add_argument("--ref-label")
    p_edp.add_argument("--out")

    p_apx = sub.add_parser("sync-apifox")
    p_apx.add_argument("--project-dir")
    p_apx.add_argument("--openapi-file")
    p_apx.add_argument("--ref", default="WORKTREE")
    p_apx.add_argument("--repo-root")
    p_apx.add_argument("--version")
    p_apx.add_argument("--exclude-deprecated", action="store_true")
    p_apx.add_argument("--apifox-project-id")
    p_apx.add_argument("--token-env", default="APIFOX_ACCESS_TOKEN")
    p_apx.add_argument("--api-base")
    p_apx.add_argument("--folder-id", type=int)
    p_apx.add_argument("--branch-id", type=int)
    p_apx.add_argument("--module-id", type=int)
    p_apx.add_argument("--git-branch")
    p_apx.add_argument("--require-branch-target", action="store_true")
    p_apx.add_argument("--overwrite-behavior")
    p_apx.add_argument("--delete-unmatched", dest="delete_unmatched", action="store_true", default=None)
    p_apx.add_argument("--no-delete-unmatched", dest="delete_unmatched", action="store_false")
    p_apx.add_argument("--dry-run", action="store_true")
    p_apx.add_argument("--skip-if-unconfigured", action="store_true")

    p_rm = sub.add_parser("gen-readme")
    p_rm.add_argument("--project-dir")
    p_rm.add_argument("--repo-root")

    p_cmp = sub.add_parser("compare-issues")
    p_cmp.add_argument("--before", required=True)
    p_cmp.add_argument("--after", required=True)

    p_mp = sub.add_parser("maintainer-profile")
    p_mp.add_argument("--set")
    p_mp.add_argument("--clear", action="store_true")
    p_mp.add_argument("--require", action="store_true")
    p_mp.add_argument("--json", action="store_true")

    p_bf = sub.add_parser("backfill-meta")
    p_bf.add_argument("--project-dir", required=True)
    p_bf.add_argument("--source-repo")
    p_bf.add_argument("--source-refs", default="HEAD")
    p_bf.add_argument("--author-map")
    p_bf.add_argument("--default-status")
    p_bf.add_argument("--deprecated-status")
    p_bf.add_argument("--fallback-maintainer")
    p_bf.add_argument("--only-changed-vs")
    p_bf.add_argument("--repo-root")
    p_bf.add_argument("--overwrite-status", action="store_true")
    p_bf.add_argument("--overwrite-maintainer", action="store_true")
    p_bf.add_argument("--dry-run", action="store_true")
    p_bf.add_argument("--report-out")
    p_bf.add_argument("--json", action="store_true")

    args = parser.parse_args()
    handlers = {
        "init-project": cmd_init_project,
        "ingest-check": cmd_ingest_check,
        "audit": cmd_audit,
        "validate-project": cmd_validate_project,
        "index": cmd_index,
        "extract-op": cmd_extract_op,
        "split": cmd_split,
        "upsert-op": cmd_upsert_op,
        "deprecate-op": cmd_deprecate_op,
        "remove-op": cmd_remove_op,
        "retag-batch": cmd_retag_batch,
        "release-batch": cmd_release_batch,
        "semantic-diff": cmd_semantic_diff,
        "export-batch": cmd_export_batch,
        "export-full": cmd_export_full,
        "export-agent-sync": cmd_export_agent_sync,
        "export-partner": cmd_export_partner,
        "export-docs": cmd_export_docs,
        "export-docs-portal": cmd_export_docs_portal,
        "sync-apifox": cmd_sync_apifox,
        "gen-readme": cmd_gen_readme,
        "compare-issues": cmd_compare_issues,
        "maintainer-profile": cmd_maintainer_profile,
        "backfill-meta": cmd_backfill_meta,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())

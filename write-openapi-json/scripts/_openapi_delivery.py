#!/usr/bin/env python3
"""面向三类外部/可视化消费方的导出与交付模块（仅 Python 标准库）：

1. 声明式第三方合作方配置校验与脱敏导出（partners/<partner_id>.json）
2. 自包含单页静态 HTML 文档与跨项目索引页（Scalar + 全内网零依赖原生 DOM 回退视图）
3. Apifox Open API 自动化同步客户端（纯 urllib.request，支持 --dry-run）
"""

from __future__ import annotations

import copy
import html
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from _openapi_common import (
    HTTP_METHODS,
    Issue,
    build_openapi_wrapper,
    dump_openapi_json,
    index_project_operations,
    is_version_tag,
    strict_json_loads,
)

INTERNAL_COMMENT_RE = re.compile(
    r"<!--\s*internal:start\s*-->.*?<!--\s*internal:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
INTERNAL_SECTION_HEADING_RE = re.compile(
    r"^(#{2,6})\s*(?:内部说明|内部备注|内部排查|Internal\s*Notes?|Internal\s*Only)\b",
    re.IGNORECASE,
)
ANY_HEADING_RE = re.compile(r"^(#{1,6})\s+")
VALID_METHOD_SET = {m.upper() for m in HTTP_METHODS}


def sanitize_partner_text(text: str, fallback: str = "") -> str:
    """移除 <!-- internal:start/end --> 与 ## 内部说明 / 内部备注 小节。"""
    cleaned = INTERNAL_COMMENT_RE.sub("", text)
    out_lines: list[str] = []
    skip_level: int | None = None
    for line in cleaned.splitlines():
        hdr = INTERNAL_SECTION_HEADING_RE.match(line.strip())
        if hdr:
            skip_level = len(hdr.group(1))
            continue
        if skip_level is not None:
            any_hdr = ANY_HEADING_RE.match(line.strip())
            if any_hdr and len(any_hdr.group(1)) <= skip_level:
                skip_level = None
            else:
                continue
        out_lines.append(line)
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    return result or fallback


def _sanitize_schema_descriptions(node: Any) -> Any:
    if isinstance(node, dict):
        if isinstance(node.get("description"), str):
            sanitized = sanitize_partner_text(node["description"], fallback="字段说明")
            node["description"] = sanitized
        for child in node.values():
            _sanitize_schema_descriptions(child)
    elif isinstance(node, list):
        for item in node:
            _sanitize_schema_descriptions(item)
    return node


def _strip_apifox_extensions(node: Any) -> Any:
    """递归移除所有 x-apifox-* 与 x-run-in-apifox 内部管理字段，避免对外脱敏包泄露。"""
    if isinstance(node, dict):
        for k in [key for key in node if isinstance(key, str) and (key.startswith("x-apifox-") or key == "x-run-in-apifox")]:
            del node[k]
        for val in node.values():
            _strip_apifox_extensions(val)
    elif isinstance(node, list):
        for item in node:
            _strip_apifox_extensions(item)
    return node


def sanitize_partner_operation(op: dict[str, Any], partner_cfg: dict[str, Any]) -> dict[str, Any]:
    """按合作方策略深拷贝并清洗单接口：剥离内部扩展、版本 tag、重映射分类、去除内部备注。"""
    cloned = _strip_apifox_extensions(copy.deepcopy(op))
    strip_ver = partner_cfg.get("strip_version_tags", True)
    tag_map = partner_cfg.get("tag_mapping") or {}
    default_tag = str(partner_cfg.get("default_tag") or "开放接口")

    raw_tags = [t for t in (cloned.get("tags") or []) if isinstance(t, str) and t.strip()]
    new_tags: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        if strip_ver and is_version_tag(tag):
            continue
        mapped = str(tag_map.get(tag, tag)).strip()
        if mapped and mapped not in seen:
            seen.add(mapped)
            new_tags.append(mapped)
    cloned["tags"] = new_tags or [default_tag]

    if partner_cfg.get("strip_internal_notes", True):
        summary_fb = str(cloned.get("summary") or "对外开放接口")
        if isinstance(cloned.get("description"), str):
            cloned["description"] = sanitize_partner_text(cloned["description"], fallback=summary_fb)
        for param in cloned.get("parameters") or []:
            if isinstance(param, dict):
                if isinstance(param.get("description"), str):
                    param["description"] = sanitize_partner_text(param["description"], fallback="参数说明")
                if isinstance(param.get("schema"), dict):
                    _sanitize_schema_descriptions(param["schema"])
        if isinstance(cloned.get("requestBody"), dict):
            _sanitize_schema_descriptions(cloned["requestBody"])
        if isinstance(cloned.get("responses"), dict):
            _sanitize_schema_descriptions(cloned["responses"])
    return cloned


def load_partner_configs(project_dir: Path) -> tuple[dict[str, dict[str, Any]], list[Issue]]:
    """读取 projects/<pid>/partners/*.json，返回 (配置映射, 解析错误)。"""
    pdir = project_dir / "partners"
    configs: dict[str, dict[str, Any]] = {}
    issues: list[Issue] = []
    if not pdir.exists():
        return configs, issues

    for path in sorted(pdir.glob("*.json")):
        try:
            data = strict_json_loads(path.read_text(encoding="utf-8"), str(path))
        except Exception as exc:
            issues.append(Issue("PARTNER-001", f"合作方配置 {path.name} 解析失败: {exc}"))
            continue
        if not isinstance(data, dict):
            issues.append(Issue("PARTNER-001", f"合作方配置 {path.name} 根节点必须是 JSON 对象"))
            continue
        pid = str(data.get("partner_id") or path.stem).strip()
        data["_config_path"] = str(path)
        data["partner_id"] = pid
        configs[pid] = data
    return configs, issues


def validate_partner_configs(
    project_dir: Path,
    op_index: dict[tuple[str, str], dict[str, Any]],
) -> list[Issue]:
    """核验 partners/*.json 白名单格式与引用接口是否存在于当前 modules/。"""
    configs, issues = load_partner_configs(project_dir)
    for pid, cfg in configs.items():
        fname = Path(str(cfg.get("_config_path") or f"{pid}.json")).name
        allowed_ops = cfg.get("allowed_operations") or []
        allowed_prefixes = cfg.get("allowed_prefixes") or []
        allowed_tags = cfg.get("allowed_tags") or []

        if not isinstance(allowed_ops, list) or not isinstance(allowed_prefixes, list) or not isinstance(allowed_tags, list):
            issues.append(Issue("PARTNER-001", f"partners/{fname} 的 allowed_operations/allowed_prefixes/allowed_tags 必须是数组"))
            continue
        if not (allowed_ops or allowed_prefixes or allowed_tags):
            issues.append(Issue("PARTNER-001", f"partners/{fname} 未配置任何开放规则，默认拒绝全空清单"))
            continue

        for item in allowed_ops:
            if not isinstance(item, str) or len(item.strip().split(maxsplit=1)) != 2:
                issues.append(Issue("PARTNER-001", f"partners/{fname} 的 allowed_operations 条目格式无效（应为 'METHOD /path'）: {item!r}"))
                continue
            m, r = item.strip().split(maxsplit=1)
            m_up, r_clean = m.upper(), r.strip()
            if m_up not in VALID_METHOD_SET or not r_clean.startswith("/"):
                issues.append(Issue("PARTNER-001", f"partners/{fname} 存在非法方法或路径: {item!r}"))
                continue
            if (m_up, r_clean) not in op_index:
                issues.append(
                    Issue(
                        "PARTNER-001",
                        f"partners/{fname} 白名单引用的接口 {m_up} {r_clean} 在当前 modules/ 中不存在（若已下线或改路径请同步更新）",
                    )
                )

        servers = cfg.get("servers")
        if servers is not None:
            if not isinstance(servers, list) or any(
                not isinstance(s, dict) or not isinstance(s.get("url"), str) or not s["url"].strip()
                for s in servers
            ):
                issues.append(
                    Issue("PARTNER-001", f"partners/{fname} 的 servers 必须是由包含非空 url 的对象组成的数组")
                )
    return issues


def parse_operation_ref_list(raw_items: list[str]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for line in raw_items:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(maxsplit=1)
        if len(parts) == 2:
            out.add((parts[0].upper(), parts[1].strip()))
    return out


def select_partner_operations(
    op_index: dict[tuple[str, str], dict[str, Any]],
    partner_cfg: dict[str, Any],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    """严格按白名单策略筛选并脱敏清洗合作方开放接口。"""
    prefixes = [str(p) for p in (partner_cfg.get("allowed_prefixes") or []) if str(p).strip()]
    wanted_tags = {str(t) for t in (partner_cfg.get("allowed_tags") or []) if str(t).strip()}
    wanted_ops = parse_operation_ref_list([str(x) for x in (partner_cfg.get("allowed_operations") or [])])
    include_deprecated = bool(partner_cfg.get("include_deprecated", False))

    selected_paths: dict[str, Any] = {}
    selected_list: list[tuple[str, str, str]] = []
    for (method, route), entry in sorted(op_index.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        op = entry["operation"]
        if not include_deprecated and op.get("deprecated", False):
            continue
        match_prefix = any(route.startswith(p) for p in prefixes)
        match_tag = bool(wanted_tags & set(op.get("tags") or []))
        match_explicit = (method, route) in wanted_ops
        if match_prefix or match_tag or match_explicit:
            cleaned = sanitize_partner_operation(op, partner_cfg)
            selected_paths.setdefault(route, {})[method.lower()] = cleaned
            selected_list.append((method, route, str(cleaned.get("summary") or "")))
    return selected_paths, selected_list


def render_scalar_docs_html(
    spec_doc: dict[str, Any],
    *,
    title: str | None = None,
    ref_label: str = "",
    scalar_url: str = "https://cdn.jsdelivr.net/npm/@scalar/api-reference",
    inline_scalar_js: str | None = None,
) -> str:
    """生成自包含单页 HTML 文档：内嵌 OpenAPI JSON，优先加载 Scalar，离线/无外网时自动退回原生交互查看器。"""
    info = spec_doc.get("info") if isinstance(spec_doc.get("info"), dict) else {}
    doc_title = title or str(info.get("title") or "API 接口文档")
    doc_ver = str(info.get("version") or "1.0.0")
    # 防止 JSON 字符串内部出现 "</script>" 或 Unicode 行分隔符破坏 HTML script 块
    safe_spec_json = (
        json.dumps(spec_doc, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    esc_title = html.escape(doc_title)
    esc_ver = html.escape(doc_ver)
    esc_ref = html.escape(ref_label)

    if inline_scalar_js is not None:
        safe_js = inline_scalar_js.replace("</script>", "<\\/script>")
        scalar_loader = f"<script>\n{safe_js}\n</script>"
    else:
        esc_url = html.escape(scalar_url, quote=True)
        scalar_loader = (
            f'<script id="scalar-loader" src="{esc_url}" '
            'onload="window.__bootDocs && window.__bootDocs()" '
            'onerror="window.__bootFallback && window.__bootFallback()"></script>'
        )

    ref_badge = f'<span class="badge badge-ref">{esc_ref}</span>' if esc_ref else ""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{esc_title} ({esc_ver})</title>
  <style>
    :root {{ --bg:#f8fafc; --card:#ffffff; --line:#e2e8f0; --text:#0f172a; --muted:#64748b; --accent:#2563eb; }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif; color:var(--text); background:var(--bg); }}
    .topbar {{ position:sticky; top:0; z-index:40; display:flex; align-items:center; justify-content:space-between; gap:12px; padding:10px 16px; background:#0f172a; color:#f8fafc; border-bottom:1px solid #1e293b; font-size:13px; }}
    .topbar-left {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
    .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; background:#1e293b; color:#cbd5e1; }}
    .badge-ver {{ background:#1d4ed8; color:#fff; }}
    .btn {{ cursor:pointer; border:1px solid #475569; background:#1e293b; color:#f8fafc; padding:4px 10px; border-radius:6px; font-size:12px; text-decoration:none; }}
    .btn:hover {{ background:#334155; }}
    #offline-reader {{ display:none; height:calc(100vh - 45px); overflow:hidden; }}
    .layout {{ display:flex; height:100%; }}
    .sidebar {{ width:320px; min-width:260px; background:var(--card); border-right:1px solid var(--line); display:flex; flex-direction:column; }}
    .search-box {{ padding:10px; border-bottom:1px solid var(--line); }}
    .search-box input {{ width:100%; padding:7px 10px; border:1px solid var(--line); border-radius:6px; font-size:13px; }}
    .nav-list {{ overflow-y:auto; padding:8px; flex:1; }}
    .grp-title {{ font-size:12px; font-weight:700; color:var(--muted); margin:10px 6px 4px; }}
    .nav-item {{ display:flex; align-items:center; gap:6px; width:100%; text-align:left; border:none; background:transparent; padding:6px 8px; border-radius:6px; cursor:pointer; font-size:13px; color:var(--text); }}
    .nav-item:hover, .nav-item.active {{ background:#eff6ff; color:var(--accent); }}
    .nav-item.dep {{ opacity:0.65; text-decoration:line-through; }}
    .m-tag {{ font-size:10px; font-weight:700; padding:1px 5px; border-radius:4px; min-width:44px; text-align:center; color:#fff; }}
    .m-get {{ background:#16a34a; }} .m-post {{ background:#2563eb; }} .m-put {{ background:#d97706; }} .m-delete {{ background:#dc2626; }} .m-patch {{ background:#7c3aed; }}
    .detail {{ flex:1; overflow-y:auto; padding:24px; }}
    .panel {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px; max-width:980px; margin:0 auto 16px; }}
    .op-path {{ font-family:ui-monospace, SFMono-Regular, Menlo, monospace; background:#f1f5f9; padding:6px 10px; border-radius:6px; font-size:13px; display:inline-block; }}
    .tag-chip {{ display:inline-block; margin-right:6px; padding:2px 8px; border-radius:999px; background:#e2e8f0; font-size:12px; }}
    .meta-badge {{ display:inline-block; margin-right:6px; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
    .st-developing {{ background:#dbeafe; color:#1d4ed8; }}
    .st-integrating {{ background:#ede9fe; color:#6d28d9; }}
    .st-testing {{ background:#ffedd5; color:#c2410c; }}
    .st-released {{ background:#dcfce7; color:#15803d; }}
    .st-deprecated {{ background:#fef3c7; color:#b45309; }}
    .st-exception {{ background:#fee2e2; color:#b91c1c; }}
    .st-obsolete {{ background:#e2e8f0; color:#475569; }}
    .desc-pre {{ white-space:pre-wrap; background:#f8fafc; border:1px solid var(--line); border-radius:8px; padding:12px; font-size:13px; line-height:1.55; }}
    table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:13px; }}
    th, td {{ border:1px solid var(--line); padding:6px 8px; text-align:left; vertical-align:top; }}
    th {{ background:#f1f5f9; }}
    pre.json-box {{ background:#0f172a; color:#e2e8f0; padding:12px; border-radius:8px; overflow-x:auto; font-size:12px; line-height:1.45; }}
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-left">
      <strong>{esc_title}</strong>
      <span class="badge badge-ver">{esc_ver}</span>
      {ref_badge}
      <span id="op-counter" class="badge"></span>
    </div>
    <div style="display:flex; gap:8px;">
      <button class="btn" id="toggle-mode-btn" type="button" onclick="window.__toggleViewMode()">切换离线/精简视图</button>
      <button class="btn" type="button" onclick="window.__downloadJson()">下载 OpenAPI JSON</button>
    </div>
  </div>
  <div id="scalar-mount"></div>
  <div id="offline-reader">
    <div class="layout">
      <aside class="sidebar">
        <div class="search-box"><input id="search-input" type="search" placeholder="搜索路径、名称或 tag…" /></div>
        <div id="nav-list" class="nav-list"></div>
      </aside>
      <main id="detail-pane" class="detail"><div class="panel">加载接口列表中…</div></main>
    </div>
  </div>
  <script id="openapi-spec" type="application/json">{safe_spec_json}</script>
  {scalar_loader}
  <script>
    (function () {{
      var specText = document.getElementById("openapi-spec").textContent;
      var spec = JSON.parse(specText);
      var allOps = [];
      var paths = spec.paths || {{}};
      Object.keys(paths).sort().forEach(function (route) {{
        var pitem = paths[route] || {{}};
        Object.keys(pitem).forEach(function (m) {{
          var op = pitem[m];
          if (op && typeof op === "object") {{
            var tags = Array.isArray(op.tags) && op.tags.length ? op.tags : ["default"];
            allOps.push({{ route: route, method: m.toUpperCase(), op: op, folder: tags[0], tags: tags }});
          }}
        }});
      }});
      document.getElementById("op-counter").textContent = allOps.length + " 个接口";
      var scalarInitialized = false;
      var usingFallback = false;

      function esc(v) {{
        return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }}

      function flattenProps(schema, prefix, reqList) {{
        var rows = [];
        if (!schema || typeof schema !== "object") return rows;
        var props = schema.properties;
        var req = new Set(Array.isArray(schema.required) ? schema.required : (reqList || []));
        if (props && typeof props === "object") {{
          Object.keys(props).forEach(function (k) {{
            var ch = props[k] || {{}};
            var p = prefix ? prefix + "." + k : k;
            var tp = Array.isArray(ch.type) ? ch.type.join("|") : (ch.type || "");
            rows.push({{ name: p, type: tp, required: req.has(k), desc: ch.description || "", enumVal: ch.enum }});
            rows = rows.concat(flattenProps(ch, p, ch.required));
          }});
        }}
            if (schema.additionalProperties && typeof schema.additionalProperties === "object") {{
              var ap = schema.additionalProperties;
              var apKey = (prefix || "") + "{{*}}";
              var aptp = Array.isArray(ap.type) ? ap.type.join("|") : (ap.type || "");
              rows.push({{ name: apKey, type: aptp, required: false, desc: ap.description || "", enumVal: ap.enum }});
              rows = rows.concat(flattenProps(ap, apKey, ap.required));
            }}
            if (schema.items && typeof schema.items === "object") {{
              rows = rows.concat(flattenProps(schema.items, (prefix || "") + "[]", schema.items.required));
            }}
            ["allOf", "anyOf", "oneOf"].forEach(function (comb) {{
              if (Array.isArray(schema[comb])) {{
                schema[comb].forEach(function (v, i) {{
                  rows = rows.concat(flattenProps(v, (prefix ? prefix + "." : "") + comb + "[" + i + "]", v && v.required));
                }});
              }}
            }});
            return rows;
      }}

      function renderTable(title, rows) {{
        if (!rows.length) return "";
        var trs = rows.map(function (r) {{
          var ex = r.enumVal ? "<br><small>枚举: " + esc(JSON.stringify(r.enumVal)) + "</small>" : "";
          return "<tr><td><code>" + esc(r.name) + "</code></td><td>" + esc(r.type) + "</td><td>" + (r.required ? "是" : "否") + "</td><td>" + esc(r.desc) + ex + "</td></tr>";
        }}).join("");
        return "<h4>" + esc(title) + "</h4><table><thead><tr><th>字段</th><th>类型</th><th>必填</th><th>说明</th></tr></thead><tbody>" + trs + "</tbody></table>";
      }}

      function statusLabel(code) {{
        var map = {{
          developing: "开发中",
          integrating: "联调中",
          testing: "测试中",
          released: "已发布",
          deprecated: "将废弃",
          exception: "有异常",
          obsolete: "已废弃"
        }};
        return map[code] || code || "";
      }}

      function selectOp(idx) {{
        var item = allOps[idx];
        if (!item) return;
        document.querySelectorAll(".nav-item").forEach(function (el) {{ el.classList.remove("active"); }});
        var activeBtn = document.querySelector('.nav-item[data-idx="' + idx + '"]');
        if (activeBtn) activeBtn.classList.add("active");
        var op = item.op;
        var st = op["x-apifox-status"] || "";
        var maint = op["x-apifox-maintainer"] || "";
        var htmlParts = ['<div class="panel">'];
        htmlParts.push("<h2>" + esc(op.summary || item.route) + (op.deprecated ? ' <span class="badge" style="background:#dc2626;color:#fff;">已废弃</span>' : "") + "</h2>");
        htmlParts.push('<p><span class="m-tag m-' + esc(item.method.toLowerCase()) + '">' + esc(item.method) + '</span> <span class="op-path">' + esc(item.route) + "</span></p>");
        var metaChips = [];
        if (st) metaChips.push('<span class="meta-badge st-' + esc(st) + '">状态：' + esc(statusLabel(st)) + "</span>");
        if (maint) metaChips.push('<span class="meta-badge" style="background:#f1f5f9;color:#334155;">责任人：' + esc(maint) + "</span>");
        if (metaChips.length) htmlParts.push("<p>" + metaChips.join("") + "</p>");
        htmlParts.push("<p>" + item.tags.map(function (t) {{ return '<span class="tag-chip">' + esc(t) + "</span>"; }}).join("") + "</p>");
        if (op.description) htmlParts.push('<h4>接口说明</h4><div class="desc-pre">' + esc(op.description) + "</div>");
        var paramRows = (op.parameters || []).map(function (p) {{
          var s = p.schema || {{}};
          return {{ name: "[" + (p.in || "") + "] " + (p.name || ""), type: s.type || "", required: !!p.required, desc: p.description || "", enumVal: s.enum }};
        }});
        htmlParts.push(renderTable("请求参数 (Parameters)", paramRows));
        var reqContent = (op.requestBody && op.requestBody.content) || {{}};
        Object.keys(reqContent).forEach(function (mt) {{
          var mobj = reqContent[mt] || {{}};
          htmlParts.push(renderTable("请求体 (" + mt + ")", flattenProps(mobj.schema, "", [])));
          if (mobj.example !== undefined) htmlParts.push("<h4>请求示例</h4><pre class='json-box'>" + esc(JSON.stringify(mobj.example, null, 2)) + "</pre>");
        }});
        var resp200 = ((op.responses || {{}})["200"] || {{}}).content || {{}};
        Object.keys(resp200).forEach(function (mt) {{
          var mobj = resp200[mt] || {{}};
          htmlParts.push(renderTable("200 响应 (" + mt + ")", flattenProps(mobj.schema, "", [])));
          if (mobj.example !== undefined) htmlParts.push("<h4>响应示例</h4><pre class='json-box'>" + esc(JSON.stringify(mobj.example, null, 2)) + "</pre>");
        }});
        htmlParts.push("</div>");
        document.getElementById("detail-pane").innerHTML = htmlParts.join("");
      }}

      function renderNav(filterText) {{
        var q = (filterText || "").trim().toLowerCase();
        var grouped = {{}};
        allOps.forEach(function (item, idx) {{
          var st = item.op["x-apifox-status"] || "";
          var maint = item.op["x-apifox-maintainer"] || "";
          var hay = (item.route + " " + (item.op.summary || "") + " " + item.tags.join(" ") + " " + st + " " + statusLabel(st) + " " + maint).toLowerCase();
          if (q && hay.indexOf(q) === -1) return;
          (grouped[item.folder] = grouped[item.folder] || []).push({{ item: item, idx: idx }});
        }});
        var navHtml = [];
        Object.keys(grouped).sort().forEach(function (folder) {{
          navHtml.push('<div class="grp-title">' + esc(folder) + " (" + grouped[folder].length + ")</div>");
          grouped[folder].forEach(function (entry) {{
            var it = entry.item;
            navHtml.push('<button type="button" class="nav-item' + (it.op.deprecated ? " dep" : "") + '" data-idx="' + entry.idx + '"><span class="m-tag m-' + esc(it.method.toLowerCase()) + '">' + esc(it.method) + "</span><span>" + esc(it.op.summary || it.route) + "</span></button>");
          }});
        }});
        var nav = document.getElementById("nav-list");
        nav.innerHTML = navHtml.join("") || '<div style="padding:12px;color:#64748b;">无匹配接口</div>';
        nav.querySelectorAll(".nav-item").forEach(function (btn) {{
          btn.addEventListener("click", function () {{ selectOp(Number(btn.getAttribute("data-idx"))); }});
        }});
      }}

      window.__bootFallback = function () {{
        usingFallback = true;
        document.getElementById("scalar-mount").style.display = "none";
        document.getElementById("offline-reader").style.display = "block";
        document.getElementById("toggle-mode-btn").textContent = window.Scalar ? "切换 Scalar 视图" : "离线视图已启用";
        renderNav("");
        if (allOps.length) selectOp(0);
      }};

      window.__bootDocs = function () {{
        if (window.Scalar && typeof window.Scalar.createApiReference === "function") {{
          if (!scalarInitialized) {{
            scalarInitialized = true;
            window.Scalar.createApiReference("#scalar-mount", {{ content: spec, theme: "default", layout: "modern" }});
          }}
          usingFallback = false;
          document.getElementById("scalar-mount").style.display = "block";
          document.getElementById("offline-reader").style.display = "none";
          document.getElementById("toggle-mode-btn").textContent = "切换离线/精简视图";
          return;
        }}
        window.__bootFallback();
      }};

      window.__toggleViewMode = function () {{
        if (usingFallback && window.Scalar) {{ window.__bootDocs(); }} else {{ window.__bootFallback(); }}
      }};

      window.__downloadJson = function () {{
        var blob = new Blob([JSON.stringify(spec, null, 2)], {{ type: "application/json;charset=utf-8" }});
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = ({json.dumps(f"{doc_title}-{doc_ver}.openapi.json", ensure_ascii=False).replace("<", "\\u003c")}).replace(/\\s+/g, "-");
        a.click();
      }};

      document.getElementById("search-input").addEventListener("input", function (e) {{ renderNav(e.target.value); }});
      if (document.readyState === "loading") {{
        document.addEventListener("DOMContentLoaded", function () {{
          setTimeout(function () {{ if (!scalarInitialized && !window.Scalar) window.__bootFallback(); else if (window.Scalar) window.__bootDocs(); }}, 1800);
        }});
      }} else if (window.Scalar) {{
        window.__bootDocs();
      }} else {{
        setTimeout(function () {{ if (!scalarInitialized) window.__bootFallback(); }}, 1800);
      }}
    }})();
  </script>
</body>
</html>
"""


def render_portal_html(entries: list[dict[str, Any]], portal_title: str = "API Contracts 接口文档导航中心") -> str:
    """生成多项目文档总览页 index.html，便于 GitLab Artifact / Pages 统一跳转。"""
    cards: list[str] = []
    for item in entries:
        pid = html.escape(str(item.get("project_id") or ""))
        dname = html.escape(str(item.get("display_name") or pid))
        ver = html.escape(str(item.get("version") or "—"))
        ref = html.escape(str(item.get("ref") or ""))
        ops = int(item.get("op_count") or 0)
        docs_href = html.escape(str(item.get("docs_href") or ""), quote=True)
        json_href = html.escape(str(item.get("json_href") or ""), quote=True)
        diff_href = html.escape(str(item.get("diff_href") or ""), quote=True)

        links = []
        if docs_href:
            links.append(f'<a class="btn primary" href="{docs_href}">在线浏览全部接口</a>')
        if json_href:
            links.append(f'<a class="btn" href="{json_href}">下载 Full OpenAPI JSON</a>')
        if diff_href:
            links.append(f'<a class="btn" href="{diff_href}">查看前端 Agent 变更清单</a>')
        cards.append(
            f'<div class="card"><h3>{dname}</h3>'
            f'<p class="meta"><code>{pid}</code> · 版本 <strong>{ver}</strong> · {ops} 个接口'
            f'{f" · {ref}" if ref else ""}</p>'
            f'<div class="actions">{" ".join(links)}</div></div>'
        )
    esc_title = html.escape(portal_title)
    body = "\n".join(cards) if cards else '<div class="card">暂无可展示的项目文档产物。</div>'
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{esc_title}</title>
  <style>
    body {{ font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", sans-serif; background:#f8fafc; color:#0f172a; margin:0; padding:32px 20px; }}
    .wrap {{ max-width:980px; margin:0 auto; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(320px, 1fr)); gap:16px; margin-top:20px; }}
    .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:12px; padding:18px; }}
    .meta {{ color:#64748b; font-size:13px; }}
    .actions {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }}
    .btn {{ padding:6px 12px; border-radius:6px; border:1px solid #cbd5e1; text-decoration:none; color:#0f172a; font-size:13px; background:#fff; }}
    .btn.primary {{ background:#2563eb; border-color:#2563eb; color:#fff; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{esc_title}</h1>
    <p class="meta">由契约仓库 CI 自动生成。提示：仅限已登录并具备该 GitLab 仓库读权限的成员访问。</p>
    <div class="grid">{body}</div>
  </div>
</body>
</html>
"""


def sync_apifox_openapi(
    *,
    openapi_text: str,
    apifox_project_id: str,
    token: str,
    api_base: str = "https://api.apifox.com",
    api_version: str = "2024-03-28",
    target_endpoint_folder_id: int | None = None,
    target_branch_id: int | None = None,
    module_id: int | None = None,
    endpoint_overwrite_behavior: str = "OVERWRITE_EXISTING",
    schema_overwrite_behavior: str = "OVERWRITE_EXISTING",
    update_folder_of_changed_endpoint: bool = True,
    delete_unmatched_resources: bool = False,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    """通过 Apifox Open API 将全量或增量 OpenAPI JSON 推送同步到目标项目。"""
    url = f"{api_base.rstrip('/')}/v1/projects/{apifox_project_id}/import-openapi?locale=zh-CN"
    options: dict[str, Any] = {
        "endpointOverwriteBehavior": endpoint_overwrite_behavior,
        "schemaOverwriteBehavior": schema_overwrite_behavior,
        "updateFolderOfChangedEndpoint": bool(update_folder_of_changed_endpoint),
        "deleteUnmatchedResources": bool(delete_unmatched_resources),
    }
    if target_endpoint_folder_id is not None and int(target_endpoint_folder_id) > 0:
        options["targetEndpointFolderId"] = int(target_endpoint_folder_id)
    if target_branch_id is not None and int(target_branch_id) > 0:
        options["targetBranchId"] = int(target_branch_id)
    if module_id is not None and int(module_id) > 0:
        options["moduleId"] = int(module_id)

    payload = {"input": openapi_text, "options": options}
    if dry_run:
        return 0, {"dry_run": True, "url": url, "options": options, "input_bytes": len(openapi_text.encode("utf-8"))}

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            # 显式指定标准 User-Agent：默认 Python-urllib/* 会被 api.apifox.com 前置 WAF 静默拦截为假 201 空体
            "User-Agent": "apifox-sync-cli/1.0",
            "X-Apifox-Api-Version": api_version,
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw_body = resp.read().decode("utf-8", "replace")
            content_type = str(resp.headers.get("Content-Type") or "")
            if not raw_body.strip():
                return 1, {
                    "status": resp.status,
                    "content_type": content_type,
                    "url": url,
                    "error": "Apifox 返回空响应体（可能被前置 WAF 拦截，未真正送达应用服务）",
                }
            try:
                body_json = json.loads(raw_body)
            except Exception:
                return 1, {
                    "status": resp.status,
                    "content_type": content_type,
                    "url": url,
                    "error": "Apifox 返回非 JSON 响应（可能被网关或 WAF 拦截）",
                    "raw": raw_body[:500],
                }
            if not isinstance(body_json, dict) or body_json.get("success") is False or "errorCode" in body_json:
                return 1, {"status": resp.status, "url": url, "error": body_json}
            data = body_json.get("data") if isinstance(body_json.get("data"), dict) else {}
            counters = data.get("counters") if isinstance(data.get("counters"), dict) else {}
            if data.get("errors") or int(counters.get("endpointFailed") or 0) > 0:
                return 1, {"status": resp.status, "url": url, "response": body_json}
            return 0, {"status": resp.status, "url": url, "response": body_json}
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", "replace")[:800]
        return 1, {"status": exc.code, "url": url, "error": err_text}
    except Exception as exc:
        return 1, {"url": url, "error": str(exc)}

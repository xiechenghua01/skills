#!/usr/bin/env python3
"""从业务源码仓库（目前聚焦 PHP Hyperf 控制器）解析路由方法并通过 git blame 计算多数行归属。"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

_STR_RE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"")
_ATTR_HEAD_RE = re.compile(
    r"\s*#\[(?:[A-Za-z0-9_\\]+\\)?(Controller|AutoController|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping)\s*(?:\((.*)\))?\]",
    re.DOTALL,
)
_FN_RE = re.compile(r"^\s*(?:public|protected|private)\s+(?:static\s+)?function\s+([A-Za-z0-9_]+)\s*\(")
_CLASS_RE = re.compile(r"^\s*(?:abstract\s+|final\s+)?class\s+")


def _parse_attr_path(arg_str: str) -> str | None:
    if not arg_str:
        return None
    named = re.search(r"(?:prefix|path)\s*:\s*['\"]([^'\"]*)['\"]", arg_str)
    if named:
        return named.group(1)
    positional = re.match(r"\s*['\"]([^'\"]*)['\"]", arg_str)
    return positional.group(1) if positional else None


def _strip_php_strings_and_line_comments(line: str) -> str:
    cleaned = _STR_RE.sub("", line)
    for comment_marker in ("//", "#"):
        if comment_marker in cleaned and not cleaned.lstrip().startswith("#["):
            cleaned = cleaned.split(comment_marker, 1)[0]
    return cleaned


def extract_php_hyperf_routes(php_text: str) -> list[dict[str, Any]]:
    """从 PHP 8 Hyperf 控制器文本提取 (method, path, start_line, end_line, fn_name)。"""
    lines = php_text.splitlines()
    cls_prefix = ""
    pending_attrs: list[tuple[str, str]] = []
    out: list[dict[str, Any]] = []
    idx = 0

    while idx < len(lines):
        stripped = lines[idx].strip()
        if stripped.startswith("#["):
            buf = lines[idx]
            depth = _strip_php_strings_and_line_comments(lines[idx]).count("[") - _strip_php_strings_and_line_comments(lines[idx]).count("]")
            while depth > 0 and idx + 1 < len(lines):
                idx += 1
                buf += "\n" + lines[idx]
                delta = _strip_php_strings_and_line_comments(lines[idx])
                depth += delta.count("[") - delta.count("]")
            matched = _ATTR_HEAD_RE.match(buf)
            if matched:
                kind = matched.group(1)
                args = (matched.group(2) or "").strip()
                if kind in {"Controller", "AutoController"}:
                    cls_prefix = _parse_attr_path(args) or ""
                else:
                    pending_attrs.append((kind, args))
            idx += 1
            continue

        if _CLASS_RE.match(stripped):
            pending_attrs = []
            idx += 1
            continue

        fn_match = _FN_RE.match(lines[idx])
        if fn_match:
            fn_name = fn_match.group(1)
            fn_start = idx + 1
            brace_depth = 0
            saw_open = False
            cursor = idx
            while cursor < len(lines):
                clean_ln = _strip_php_strings_and_line_comments(lines[cursor])
                opens = clean_ln.count("{")
                closes = clean_ln.count("}")
                brace_depth += opens
                if opens > 0:
                    saw_open = True
                brace_depth -= closes
                if saw_open and brace_depth <= 0:
                    break
                cursor += 1
            fn_end = cursor + 1

            if pending_attrs:
                for kind, args in pending_attrs:
                    mpath = _parse_attr_path(args)
                    if mpath is None:
                        full = f"{cls_prefix.rstrip('/')}/{fn_name}"
                    elif mpath == "":
                        full = cls_prefix or "/"
                    elif mpath.startswith("/"):
                        full = mpath
                    else:
                        full = f"{cls_prefix.rstrip('/')}/{mpath}"
                    if not full.startswith("/"):
                        full = "/" + full

                    if kind == "RequestMapping":
                        methods_m = re.search(r"methods\s*:\s*\[([^\]]+)\]", args)
                        methods = (
                            [m.strip(" '\"\t").upper() for m in methods_m.group(1).split(",") if m.strip(" '\"\t")]
                            if methods_m
                            else ["GET", "POST"]
                        )
                    else:
                        methods = [kind.replace("Mapping", "").upper()]

                    for meth in methods:
                        out.append(
                            {
                                "method": meth,
                                "path": full,
                                "start_line": fn_start,
                                "end_line": fn_end,
                                "function": fn_name,
                            }
                        )
                pending_attrs = []
            idx = cursor + 1
            continue

        idx += 1

    return out


def _git_ls_php(repo_root: Path, ref: str, controller_subdir: str = "app/Controller") -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "ls-tree", "-r", "--name-only", ref, controller_subdir],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip().endswith(".php")]


def _git_show_text(repo_root: Path, ref: str, rel_path: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{ref}:{rel_path}"],
        capture_output=True,
        text=True,
    )
    return proc.stdout if proc.returncode == 0 else None


def _git_blame_file_lines(repo_root: Path, ref: str, rel_path: str) -> dict[int, tuple[str, str, str]]:
    """按文件一次性拉取 git blame --line-porcelain，返回 line_no -> (author, author_email, code_line)。"""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "blame", "--line-porcelain", ref, "--", rel_path],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return {}

    result: dict[int, tuple[str, str, str]] = {}
    commit_meta: dict[str, tuple[str, str]] = {}
    cur_sha = ""
    cur_line_no = 0
    cur_author = ""
    cur_email = ""

    for raw in proc.stdout.splitlines():
        if raw.startswith("\t"):
            if cur_sha and cur_sha not in commit_meta and (cur_author or cur_email):
                commit_meta[cur_sha] = (cur_author, cur_email)
            author, email = commit_meta.get(cur_sha, (cur_author, cur_email))
            if cur_line_no > 0:
                result[cur_line_no] = (author, email, raw[1:])
            continue

        header = re.match(r"^([0-9a-f]{40})\s+\d+\s+(\d+)(?:\s+\d+)?$", raw)
        if header:
            cur_sha = header.group(1)
            cur_line_no = int(header.group(2))
            cur_author, cur_email = commit_meta.get(cur_sha, ("", ""))
        elif raw.startswith("author "):
            cur_author = raw[7:].strip()
        elif raw.startswith("author-mail "):
            cur_email = raw[12:].strip("<> ")
    return result


def build_source_route_ownership_index(
    repo_root: Path,
    *,
    source_refs: list[str],
    author_map: dict[str, str],
    controller_subdir: str = "app/Controller",
) -> dict[tuple[str, str], dict[str, Any]]:
    """按优先分支顺序索引路由并在控制器方法代码区间内统计多数行归属。"""
    norm_map = {str(k).strip().lower(): str(v).strip() for k, v in author_map.items() if str(k).strip() and str(v).strip()}
    route_meta: dict[tuple[str, str], tuple[str, str, dict[str, Any]]] = {}
    needed_files: set[tuple[str, str]] = set()

    for ref in source_refs:
        for rel in _git_ls_php(repo_root, ref, controller_subdir):
            text = _git_show_text(repo_root, ref, rel)
            if not text:
                continue
            for item in extract_php_hyperf_routes(text):
                key = (item["method"], item["path"])
                if key not in route_meta:
                    route_meta[key] = (ref, rel, item)
                    needed_files.add((ref, rel))

    blame_cache: dict[tuple[str, str], dict[int, tuple[str, str, str]]] = {
        (ref, rel): _git_blame_file_lines(repo_root, ref, rel)
        for ref, rel in sorted(needed_files)
    }

    ownership: dict[tuple[str, str], dict[str, Any]] = {}
    for key, (ref, rel, item) in route_meta.items():
        blamed = blame_cache.get((ref, rel), {})
        raw_votes: Counter[str] = Counter()
        mapped_votes: Counter[str] = Counter()
        for ln in range(item["start_line"], item["end_line"] + 1):
            entry = blamed.get(ln)
            if not entry:
                continue
            author, email, code_text = entry
            if code_text.strip() in {"", "{", "}"}:
                continue
            raw_key = author or email or "UNKNOWN"
            raw_votes[raw_key] += 1
            mapped = norm_map.get(author.lower()) or norm_map.get(email.lower())
            mapped_votes[mapped if mapped else f"UNMAPPED:{raw_key}"] += 1

        winner_tag = mapped_votes.most_common(1)[0][0] if mapped_votes else None
        maintainer = None if not winner_tag or winner_tag.startswith("UNMAPPED:") else winner_tag
        ownership[key] = {
            "ref": ref,
            "file": rel,
            "function": item["function"],
            "start_line": item["start_line"],
            "end_line": item["end_line"],
            "maintainer": maintainer,
            "winner_raw_or_mapped": winner_tag,
            "mapped_votes": dict(mapped_votes),
            "raw_votes": dict(raw_votes),
        }

    return ownership

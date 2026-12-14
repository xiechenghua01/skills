#!/usr/bin/env python3
"""生命周期与原子工具（openapi_lifecycle.py）及新校验规则的端到端测试。"""

from __future__ import annotations

import copy
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SCRIPTS = SKILL_DIR / "scripts"
GOOD_FIXTURE = TESTS_DIR / "fixtures" / "response-contract-good.openapi.json"
BAD_FIXTURE = TESTS_DIR / "fixtures" / "response-contract-bad.openapi.json"

sys.path.insert(0, str(SCRIPTS))
import openapi_lifecycle as lc  # noqa: E402


def run_tool(script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    merged_env = os.environ.copy()
    merged_env.setdefault("WRITE_OPENAPI_PROFILE", "/tmp/write-openapi-json-test-default-unset.json")
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        capture_output=True,
        text=True,
        env=merged_env,
    )


def make_min_op(
    summary: str,
    folder: str = "巡检管理",
    tags_extra: list[str] | None = None,
    deprecated: bool = False,
    desc: str = "### 业务说明\n测试接口说明。\n\n### 前置依赖\n- 无\n\n### 参数校验与异常分支\n- 参数非法返回提示。",
) -> dict:
    tags = [folder, *(tags_extra or [])]
    return {
        "summary": summary,
        "deprecated": deprecated,
        "description": desc,
        "tags": tags,
        "parameters": [
            {
                "name": "keyword",
                "in": "query",
                "description": "查询关键字",
                "required": False,
                "example": "uav",
                "schema": {"type": "string"},
            }
        ],
        "responses": {
            "200": {
                "description": "成功",
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "code": {"type": "integer", "const": 200, "example": 200, "description": "业务响应码，成功固定为 200"},
                                "trace_id": {"type": "string", "description": "请求链路ID", "example": "01J0001"},
                                "message": {"type": "string", "description": "响应提示消息", "example": "成功"},
                                "data": {
                                    "type": "object",
                                    "description": "查询返回对象，包含记录总数",
                                    "properties": {
                                        "total": {"type": "integer", "description": "匹配记录总条数", "example": 1}
                                    },
                                    "required": ["total"],
                                },
                            },
                            "required": ["code", "trace_id", "message", "data"],
                        },
                        "example": {"code": 200, "trace_id": "01J0001", "message": "成功", "data": {"total": 1}},
                    }
                },
            }
        },
    }


class LifecycleAndValidationTests(unittest.TestCase):
    def test_duplicate_json_key_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dup-keys.openapi.json"
            p.write_text('{"openapi":"3.1.0","openapi":"3.1.0"}', encoding="utf-8")
            proc = run_tool("validate_openapi.py", str(p))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("JSON-002", proc.stdout)

    def test_deprecated_validation_rules(self) -> None:
        doc = json.loads(GOOD_FIXTURE.read_text(encoding="utf-8"))
        first_path = next(iter(doc["paths"]))
        first_method = next(iter(doc["paths"][first_path]))

        with tempfile.TemporaryDirectory() as tmp:
            # 1) deprecated: true without explanation -> OP-008
            bad_dep = copy.deepcopy(doc)
            bad_dep["paths"][first_path][first_method]["deprecated"] = True
            bad_dep["paths"][first_path][first_method]["description"] = "普通描述未写原因"
            p_bad = Path(tmp) / "dep-no-reason.openapi.json"
            p_bad.write_text(lc.dump_openapi_json(bad_dep), encoding="utf-8")
            proc_bad = run_tool("validate_openapi.py", str(p_bad))
            self.assertEqual(proc_bad.returncode, 1)
            self.assertIn("OP-008", proc_bad.stdout)

            # 2) deprecated: true with 废弃说明 -> PASS
            good_dep = copy.deepcopy(doc)
            good_dep["paths"][first_path][first_method]["deprecated"] = True
            good_dep["paths"][first_path][first_method]["description"] = "已废弃：请改用新版查询接口。"
            p_good = Path(tmp) / "dep-with-reason.openapi.json"
            p_good.write_text(lc.dump_openapi_json(good_dep), encoding="utf-8")
            proc_good = run_tool("validate_openapi.py", str(p_good))
            self.assertEqual(proc_good.returncode, 0, proc_good.stdout)

            # 3) deprecated: non-bool -> OP-005
            non_bool = copy.deepcopy(doc)
            non_bool["paths"][first_path][first_method]["deprecated"] = "true"
            p_nb = Path(tmp) / "dep-non-bool.openapi.json"
            p_nb.write_text(lc.dump_openapi_json(non_bool), encoding="utf-8")
            proc_nb = run_tool("validate_openapi.py", str(p_nb))
            self.assertEqual(proc_nb.returncode, 1)
            self.assertIn("OP-005", proc_nb.stdout)

    def test_compare_issues_catches_offsetting_new_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            before = Path(tmp) / "before.json"
            after = Path(tmp) / "after.json"
            before.write_text(json.dumps({"files": [{"file": "/a/demo.openapi.json", "issues": [{"code": "RES-003", "message": "old1", "severity": "error"}, {"code": "RES-004", "message": "old2", "severity": "error"}]}]}), encoding="utf-8")
            # Fixed old1 & old2, introduced a new error -> total dropped 2 -> 1, yet net-new error MUST be caught!
            after.write_text(json.dumps({"files": [{"file": "/a/demo.openapi.json", "issues": [{"code": "REQ-018", "message": "newly_introduced", "severity": "error"}]}]}), encoding="utf-8")
            proc = run_tool("openapi_lifecycle.py", "compare-issues", "--before", str(before), "--after", str(after))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("REQ-018", proc.stdout)

    def test_end_to_end_lifecycle_split_diff_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "contract-repo"
            proj = repo / "projects" / "demo-sys"
            mods = proj / "modules"
            mods.mkdir(parents=True)

            (proj / "project.json").write_text(
                json.dumps(
                    {
                        "project_id": "demo-sys",
                        "display_name": "演示运行系统",
                        "stack": "php-hyperf",
                        "latest_version": "v1.6.4.1",
                        "base_tag": "",
                        "partner_defaults": {
                            "staging_url": "https://staging.example.test",
                            "prod_url": "https://api.example.test",
                            "auth_scheme": "Bearer JWT",
                            "headers": ["Authorization: Bearer <token>"],
                            "response_envelope": "HTTP 200 JSON {code, trace_id, message, data}",
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            # Build baseline module with 4 endpoints across 2 Apifox folders
            paths = {
                "/inspections/list": {"get": make_min_op("巡检列表", "巡检管理/列表", ["v1.6.4.1"])},
                "/inspections/detail": {"get": make_min_op("巡检详情", "巡检管理/列表", ["v1.6.4.1"])},
                "/inspections/legacy": {"delete": make_min_op("旧版删除巡检", "巡检管理/操作", ["v1.6.4.1"])},
                "/airspace/index": {"get": make_min_op("空域查询", "空域管理", ["v1.6.4.1"])},
            }
            mod_file = mods / "core-ops.openapi.json"
            mod_file.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "演示运行系统", "核心模块契约", "v1.6.4.1", paths)
                ),
                encoding="utf-8",
            )

            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.local"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "baseline"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "tag", "demo-sys/v1.6.4.1"], check=True)

            # 1) Split with a tight cap (3,500 B) so 4 ops split into multiple subfiles; verify exact <= cap & conservation
            proc_split = run_tool("openapi_lifecycle.py", "split", "--project-dir", str(proj), "--max-bytes", "3500")
            self.assertEqual(proc_split.returncode, 0, proc_split.stdout + proc_split.stderr)
            self.assertIn("Conservation check PASSED: 4/4", proc_split.stdout)
            split_files = list(mods.rglob("*.openapi.json"))
            self.assertGreaterEqual(len(split_files), 2)
            for sf in split_files:
                self.assertLessEqual(len(sf.read_bytes()), 3500)
                # Ensure generated filenames strictly satisfy NAME-001
                self.assertRegex(sf.name, r"^[a-z0-9]+(?:-[a-z0-9]+)*\.openapi\.json$")

            # 2) Calibration fix WITHOUT --batch: must NOT add version tag or alter info.version or create manifest
            ext_path = Path(tmp) / "op_cal.json"
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "extract-op", "--project-dir", str(proj), "--method", "GET", "--path", "/inspections/detail", "--out", str(ext_path)).returncode,
                0,
            )
            cal_data = json.loads(ext_path.read_text(encoding="utf-8"))
            cal_data["operation"]["summary"] = "巡检详情（补漏校准说明）"
            ext_path.write_text(lc.dump_openapi_json(cal_data), encoding="utf-8")
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "upsert-op", "--project-dir", str(proj), "--op-file", str(ext_path)).returncode,
                0,
            )
            cal_back = json.loads(
                run_tool("openapi_lifecycle.py", "index", "--project-dir", str(proj)).stdout
            )
            detail_row = next(r for r in cal_back["operations"] if r["path"] == "/inspections/detail")
            self.assertEqual(detail_row["tags"], ["巡检管理/列表", "v1.6.4.1"])
            self.assertFalse((proj / "batches").exists())

            # 3) Major release v1.6.3.2: modify /airspace/index, add POST /airspace/index, deprecate /inspections/legacy
            ext_air = Path(tmp) / "op_air.json"
            run_tool("openapi_lifecycle.py", "extract-op", "--project-dir", str(proj), "--method", "GET", "--path", "/airspace/index", "--out", str(ext_air))
            air_data = json.loads(ext_air.read_text(encoding="utf-8"))
            air_data["operation"]["parameters"].append(
                {
                    "name": "only_active",
                    "in": "query",
                    "description": "仅查有效空域",
                    "required": False,
                    "example": True,
                    "schema": {"type": "boolean"},
                }
            )
            ext_air.write_text(lc.dump_openapi_json(air_data), encoding="utf-8")
            # Upsert twice to verify idempotency of batch tag v1.6.3.2
            for _ in range(2):
                p_ups = run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(ext_air),
                    "--batch",
                    "v1.6.3.2",
                    "--base-tag",
                    "demo-sys/v1.6.4.1",
                )
                self.assertEqual(p_ups.returncode, 0, p_ups.stderr)

            post_air = {
                "target_file": air_data["source_file"],
                "method": "post",
                "path": "/airspace/index",
                "operation": make_min_op("新建空域配置", "空域管理"),
            }
            post_file = Path(tmp) / "op_post.json"
            post_file.write_text(lc.dump_openapi_json(post_air), encoding="utf-8")
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(post_file),
                    "--batch",
                    "v1.6.3.2",
                    "--base-tag",
                    "demo-sys/v1.6.4.1",
                ).returncode,
                0,
            )

            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "deprecate-op",
                    "--project-dir",
                    str(proj),
                    "--method",
                    "DELETE",
                    "--path",
                    "/inspections/legacy",
                    "--batch",
                    "v1.6.3.2",
                    "--base-tag",
                    "demo-sys/v1.6.4.1",
                    "--reason",
                    "请改用新版归档接口",
                ).returncode,
                0,
            )

            # Check tags order & idempotency
            idx_after = json.loads(run_tool("openapi_lifecycle.py", "index", "--project-dir", str(proj)).stdout)
            air_get = next(r for r in idx_after["operations"] if r["method"] == "GET" and r["path"] == "/airspace/index")
            self.assertEqual(air_get["tags"], ["空域管理", "v1.6.4.1", "v1.6.3.2"])

            # 4) Commit & tag v1.6.3.2 then run semantic-diff across split!
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1.6.3.2"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "tag", "demo-sys/v1.6.3.2"], check=True)

            diff_proc = run_tool(
                "openapi_lifecycle.py",
                "semantic-diff",
                "--repo-root",
                str(repo),
                "--modules-rel",
                "projects/demo-sys/modules",
                "--base",
                "demo-sys/v1.6.4.1",
                "--target",
                "demo-sys/v1.6.3.2",
                "--json",
            )
            self.assertEqual(diff_proc.returncode, 0, diff_proc.stderr)
            diff_json = json.loads(diff_proc.stdout)
            self.assertEqual([(x["method"], x["path"]) for x in diff_json["added"]], [("POST", "/airspace/index")])
            self.assertEqual([(x["method"], x["path"]) for x in diff_json["newly_deprecated"]], [("DELETE", "/inspections/legacy")])
            self.assertEqual(
                sorted((x["method"], x["path"]) for x in diff_json["modified"]),
                [("GET", "/airspace/index"), ("GET", "/inspections/detail")],
            )
            self.assertEqual(diff_json["removed"], [])

            # 5) Batch export, partner export + INTEGRATION.md, README.md
            eb_proc = run_tool("openapi_lifecycle.py", "export-batch", "--project-dir", str(proj), "--batch", "v1.6.3.2")
            self.assertEqual(eb_proc.returncode, 0, eb_proc.stdout + eb_proc.stderr)
            batch_file = proj / "exports" / "batches" / "v1.6.3.2" / "demo-sys-batch-changes.openapi.json"
            self.assertTrue(batch_file.exists())
            batch_doc = json.loads(batch_file.read_text(encoding="utf-8"))
            self.assertEqual(batch_doc["info"]["title"], "演示运行系统")
            self.assertEqual(set(batch_doc["paths"]["/airspace/index"]), {"get", "post"})

            ep_proc = run_tool(
                "openapi_lifecycle.py",
                "export-partner",
                "--project-dir",
                str(proj),
                "--partner-name",
                "ext-corp",
                "--prefix",
                "/inspections",
            )
            self.assertEqual(ep_proc.returncode, 0, ep_proc.stdout + ep_proc.stderr)
            partner_json = json.loads((proj / "exports" / "partners" / "ext-corp" / "ext-corp-api.openapi.json").read_text(encoding="utf-8"))
            # Deprecated /inspections/legacy must be excluded by default
            self.assertNotIn("/inspections/legacy", partner_json["paths"])
            integration_md = (proj / "exports" / "partners" / "ext-corp" / "INTEGRATION.md").read_text(encoding="utf-8")
            self.assertIn("https://api.example.test", integration_md)
            self.assertIn("Bearer JWT", integration_md)

            rm_proc = run_tool("openapi_lifecycle.py", "gen-readme", "--project-dir", str(proj))
            self.assertEqual(rm_proc.returncode, 0, rm_proc.stdout)
            readme_text = (proj / "README.md").read_text(encoding="utf-8")
            self.assertIn("待人工确认退场的历史废弃接口", readme_text)
            self.assertIn("DELETE /inspections/legacy", readme_text)

    def test_single_oversized_operation_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            mods = proj / "modules"
            mods.mkdir(parents=True)
            huge_op = make_min_op("超大单接口例外")
            # Make single op exceed max-bytes=2000
            huge_op["description"] += "\n" + ("超长业务补充描述内容" * 120)
            f = mods / "huge.openapi.json"
            f.write_text(lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Huge", "Desc", "1.0.0", {"/huge": {"get": huge_op}})), encoding="utf-8")
            proc = run_tool("openapi_lifecycle.py", "split", "--project-dir", str(proj), "--max-bytes", "2000")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Conservation check PASSED: 1/1", proc.stdout)

            audit_proc = run_tool("openapi_lifecycle.py", "audit", "--project-dir", str(proj), "--max-bytes", "2000")
            self.assertEqual(audit_proc.returncode, 0)
            self.assertIn("[SINGLE-OP-EXCEED]", audit_proc.stdout)

    def test_form_urlencoded_binary_download_and_auth_scoping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1) OAuth2 form-urlencoded login + access_token in 200 response -> PASSES with hints
            oauth_op = make_min_op("密码模式登录", "认证管理")
            oauth_op["parameters"] = []
            oauth_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/x-www-form-urlencoded": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "username": {"type": "string", "description": "登录账号", "example": "admin"},
                                "password": {"type": "string", "description": "登录密码", "example": "Pass123"},
                            },
                            "required": ["username", "password"],
                        },
                        "example": {"username": "admin", "password": "Pass123"},
                    }
                },
            }
            oauth_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]["properties"]["access_token"] = {
                "type": "string",
                "description": "颁发的 Bearer 访问令牌",
                "example": "jwt-sample",
            }
            p_oauth = tmp_dir / "auth-token.openapi.json"
            p_oauth.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "认证", "登录", "1.0.0", {"/oauth/token": {"post": oauth_op}})),
                encoding="utf-8",
            )
            for script in ("validate_openapi.py", "validate_openapi_request_contract.py", "validate_openapi_response_contract.py"):
                pr = run_tool(script, str(p_oauth))
                self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)
            struct_out = run_tool("validate_openapi.py", str(p_oauth)).stdout
            self.assertIn("BODY-006", struct_out)
            self.assertIn("AUTH-003", struct_out)

            # 2) Unknown text/plain requestBody still rejected by BODY-004 + REQ-004
            bad_media_op = copy.deepcopy(oauth_op)
            bad_media_op["requestBody"]["content"] = {
                "text/plain": {"schema": {"type": "string", "description": "纯文本", "example": "hi"}}
            }
            p_bad_media = tmp_dir / "bad-media.openapi.json"
            p_bad_media.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Bad", "Desc", "1.0.0", {"/raw": {"post": bad_media_op}})),
                encoding="utf-8",
            )
            self.assertIn("BODY-004", run_tool("validate_openapi.py", str(p_bad_media)).stdout)
            self.assertIn("REQ-004", run_tool("validate_openapi_request_contract.py", str(p_bad_media)).stdout)

            # 3) Binary download 200 response -> PASSES with RESP-003 hint
            bin_op = make_min_op("导出二进制表格", "统计导出")
            bin_op["responses"]["200"] = {
                "description": "文件下载流",
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary", "description": "导出的 Excel 文件流"}
                    }
                },
            }
            p_bin = tmp_dir / "binary-export.openapi.json"
            p_bin.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Export", "Binary", "1.0.0", {"/export/file": {"get": bin_op}})),
                encoding="utf-8",
            )
            for script in ("validate_openapi.py", "validate_openapi_request_contract.py", "validate_openapi_response_contract.py"):
                pr = run_tool(script, str(p_bin))
                self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)
            self.assertIn("RESP-003", run_tool("validate_openapi.py", str(p_bin)).stdout)

            # 4) RequestBody carrying app_id still triggers AUTH-002 error when unwaived
            auth_req_op = copy.deepcopy(oauth_op)
            auth_req_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"app_id": {"type": "string", "description": "平台应用标识", "example": "app01"}},
                            "required": ["app_id"],
                        },
                        "example": {"app_id": "app01"},
                    }
                },
            }
            p_auth_req = tmp_dir / "req-auth.openapi.json"
            p_auth_req.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Cfg", "Desc", "1.0.0", {"/syncConfig/save": {"post": auth_req_op}})),
                encoding="utf-8",
            )
            pr_auth = run_tool("validate_openapi.py", str(p_auth_req))
            self.assertEqual(pr_auth.returncode, 1)
            self.assertIn("AUTH-002", pr_auth.stdout)

    def test_dual_media_types_and_additional_properties_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Dual media types: valid JSON + invalid multipart (missing binary field) MUST BOTH be checked!
            dual_op = make_min_op("双形态上传", "附件管理")
            dual_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"name": {"type": "string", "description": "文件名称", "example": "demo.pdf"}},
                            "required": ["name"],
                        },
                        "example": {"name": "demo.pdf"},
                    },
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "properties": {"remark": {"type": "string", "description": "上传备注说明", "example": "备注"}},
                            "required": ["remark"],
                        },
                        "example": {"remark": "备注"},
                    },
                },
            }
            p_dual = tmp_dir / "dual-media.openapi.json"
            p_dual.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Dual", "Desc", "1.0.0", {"/upload/dual": {"post": dual_op}})),
                encoding="utf-8",
            )
            p_struct = run_tool("validate_openapi.py", str(p_dual))
            self.assertEqual(p_struct.returncode, 1)
            self.assertIn("BODY-005", p_struct.stdout)
            self.assertIn("MP-006", p_struct.stdout)
            p_req = run_tool("validate_openapi_request_contract.py", str(p_dual))
            self.assertEqual(p_req.returncode, 1)
            self.assertIn("REQ-021", p_req.stdout)
            self.assertIn("REQ-007", p_req.stdout)

            # additionalProperties missing Chinese description caught by RES-003
            map_op = make_min_op("动态映射查询", "统计管理")
            map_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"] = {
                "type": "object",
                "description": "按区域编码聚合统计映射",
                "additionalProperties": {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                },
            }
            p_map = tmp_dir / "dyn-map.openapi.json"
            p_map.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "Map", "Desc", "1.0.0", {"/stats/area": {"get": map_op}})),
                encoding="utf-8",
            )
            p_resp = run_tool("validate_openapi_response_contract.py", str(p_map))
            self.assertEqual(p_resp.returncode, 1)
            self.assertIn("RES-003", p_resp.stdout)

    def test_validation_exceptions_retag_release_remove_and_ingest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "contracts-repo"
            proj = repo / "projects" / "demo-ops"

            # 1) init-project
            p_init = run_tool(
                "openapi_lifecycle.py",
                "init-project",
                "--repo-root",
                str(repo),
                "--project-id",
                "demo-ops",
                "--display-name",
                "演示管控系统",
            )
            self.assertEqual(p_init.returncode, 0, p_init.stderr)
            self.assertTrue((repo / ".gitignore").exists())
            self.assertTrue((repo / "README.md").exists())
            self.assertTrue((proj / "project.json").exists())

            # Configure validation_exceptions + attempt forbidden JSON-002 waiver (must be ignored!)
            pconf = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            pconf["latest_version"] = "v1.6.4.1"
            pconf["validation_exceptions"] = [
                {
                    "method": "POST",
                    "path": "/syncConfig/*",
                    "codes": ["AUTH-002", "FORBID-001"],
                    "reason": "配置接口持久化和校验第三方平台 app_id",
                },
                {
                    "method": "POST",
                    "path": "/callback",
                    "codes": ["AUTH-001", "AUTH-002"],
                    "reason": "外部回调固定传参 signature 和 appID",
                },
            ]
            (proj / "project.json").write_text(lc.dump_openapi_json(pconf), encoding="utf-8")

            # 2) upsert-op with registered exception passes cleanly
            sync_op = make_min_op("保存同步配置", "系统配置", ["v1.6.4.1"])
            sync_op["parameters"] = []
            sync_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "app_id": {"type": "string", "description": "第三方平台应用ID", "example": "demo-app"}
                            },
                            "required": ["app_id"],
                        },
                        "example": {"app_id": "demo-app"},
                    }
                },
            }
            cb_op = make_min_op("第三方回执回调", "外部对接", ["v1.6.4.1"])
            cb_op["parameters"] = [
                {
                    "name": "signature",
                    "in": "header",
                    "description": "HMAC 回调签名头",
                    "required": True,
                    "example": "sig-demo",
                    "schema": {"type": "string"},
                }
            ]
            cb_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"appID": {"type": "string", "description": "接入方标识", "example": "ext-1"}},
                            "required": ["appID"],
                        },
                        "example": {"appID": "ext-1"},
                    }
                },
            }
            for idx_num, (rpath, rop) in enumerate([("/syncConfig/save", sync_op), ("/callback", cb_op)], start=1):
                op_f = Path(tmp) / f"op_{idx_num}.json"
                op_f.write_text(
                    lc.dump_openapi_json(
                        {
                            "target_file": "modules/config/sync.openapi.json",
                            "method": "post",
                            "path": rpath,
                            "operation": rop,
                        }
                    ),
                    encoding="utf-8",
                )
                up = run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(op_f),
                    "--batch",
                    "v1.6.4.1",
                )
                self.assertEqual(up.returncode, 0, up.stdout + up.stderr)

            # validate-project & export-batch pass with waived exceptions
            vp = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj), "--strict-exceptions")
            self.assertEqual(vp.returncode, 0, vp.stdout + vp.stderr)
            self.assertIn("waived=3", vp.stdout)

            eb = run_tool("openapi_lifecycle.py", "export-batch", "--project-dir", str(proj), "--batch", "v1.6.4.1")
            self.assertEqual(eb.returncode, 0, eb.stdout + eb.stderr)

            # Ensure FORBID-001 can NEVER be waived even when listed in validation_exceptions
            bad_doc = json.loads((proj / "modules" / "config" / "sync.openapi.json").read_text(encoding="utf-8"))
            bad_doc["components"] = {"schemas": {}}
            (proj / "modules" / "config" / "sync.openapi.json").write_text(lc.dump_openapi_json(bad_doc), encoding="utf-8")
            vp_forbid = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj))
            self.assertEqual(vp_forbid.returncode, 1)
            self.assertIn("FORBID-001", vp_forbid.stdout)
            del bad_doc["components"]
            (proj / "modules" / "config" / "sync.openapi.json").write_text(lc.dump_openapi_json(bad_doc), encoding="utf-8")

            # 3) Git init + retag-batch v1.6.4.1 -> v1.6.3.1 + semantic-diff detects tags change
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.local"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1.6.4.1 baseline"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "tag", "demo-ops/v1.6.4.1"], check=True)

            rt = run_tool(
                "openapi_lifecycle.py",
                "retag-batch",
                "--project-dir",
                str(proj),
                "--from",
                "v1.6.4.1",
                "--to",
                "v1.6.3.1",
                "--migrate-manifest",
            )
            self.assertEqual(rt.returncode, 0, rt.stdout + rt.stderr)
            self.assertTrue((proj / "batches" / "v1.6.3.1" / "manifest.json").exists())
            self.assertFalse((proj / "batches" / "v1.6.4.1").exists())

            sd = run_tool(
                "openapi_lifecycle.py",
                "semantic-diff",
                "--repo-root",
                str(repo),
                "--modules-rel",
                "projects/demo-ops/modules",
                "--base",
                "demo-ops/v1.6.4.1",
                "--target",
                "WORKTREE",
                "--json",
            )
            self.assertEqual(sd.returncode, 0, sd.stderr)
            sd_json = json.loads(sd.stdout)
            self.assertEqual(len(sd_json["modified"]), 2)
            self.assertTrue(all(m["change_scope"] == "tags_or_meta_only" for m in sd_json["modified"]))
            self.assertTrue(any("tags 变更" in ch for m in sd_json["modified"] for ch in m["changes"]))

            # 4) release-batch flips draft -> released & updates project.json
            rel = run_tool("openapi_lifecycle.py", "release-batch", "--project-dir", str(proj), "--batch", "v1.6.3.1")
            self.assertEqual(rel.returncode, 0, rel.stdout + rel.stderr)
            rel_manifest = json.loads((proj / "batches" / "v1.6.3.1" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(rel_manifest["status"], "released")
            rel_pconf = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(rel_pconf["base_tag"], "demo-ops/v1.6.3.1")

            # 5) remove-op requires deprecated: true unless --force, then removes cleanly
            rem_fail = run_tool(
                "openapi_lifecycle.py",
                "remove-op",
                "--project-dir",
                str(proj),
                "--method",
                "POST",
                "--path",
                "/callback",
                "--reason",
                "测试拒绝未标废弃删除",
            )
            self.assertEqual(rem_fail.returncode, 1)
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "deprecate-op",
                    "--project-dir",
                    str(proj),
                    "--method",
                    "POST",
                    "--path",
                    "/callback",
                    "--batch",
                    "v1.6.3.2",
                    "--reason",
                    "旧回调接口计划下线",
                ).returncode,
                0,
            )
            rem_ok = run_tool(
                "openapi_lifecycle.py",
                "remove-op",
                "--project-dir",
                str(proj),
                "--method",
                "POST",
                "--path",
                "/callback",
                "--batch",
                "v1.6.3.2",
                "--reason",
                "老接入方已切换完毕",
            )
            self.assertEqual(rem_ok.returncode, 0, rem_ok.stderr)
            m_rem = json.loads((proj / "batches" / "v1.6.3.2" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual([(x["method"], x["path"]) for x in m_rem["removed"]], [("POST", "/callback")])

            # 6) gen-readme --repo-root refreshes root index
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "gen-readme", "--project-dir", str(proj), "--repo-root", str(repo)).returncode,
                0,
            )
            self.assertIn("demo-ops", (repo / "README.md").read_text(encoding="utf-8"))

            # 7) ingest-check catches cross-export duplicates, capture headers, non-200 & outbound candidates
            exp1 = Path(tmp) / "export-1.openapi.json"
            exp2 = Path(tmp) / "export-2.openapi.json"
            raw_op = copy.deepcopy(sync_op)
            raw_op["parameters"] = [{"name": "cookie", "in": "header", "description": "抓包残留头", "required": False, "example": "a=b", "schema": {"type": "string"}}]
            raw_op["responses"]["401"] = {"description": "未认证"}
            exp1.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "E1", "D1", "1.0", {"/openapi/push": {"post": raw_op}})),
                encoding="utf-8",
            )
            exp2.write_text(
                lc.dump_openapi_json(lc.build_openapi_wrapper({}, "E2", "D2", "1.0", {"/openapi/push": {"post": sync_op}})),
                encoding="utf-8",
            )
            ing = run_tool("openapi_lifecycle.py", "ingest-check", "--inputs", str(exp1), str(exp2), "--json")
            self.assertEqual(ing.returncode, 0, ing.stderr)
            ing_json = json.loads(ing.stdout)
            self.assertEqual(len(ing_json["duplicates"]), 1)
            self.assertFalse(ing_json["duplicates"][0]["identical"])
            self.assertEqual(len(ing_json["suspicious_headers"]), 1)
            self.assertEqual(len(ing_json["non_200_operations"]), 1)
            self.assertGreaterEqual(len(ing_json["outbound_candidates"]), 1)

            # 8) export-full from WORKTREE, historical git tag, and --exclude-deprecated
            # First add another active + deprecated pair so we test all modes cleanly
            extra_op = make_min_op("历史废弃查询", "外部对接", ["v1.6.3.2"], deprecated=True)
            extra_op["description"] += "\n\n### 废弃说明\n- 已废弃，请改用新查询接口。"
            extra_f = Path(tmp) / "op_extra.json"
            extra_f.write_text(
                lc.dump_openapi_json(
                    {
                        "target_file": "modules/config/extra.openapi.json",
                        "method": "get",
                        "path": "/syncConfig/legacyQuery",
                        "operation": extra_op,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "upsert-op", "--project-dir", str(proj), "--op-file", str(extra_f), "--batch", "v1.6.3.2").returncode,
                0,
            )

            # WORKTREE full (default keeps deprecated)
            ef_wt = run_tool("openapi_lifecycle.py", "export-full", "--project-dir", str(proj))
            self.assertEqual(ef_wt.returncode, 0, ef_wt.stdout + ef_wt.stderr)
            wt_full_path = proj / "exports" / "full" / "v1.6.3.2" / "demo-ops-full.openapi.json"
            self.assertTrue(wt_full_path.exists())
            wt_doc = json.loads(wt_full_path.read_text(encoding="utf-8"))
            self.assertEqual(set(wt_doc["paths"].keys()), {"/syncConfig/save", "/syncConfig/legacyQuery"})

            # Exclude deprecated
            ex_out = Path(tmp) / "active-only.openapi.json"
            ef_act = run_tool(
                "openapi_lifecycle.py",
                "export-full",
                "--project-dir",
                str(proj),
                "--exclude-deprecated",
                "--out",
                str(ex_out),
            )
            self.assertEqual(ef_act.returncode, 0, ef_act.stdout + ef_act.stderr)
            act_doc = json.loads(ex_out.read_text(encoding="utf-8"))
            self.assertEqual(set(act_doc["paths"].keys()), {"/syncConfig/save"})

            # Historical git tag ref (demo-ops/v1.6.4.1 had both /syncConfig/save and /callback before remove-op!)
            ef_tag = run_tool(
                "openapi_lifecycle.py",
                "export-full",
                "--project-dir",
                str(proj),
                "--ref",
                "demo-ops/v1.6.4.1",
            )
            self.assertEqual(ef_tag.returncode, 0, ef_tag.stdout + ef_tag.stderr)
            tag_full_path = proj / "exports" / "full" / "v1.6.4.1" / "demo-ops-full.openapi.json"
            self.assertTrue(tag_full_path.exists())
            tag_doc = json.loads(tag_full_path.read_text(encoding="utf-8"))
            self.assertEqual(set(tag_doc["paths"].keys()), {"/syncConfig/save", "/callback"})

    def test_controller_grouping_tag_locking_and_ingest_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            proj = repo / "projects" / "uav-demo"
            run_tool(
                "openapi_lifecycle.py",
                "init-project",
                "--repo-root",
                str(repo),
                "--project-id",
                "uav-demo",
                "--display-name",
                "无人机测试系统",
            )
            # 1) Seed existing /user/save under modules/user/account.openapi.json
            save_op = make_min_op("新建用户", "用户模块/账户模块", ["v1.0", "v1.2", "v1.4"])
            user_doc = lc.build_openapi_wrapper({}, "无人机测试系统", "用户账号", "v1.4", {"/user/save": {"post": save_op}})
            user_file = proj / "modules" / "user" / "account.openapi.json"
            user_file.parent.mkdir(parents=True, exist_ok=True)
            user_file.write_text(lc.dump_openapi_json(user_doc), encoding="utf-8")

            # 2) Upsert conflicting feature tag into existing op WITHOUT --retag-primary:
            #    must keep 用户模块/账户模块 + union historical versions + append v1.6.3.1 in-place
            mod_op = make_min_op("新增用户", "监管审查/用户基础资料", ["v1.6.3.1"])
            op_f = Path(tmp) / "mod_user_save.json"
            op_f.write_text(
                lc.dump_openapi_json(
                    {
                        "target_file": "modules/regulatory-review/user-profile.openapi.json",
                        "method": "post",
                        "path": "/user/save",
                        "operation": mod_op,
                    }
                ),
                encoding="utf-8",
            )
            up = run_tool(
                "openapi_lifecycle.py",
                "upsert-op",
                "--project-dir",
                str(proj),
                "--op-file",
                str(op_f),
                "--batch",
                "v1.6.3.1",
            )
            self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
            self.assertIn("锁定原有主目录标签", up.stderr)
            self.assertFalse((proj / "modules" / "regulatory-review" / "user-profile.openapi.json").exists())
            updated_doc = json.loads(user_file.read_text(encoding="utf-8"))
            self.assertEqual(
                updated_doc["paths"]["/user/save"]["post"]["tags"],
                ["用户模块/账户模块", "v1.0", "v1.2", "v1.4", "v1.6.3.1"],
            )

            # 3) Explicit --retag-primary overrides primary folder while preserving version union
            retag_op = make_min_op("新增用户", "用户模块/基础档案", [])
            op_rt = Path(tmp) / "retag_user.json"
            op_rt.write_text(
                lc.dump_openapi_json({"method": "post", "path": "/user/save", "operation": retag_op}),
                encoding="utf-8",
            )
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(op_rt),
                    "--retag-primary",
                ).returncode,
                0,
            )
            retagged_doc = json.loads(user_file.read_text(encoding="utf-8"))
            self.assertEqual(
                retagged_doc["paths"]["/user/save"]["post"]["tags"],
                ["用户模块/基础档案", "v1.0", "v1.2", "v1.4", "v1.6.3.1"],
            )

            # Restore back to 账户模块 for remaining checks
            restored_op = make_min_op("新建用户", "用户模块/账户模块", [])
            op_rest = Path(tmp) / "rest.json"
            op_rest.write_text(
                lc.dump_openapi_json({"method": "post", "path": "/user/save", "operation": restored_op}),
                encoding="utf-8",
            )
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(op_rest),
                    "--retag-primary",
                ).returncode,
                0,
            )

            # 4) Adding new /user/audit into another top-level dir MUST be blocked by CTRL-001
            audit_op = make_min_op("资质审核", "飞行用户资质审核", ["v1.6.3.2"])
            op_bad_dir = Path(tmp) / "bad_dir.json"
            op_bad_dir.write_text(
                lc.dump_openapi_json(
                    {
                        "target_file": "modules/flight-license-audit/audit.openapi.json",
                        "method": "get",
                        "path": "/user/audit",
                        "operation": audit_op,
                    }
                ),
                encoding="utf-8",
            )
            blk = run_tool(
                "openapi_lifecycle.py",
                "upsert-op",
                "--project-dir",
                str(proj),
                "--op-file",
                str(op_bad_dir),
                "--batch",
                "v1.6.3.2",
            )
            self.assertEqual(blk.returncode, 1)
            self.assertIn("CTRL-001", blk.stderr)

            # Writing it under modules/user/ with sub-folder tag 用户模块/飞行资质审核 succeeds
            op_good_dir = Path(tmp) / "good_dir.json"
            audit_good_op = make_min_op("资质审核", "用户模块/飞行资质审核", ["v1.6.3.2"])
            op_good_dir.write_text(
                lc.dump_openapi_json(
                    {
                        "target_file": "modules/user/flight-license-audit.openapi.json",
                        "method": "get",
                        "path": "/user/audit",
                        "operation": audit_good_op,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(op_good_dir),
                    "--batch",
                    "v1.6.3.2",
                ).returncode,
                0,
            )

            # 5) Create an on-disk cross-dir split & verify audit + validate-project + CTRL-001 exception waiver
            split_file = proj / "modules" / "regulatory-review" / "stray-user.openapi.json"
            split_file.parent.mkdir(parents=True, exist_ok=True)
            split_file.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper(
                        {},
                        "Stray",
                        "Desc",
                        "v1.6.3.1",
                        {"/api/v1/user/stray": {"get": make_min_op("离散用户接口", "监管审查/用户资料", ["v1.6.3.1"])}},
                    )
                ),
                encoding="utf-8",
            )
            # Note: /api/v1/user/stray strips api/v1 -> prefix /user -> splits with modules/user/!
            aud_fail = run_tool("openapi_lifecycle.py", "audit", "--project-dir", str(proj))
            self.assertEqual(aud_fail.returncode, 1)
            self.assertIn("[SPLIT-CTRL]", aud_fail.stdout)
            vp_fail = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj), "--json")
            self.assertEqual(vp_fail.returncode, 1)
            vp_json = json.loads(vp_fail.stdout)
            self.assertEqual(vp_json["project_issues"][0]["code"], "CTRL-001")

            # compare-issues catches project-level CTRL-001 error cleanly
            vp_clean_baseline = Path(tmp) / "vp_clean.json"
            vp_clean_baseline.write_text(json.dumps({"files": [], "project_issues": []}), encoding="utf-8")
            vp_bad_path = Path(tmp) / "vp_bad.json"
            vp_bad_path.write_text(vp_fail.stdout, encoding="utf-8")
            cmp_proc = run_tool("openapi_lifecycle.py", "compare-issues", "--before", str(vp_clean_baseline), "--after", str(vp_bad_path))
            self.assertEqual(cmp_proc.returncode, 1)
            self.assertIn("CTRL-001", cmp_proc.stdout)

            # Waiving CTRL-001 via validation_exceptions allows strict-exceptions pass
            pconf = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            pconf["validation_exceptions"] = [
                {"method": "*", "path": "/user/*", "codes": ["CTRL-001"], "reason": "临时迁移期豁免"}
            ]
            (proj / "project.json").write_text(lc.dump_openapi_json(pconf), encoding="utf-8")
            vp_waived = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj), "--strict-exceptions")
            self.assertEqual(vp_waived.returncode, 0, vp_waived.stdout + vp_waived.stderr)
            self.assertIn("waived=1", vp_waived.stdout)

            # 6) ingest-check --project-dir catches tags[0] conflict and controller prefix split across exports
            exp_a = Path(tmp) / "exp-old.json"
            exp_b = Path(tmp) / "exp-new.json"
            exp_a.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "Old", "D", "v1.0", {"/user/save": {"post": make_min_op("新建用户", "用户模块/账户模块", ["v1.0"])}})
                ),
                encoding="utf-8",
            )
            exp_b.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "New", "D", "v1.6.3.1", {"/user/save": {"post": make_min_op("新增用户", "监管审查/用户基础资料", ["v1.6.3.1"])}})
                ),
                encoding="utf-8",
            )
            ing_chk = run_tool(
                "openapi_lifecycle.py",
                "ingest-check",
                "--inputs",
                str(exp_a),
                str(exp_b),
                "--project-dir",
                str(proj),
                "--json",
            )
            self.assertEqual(ing_chk.returncode, 0, ing_chk.stderr)
            ing_data = json.loads(ing_chk.stdout)
            self.assertTrue(ing_data["duplicates"][0]["primary_tag_conflict"])
            self.assertTrue(ing_data["existing_project_collisions"][0]["primary_tag_conflict"])
            self.assertEqual(ing_data["controller_prefix_conflicts"][0]["prefix"], "/user")

    def test_agent_sync_declarative_partner_docs_and_apifox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "contracts"
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "init-project",
                    "--repo-root",
                    str(repo),
                    "--project-id",
                    "flight-portal",
                    "--display-name",
                    "飞行门户服务",
                    "--latest-version",
                    "v1.0.0",
                ).returncode,
                0,
            )
            proj = repo / "projects" / "flight-portal"

            # Baseline commit on main with 2 endpoints: /plan/submit and /plan/detail
            base_submit_op = make_min_op("提交飞行计划", "飞行计划/申报", ["v1.0.0"])
            base_submit_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["planName"],
                            "properties": {
                                "planName": {"type": "string", "description": "飞行计划名称", "example": "A1"},
                                "mode": {"type": "integer", "description": "申报模式枚举", "enum": [1, 2], "example": 1},
                            },
                        },
                        "example": {"planName": "A1", "mode": 1},
                    }
                },
            }
            base_submit_op["description"] = (
                "### 业务说明\n提交航前申请 <!-- internal:start -->内部表 t_plan_secret<!-- internal:end -->。\n\n"
                "### 内部备注\n仅内部网关透传 x-internal-id。\n\n"
                "### 参数校验与异常分支\n- 40001: 名称不能为空\n"
            )
            base_detail_op = make_min_op("查询计划详情", "飞行计划/查询", ["v1.0.0"])
            base_detail_op["parameters"] = [
                {
                    "name": "planId",
                    "in": "query",
                    "required": False,
                    "description": "飞行计划编号",
                    "example": "P100",
                    "schema": {"type": "string"},
                }
            ]
            # Deliberately include '</script>' inside unchanged endpoint description to test HTML safety!
            base_internal_op = make_min_op("内部同步任务", "飞行计划/内部运维", ["v1.0.0"])
            base_internal_op["description"] += "\n处理 </script> 字符不破页。"

            (proj / "modules" / "plan" / "plan-ops.openapi.json").parent.mkdir(parents=True, exist_ok=True)
            (proj / "modules" / "plan" / "plan-ops.openapi.json").write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper(
                        {},
                        "计划模块",
                        "计划接口",
                        "v1.0.0",
                        {
                            "/plan/submit": {"post": base_submit_op},
                            "/plan/detail": {"get": base_detail_op},
                            "/plan/internalSync": {"post": base_internal_op},
                        },
                    )
                ),
                encoding="utf-8",
            )
            (proj / "partners").mkdir(exist_ok=True)
            partner_cfg = {
                "partner_id": "partner-alpha",
                "display_name": "Alpha 合作方",
                "description": "仅开放 Alpha 所需的申报和详情接口。",
                "allowed_operations": ["POST /plan/submit", "GET /plan/detail"],
                "exclude_deprecated": True,
                "strip_version_tags": True,
                "strip_internal_notes": True,
                "tag_mapping": {"飞行计划/申报": "外部申报", "飞行计划/查询": "外部查询"},
                "servers": [{"url": "https://open.example.test", "description": "沙箱环境"}],
                "staging_url": "https://open-staging.example.test",
                "prod_url": "https://open.example.test",
            }
            (proj / "partners" / "partner-alpha.json").write_text(
                lc.dump_openapi_json(partner_cfg), encoding="utf-8"
            )

            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.local"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "main baseline"], check=True, capture_output=True)
            base_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

            # Feature branch: Round 1 changes /plan/submit (field enum + desc) and adds /plan/cancel
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/v1.1.0"], check=True, capture_output=True)
            r1_doc = lc.load_json_file(proj / "modules" / "plan" / "plan-ops.openapi.json")
            r1_submit = r1_doc["paths"]["/plan/submit"]["post"]
            r1_submit["tags"] = ["飞行计划/申报", "v1.1.0"]
            r1_submit["requestBody"]["content"]["application/json"]["schema"]["properties"]["mode"]["enum"] = [1, 2, 3]
            r1_submit["requestBody"]["content"]["application/json"]["schema"]["properties"]["mode"]["description"] = "申报模式（1常规 2加急 3补报）"
            r1_doc["paths"]["/plan/cancel"] = {"post": make_min_op("取消飞行计划", "飞行计划/申报", ["v1.1.0"])}
            (proj / "modules" / "plan" / "plan-ops.openapi.json").write_text(lc.dump_openapi_json(r1_doc), encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "round 1"], check=True, capture_output=True)
            round1_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

            # Feature branch: Round 2 modifies /plan/detail query param required + description + response ok msg explanation
            r2_doc = lc.load_json_file(proj / "modules" / "plan" / "plan-ops.openapi.json")
            r2_detail = r2_doc["paths"]["/plan/detail"]["get"]
            r2_detail["tags"] = ["飞行计划/查询", "v1.1.0"]
            r2_detail["parameters"][0]["required"] = True
            r2_detail["parameters"][0]["description"] = "飞行计划唯一编号"
            r2_detail["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]["properties"]["total"]["description"] = "匹配记录总条数（包含历史归档）"
            (proj / "modules" / "plan" / "plan-ops.openapi.json").write_text(lc.dump_openapi_json(r2_doc), encoding="utf-8")

            # 1) Verify export-agent-sync with --base main AND --since round1_sha
            sync_proc = run_tool(
                "openapi_lifecycle.py",
                "export-agent-sync",
                "--project-dir",
                str(proj),
                "--base",
                "main",
                "--since",
                round1_sha,
            )
            self.assertEqual(sync_proc.returncode, 0, sync_proc.stdout + sync_proc.stderr)
            sync_dir = proj / "exports" / "agent-sync" / "worktree"
            diff_vs_base = (sync_dir / "diff-vs-base.md").read_text(encoding="utf-8")
            # Must contain exact old -> new details!
            self.assertIn("enum: [1,2] -> [1,2,3]", diff_vs_base)
            self.assertIn("description: '申报模式枚举' -> '申报模式（1常规 2加急 3补报）'", diff_vs_base)
            self.assertIn("required: false -> true", diff_vs_base)
            self.assertIn("'匹配记录总条数' -> '匹配记录总条数（包含历史归档）'", diff_vs_base)
            self.assertIn("POST /plan/cancel", diff_vs_base)

            changed_slice = json.loads((sync_dir / "changed-ops.openapi.json").read_text(encoding="utf-8"))
            self.assertEqual(set(changed_slice["paths"]), {"/plan/submit", "/plan/detail", "/plan/cancel"})
            self.assertNotIn("/plan/internalSync", changed_slice["paths"])

            since_md = (sync_dir / "diff-since.md").read_text(encoding="utf-8")
            self.assertIn("GET /plan/detail", since_md)
            self.assertNotIn("POST /plan/cancel", since_md)
            since_slice = json.loads((sync_dir / "since-changed-ops.openapi.json").read_text(encoding="utf-8"))
            self.assertEqual(set(since_slice["paths"]), {"/plan/detail"})

            meta = json.loads((sync_dir / "sync-meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["base_commit"], base_sha)
            self.assertEqual(meta["since_commit"], round1_sha)
            self.assertEqual(meta["counts_since"]["modified"], 1)

            # 2) Verify declarative partner validation & sanitized export
            vp_ok = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj))
            self.assertEqual(vp_ok.returncode, 0, vp_ok.stdout + vp_ok.stderr)

            ep_all = run_tool("openapi_lifecycle.py", "export-partner", "--project-dir", str(proj), "--all")
            self.assertEqual(ep_all.returncode, 0, ep_all.stdout + ep_all.stderr)
            p_doc = json.loads((proj / "exports" / "partners" / "partner-alpha" / "partner-alpha-api.openapi.json").read_text(encoding="utf-8"))
            self.assertEqual(set(p_doc["paths"]), {"/plan/submit", "/plan/detail"})
            # Must NOT leak internal endpoint sharing /plan prefix, internal notes, or v1.x tags
            self.assertNotIn("/plan/internalSync", p_doc["paths"])
            sub_desc = p_doc["paths"]["/plan/submit"]["post"]["description"]
            self.assertNotIn("t_plan_secret", sub_desc)
            self.assertNotIn("x-internal-id", sub_desc)
            self.assertIn("40001", sub_desc)
            self.assertEqual(p_doc["paths"]["/plan/submit"]["post"]["tags"], ["外部申报"])
            self.assertEqual(p_doc["servers"][0]["url"], "https://open.example.test")

            # Broken partner whitelist must be caught by validate-project with PARTNER-001
            bad_partner = dict(partner_cfg, allowed_operations=["POST /plan/missing"])
            (proj / "partners" / "partner-broken.json").write_text(lc.dump_openapi_json(bad_partner), encoding="utf-8")
            vp_bad = run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj))
            self.assertEqual(vp_bad.returncode, 1)
            self.assertIn("PARTNER-001", vp_bad.stdout)
            (proj / "partners" / "partner-broken.json").unlink()

            # 3) Verify self-contained static docs HTML & portal generation (including </script> XSS protection)
            docs_dir = Path(tmp) / "public"
            ed_proc = run_tool(
                "openapi_lifecycle.py",
                "export-docs",
                "--project-dir",
                str(proj),
                "--ref-label",
                "feat/v1.1.0",
                "--out",
                str(docs_dir / "flight-portal" / "index.html"),
            )
            self.assertEqual(ed_proc.returncode, 0, ed_proc.stdout + ed_proc.stderr)
            html_out = (docs_dir / "flight-portal" / "index.html").read_text(encoding="utf-8")
            self.assertIn("Scalar.createApiReference", html_out)
            self.assertIn("__bootFallback", html_out)
            # Raw '</script>' inside embedded JSON must be escaped so HTML parser cannot prematurely close script tag
            self.assertNotIn("处理 </script>", html_out)
            self.assertIn("\\u003c/script>", html_out)

            # Copy full json + diff into public/flight-portal to verify portal indexing
            ef_pub = run_tool(
                "openapi_lifecycle.py",
                "export-full",
                "--project-dir",
                str(proj),
                "--out",
                str(docs_dir / "flight-portal" / "flight-portal-full.openapi.json"),
            )
            self.assertEqual(ef_pub.returncode, 0, ef_pub.stdout + ef_pub.stderr)
            (docs_dir / "flight-portal" / "diff-vs-base.md").write_text(diff_vs_base, encoding="utf-8")
            ep_portal = run_tool(
                "openapi_lifecycle.py",
                "export-docs-portal",
                "--docs-root",
                str(docs_dir),
                "--ref-label",
                "feat/v1.1.0",
            )
            self.assertEqual(ep_portal.returncode, 0, ep_portal.stdout + ep_portal.stderr)
            portal_html = (docs_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("飞行门户服务", portal_html)
            self.assertIn("flight-portal/index.html", portal_html)
            self.assertIn("flight-portal/flight-portal-full.openapi.json", portal_html)
            self.assertIn("flight-portal/diff-vs-base.md", portal_html)

            # 4) Verify sync-apifox (--skip-if-unconfigured, --dry-run, and live mock HTTP POST)
            skip_proc = run_tool("openapi_lifecycle.py", "sync-apifox", "--project-dir", str(proj), "--skip-if-unconfigured")
            self.assertEqual(skip_proc.returncode, 0, skip_proc.stdout + skip_proc.stderr)
            self.assertIn("[SKIP]", skip_proc.stdout)

            captured: list[dict[str, object]] = []

            class MockApifoxHandler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):  # noqa: N802
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    if self.headers.get("Authorization") == "Bearer bad-token":
                        self.send_response(401)
                        self.end_headers()
                        self.wfile.write(b'{"error":"unauthorized"}')
                        return
                    if self.headers.get("Authorization") == "Bearer fake-waf-201":
                        self.send_response(201)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    captured.append(
                        {
                            "path": self.path,
                            "auth": self.headers.get("Authorization"),
                            "ver": self.headers.get("X-Apifox-Api-Version"),
                            "ua": self.headers.get("User-Agent"),
                            "body": body,
                        }
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"success":true,"data":{"counters":{"endpointCreated":4}}}')

                def log_message(self, format, *args):  # noqa: A002
                    return

            server = http.server.HTTPServer(("127.0.0.1", 0), MockApifoxHandler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                port = server.server_address[1]
                dry_proc = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--apifox-project-id",
                    "98765",
                    "--folder-id",
                    "42",
                    "--api-base",
                    f"http://127.0.0.1:{port}",
                    "--dry-run",
                )
                self.assertEqual(dry_proc.returncode, 0, dry_proc.stdout + dry_proc.stderr)
                dry_json = json.loads(dry_proc.stdout)
                self.assertTrue(dry_json["dry_run"])
                self.assertEqual(dry_json["options"]["targetEndpointFolderId"], 42)
                self.assertEqual(captured, [])

                live_proc = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--apifox-project-id",
                    "98765",
                    "--folder-id",
                    "42",
                    "--api-base",
                    f"http://127.0.0.1:{port}",
                    env={"APIFOX_ACCESS_TOKEN": "tok-abc-123"},
                )
                self.assertEqual(live_proc.returncode, 0, live_proc.stdout + live_proc.stderr)
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0]["path"], "/v1/projects/98765/import-openapi?locale=zh-CN")
                self.assertEqual(captured[0]["auth"], "Bearer tok-abc-123")
                self.assertEqual(captured[0]["ver"], "2024-03-28")
                self.assertEqual(captured[0]["ua"], "apifox-sync-cli/1.0")
                sent_body = captured[0]["body"]
                assert isinstance(sent_body, dict)
                self.assertEqual(sent_body["options"]["endpointOverwriteBehavior"], "OVERWRITE_EXISTING")
                self.assertFalse(sent_body["options"]["deleteUnmatchedResources"])
                parsed_input = json.loads(sent_body["input"])
                self.assertEqual(len(parsed_input["paths"]), 4)

                waf_proc = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--apifox-project-id",
                    "98765",
                    "--api-base",
                    f"http://127.0.0.1:{port}",
                    env={"APIFOX_ACCESS_TOKEN": "fake-waf-201"},
                )
                self.assertEqual(waf_proc.returncode, 1)
                self.assertIn("空响应体", waf_proc.stdout)

                fail_proc = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--apifox-project-id",
                    "98765",
                    "--api-base",
                    f"http://127.0.0.1:{port}",
                    env={"APIFOX_ACCESS_TOKEN": "bad-token"},
                )
                self.assertEqual(fail_proc.returncode, 1)
                self.assertIn("401", fail_proc.stdout)

                # Branch targets mapping in project.json: unmapped feature branch skips; mapped branch sends targetBranchId
                pjson_data = lc.load_json_file(proj / "project.json")
                pjson_data["apifox"] = {
                    "project_id": "98765",
                    "api_base": f"http://127.0.0.1:{port}",
                    "branch_targets": {"feat/v1.1.0": {"target_branch_id": 778899}},
                }
                (proj / "project.json").write_text(lc.dump_openapi_json(pjson_data), encoding="utf-8")
                unmapped = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--git-branch",
                    "feat/other",
                    "--require-branch-target",
                )
                self.assertEqual(unmapped.returncode, 0, unmapped.stdout + unmapped.stderr)
                self.assertIn("[SKIP]", unmapped.stdout)
                mapped_dry = run_tool(
                    "openapi_lifecycle.py",
                    "sync-apifox",
                    "--project-dir",
                    str(proj),
                    "--git-branch",
                    "feat/v1.1.0",
                    "--require-branch-target",
                    "--dry-run",
                )
                self.assertEqual(mapped_dry.returncode, 0, mapped_dry.stdout + mapped_dry.stderr)
                self.assertEqual(json.loads(mapped_dry.stdout)["options"]["targetBranchId"], 778899)
            finally:
                server.shutdown()
                server.server_close()

    def test_apifox_status_maintainer_validation_profile_and_sanitization(self) -> None:
        base_doc = json.loads(GOOD_FIXTURE.read_text(encoding="utf-8"))
        first_path = next(iter(base_doc["paths"]))
        first_method = next(iter(base_doc["paths"][first_path]))

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Allowed 7 statuses pass; disallowed (e.g. designing/pending/tested) & mismatches fail OP-009; empty maintainer fails OP-010
            for st in ("developing", "integrating", "testing", "released", "exception"):
                d = copy.deepcopy(base_doc)
                d["paths"][first_path][first_method]["x-apifox-status"] = st
                d["paths"][first_path][first_method]["x-apifox-maintainer"] = "承泽"
                fp = Path(tmp) / f"valid-{st}.openapi.json"
                fp.write_text(lc.dump_openapi_json(d), encoding="utf-8")
                self.assertEqual(run_tool("validate_openapi.py", str(fp)).returncode, 0)

            for bad_st in ("designing", "pending", "tested", "unknown_state"):
                d = copy.deepcopy(base_doc)
                d["paths"][first_path][first_method]["x-apifox-status"] = bad_st
                fp = Path(tmp) / f"bad-{bad_st}.openapi.json"
                fp.write_text(lc.dump_openapi_json(d), encoding="utf-8")
                p = run_tool("validate_openapi.py", str(fp))
                self.assertEqual(p.returncode, 1)
                self.assertIn("OP-009", p.stdout)

            # deprecated: true vs released mismatch -> OP-009; deprecated: false vs obsolete -> OP-009
            dep_bad = copy.deepcopy(base_doc)
            dep_bad["paths"][first_path][first_method]["deprecated"] = True
            dep_bad["paths"][first_path][first_method]["description"] = "已废弃：改用新接口。"
            dep_bad["paths"][first_path][first_method]["x-apifox-status"] = "released"
            fp_dep_bad = Path(tmp) / "dep-bad.openapi.json"
            fp_dep_bad.write_text(lc.dump_openapi_json(dep_bad), encoding="utf-8")
            self.assertIn("OP-009", run_tool("validate_openapi.py", str(fp_dep_bad)).stdout)

            dep_ok = copy.deepcopy(dep_bad)
            dep_ok["paths"][first_path][first_method]["x-apifox-status"] = "obsolete"
            fp_dep_ok = Path(tmp) / "dep-ok.openapi.json"
            fp_dep_ok.write_text(lc.dump_openapi_json(dep_ok), encoding="utf-8")
            self.assertEqual(run_tool("validate_openapi.py", str(fp_dep_ok)).returncode, 0)

            act_bad = copy.deepcopy(base_doc)
            act_bad["paths"][first_path][first_method]["x-apifox-status"] = "obsolete"
            fp_act_bad = Path(tmp) / "act-bad.openapi.json"
            fp_act_bad.write_text(lc.dump_openapi_json(act_bad), encoding="utf-8")
            self.assertIn("OP-009", run_tool("validate_openapi.py", str(fp_act_bad)).stdout)

            maint_bad = copy.deepcopy(base_doc)
            maint_bad["paths"][first_path][first_method]["x-apifox-maintainer"] = "   "
            fp_maint_bad = Path(tmp) / "maint-bad.openapi.json"
            fp_maint_bad.write_text(lc.dump_openapi_json(maint_bad), encoding="utf-8")
            p_mb = run_tool("validate_openapi.py", str(fp_maint_bad))
            self.assertEqual(p_mb.returncode, 1)
            self.assertIn("OP-010", p_mb.stdout)

            # 2) Local profile lifecycle + upsert-op preservation + deprecate-op + release-batch + export-partner stripping
            prof_a = Path(tmp) / "profile-chengze.json"
            prof_b = Path(tmp) / "profile-xiaomi.json"
            req_fail = run_tool("openapi_lifecycle.py", "maintainer-profile", "--require", env={"WRITE_OPENAPI_PROFILE": str(prof_a)})
            self.assertEqual(req_fail.returncode, 1)
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "maintainer-profile", "--set", "承泽", "--require", env={"WRITE_OPENAPI_PROFILE": str(prof_a)}).returncode,
                0,
            )
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "maintainer-profile", "--set", "小米", "--require", env={"WRITE_OPENAPI_PROFILE": str(prof_b)}).returncode,
                0,
            )

            repo = Path(tmp) / "contracts"
            repo.mkdir()
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "init-project",
                    "--repo-root",
                    str(repo),
                    "--project-id",
                    "demo-app",
                    "--display-name",
                    "协作测试系统",
                ).returncode,
                0,
            )
            proj = repo / "projects" / "demo-app"

            # Add first op under 承泽 profile -> auto fills maintainer & developing
            op1 = make_min_op("查询空域", "空域模块")
            op1["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"id": {"type": "integer", "description": "编号", "example": 1}},
                            "required": ["id"],
                            "x-apifox-orders": ["id"],
                        },
                        "example": {"id": 1},
                    }
                },
            }
            f1 = Path(tmp) / "op1.json"
            f1.write_text(
                lc.dump_openapi_json({"target_file": "modules/airspace/airspace.openapi.json", "method": "post", "path": "/airspace/query", "operation": op1}),
                encoding="utf-8",
            )
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(f1),
                    "--batch",
                    "v1.6.3.2",
                    env={"WRITE_OPENAPI_PROFILE": str(prof_a)},
                ).returncode,
                0,
            )
            # Small edit by 小米 preserves original maintainer 承泽 and transitions status when requested
            ext1 = json.loads(run_tool("openapi_lifecycle.py", "extract-op", "--project-dir", str(proj), "--method", "POST", "--path", "/airspace/query").stdout)
            self.assertEqual(ext1["operation"]["x-apifox-maintainer"], "承泽")
            self.assertEqual(ext1["operation"]["x-apifox-status"], "developing")
            ext1["operation"].pop("x-apifox-maintainer", None)
            ext1["operation"].pop("x-apifox-status", None)
            f1_edit = Path(tmp) / "op1-edit.json"
            f1_edit.write_text(lc.dump_openapi_json(ext1), encoding="utf-8")
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "upsert-op",
                    "--project-dir",
                    str(proj),
                    "--op-file",
                    str(f1_edit),
                    "--status",
                    "integrating",
                    env={"WRITE_OPENAPI_PROFILE": str(prof_b)},
                ).returncode,
                0,
            )
            mod_doc = json.loads((proj / "modules" / "airspace" / "airspace.openapi.json").read_text(encoding="utf-8"))
            saved_op = mod_doc["paths"]["/airspace/query"]["post"]
            self.assertEqual(saved_op["x-apifox-maintainer"], "承泽")
            self.assertEqual(saved_op["x-apifox-status"], "integrating")

            # Export partner strips all x-apifox-* recursively!
            partner_cfg = {
                "partner_id": "acme",
                "display_name": "ACME",
                "allowed_operations": ["POST /airspace/query"],
            }
            (proj / "partners").mkdir(exist_ok=True)
            (proj / "partners" / "acme.json").write_text(lc.dump_openapi_json(partner_cfg), encoding="utf-8")
            self.assertEqual(run_tool("openapi_lifecycle.py", "export-partner", "--project-dir", str(proj), "--all").returncode, 0)
            partner_text = (proj / "exports" / "partners" / "acme" / "acme-api.openapi.json").read_text(encoding="utf-8")
            self.assertNotIn("x-apifox-", partner_text)
            self.assertNotIn("承泽", partner_text)

            # Export docs HTML includes Chinese status + maintainer
            html_out = Path(tmp) / "docs.html"
            self.assertEqual(run_tool("openapi_lifecycle.py", "export-docs", "--project-dir", str(proj), "--out", str(html_out)).returncode, 0)
            html_txt = html_out.read_text(encoding="utf-8")
            self.assertIn("联调中", html_txt)
            self.assertIn("承泽", html_txt)

            # release-batch promotes integrating -> released, deprecate-op keeps x-apifox-status valid
            self.assertEqual(
                run_tool("openapi_lifecycle.py", "release-batch", "--project-dir", str(proj), "--batch", "v1.6.3.2").returncode,
                0,
            )
            mod_after_rel = json.loads((proj / "modules" / "airspace" / "airspace.openapi.json").read_text(encoding="utf-8"))
            self.assertEqual(mod_after_rel["paths"]["/airspace/query"]["post"]["x-apifox-status"], "released")
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "deprecate-op",
                    "--project-dir",
                    str(proj),
                    "--method",
                    "POST",
                    "--path",
                    "/airspace/query",
                    "--reason",
                    "已替代",
                ).returncode,
                0,
            )
            self.assertEqual(run_tool("openapi_lifecycle.py", "validate-project", "--project-dir", str(proj)).returncode, 0)

    def test_backfill_meta_php_git_blame_majority_and_changed_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_repo = Path(tmp) / "php-src"
            ctrl_dir = src_repo / "app" / "Controller" / "Demo"
            ctrl_dir.mkdir(parents=True)
            subprocess.run(["git", "-C", str(src_repo), "init", "-b", "main"], check=True, capture_output=True)

            demo_php = ctrl_dir / "DemoController.php"
            # Initial commit by xiechenghua (writes index + dropLegacy)
            demo_php.write_text(
                "\n".join(
                    [
                        "<?php",
                        "#[Controller(prefix: '/demo')]",
                        "class DemoController {",
                        "    #[GetMapping(path: '')]",
                        "    public function index() {",
                        "        $a = 1;",
                        "        $b = 2;",
                        "        $c = 3;",
                        "        return [$a, $b, $c];",
                        "    }",
                        "    #[DeleteMapping]",
                        "    public function dropLegacy() {",
                        "        return true;",
                        "    }",
                        "}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(src_repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(src_repo), "-c", "user.name=xiechenghua", "-c", "user.email=chenghua.xie@ehang.com", "commit", "-m", "init"],
                check=True,
                capture_output=True,
            )

            # Second commit by Bob Wan rewriting dropLegacy (unmapped "other" author) and xiaomi adding multi-line PostMapping create
            demo_php.write_text(
                "\n".join(
                    [
                        "<?php",
                        "#[Controller(prefix: '/demo')]",
                        "class DemoController {",
                        "    #[GetMapping(path: '')]",
                        "    public function index() {",
                        "        $a = 1;",
                        "        $b = 2;",
                        "        $c = 3;",
                        "        return [$a, $b, $c];",
                        "    }",
                        "    #[PostMapping(",
                        "        path: 'create',",
                        "        options: []",
                        "    )]",
                        "    public function create() {",
                        "        $x = 10;",
                        "        $y = 20;",
                        "        return [$x, $y];",
                        "    }",
                        "    #[DeleteMapping]",
                        "    public function dropLegacy() {",
                        "        $deleted = true;",
                        "        return $deleted;",
                        "    }",
                        "}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(src_repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(src_repo), "-c", "user.name=xiaomi", "-c", "user.email=xiaoming.chen@ehang.com", "commit", "-m", "add create"],
                check=True,
                capture_output=True,
            )

            # Third commit by Bob Wan rewriting majority body lines of dropLegacy
            txt3 = demo_php.read_text(encoding="utf-8").replace(
                "        $deleted = true;\n        return $deleted;",
                "        $deleted = false;\n        $reason = 'old';\n        $audit = true;\n        return $deleted;",
            )
            demo_php.write_text(txt3, encoding="utf-8")
            subprocess.run(["git", "-C", str(src_repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(src_repo), "-c", "user.name=Bob Wan", "-c", "user.email=bob@ehang.com", "commit", "-m", "legacy drop"],
                check=True,
                capture_output=True,
            )

            # Contracts repo: main has GET /demo and DELETE /demo/dropLegacy (deprecated); feature branch updates GET /demo + adds POST /demo/create
            c_repo = Path(tmp) / "contracts"
            c_repo.mkdir()
            subprocess.run(["git", "-C", str(c_repo), "init", "-b", "main"], check=True, capture_output=True)
            run_tool("openapi_lifecycle.py", "init-project", "--repo-root", str(c_repo), "--project-id", "demo-app", "--display-name", "演示")
            proj = c_repo / "projects" / "demo-app"
            mod_file = proj / "modules" / "demo" / "demo.openapi.json"
            mod_file.parent.mkdir(parents=True)
            doc_main = lc.build_openapi_wrapper(
                {},
                "演示",
                "描述",
                "v1.0",
                {
                    "/demo": {"get": make_min_op("列表", "演示")},
                    "/demo/dropLegacy": {"delete": make_min_op("旧删除", "演示", deprecated=True, desc="已废弃：停止使用。")},
                },
            )
            mod_file.write_text(lc.dump_openapi_json(doc_main), encoding="utf-8")
            subprocess.run(["git", "-C", str(c_repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(c_repo), "-c", "user.name=tester", "-c", "user.email=t@e.com", "commit", "-m", "main"],
                check=True,
                capture_output=True,
            )

            amap = json.dumps({"xiechenghua": "承泽", "xiaomi": "小米"})
            bf_main = run_tool(
                "openapi_lifecycle.py",
                "backfill-meta",
                "--project-dir",
                str(proj),
                "--source-repo",
                str(src_repo),
                "--source-refs",
                "HEAD",
                "--author-map",
                amap,
                "--default-status",
                "released",
                "--deprecated-status",
                "obsolete",
                "--overwrite-status",
                "--overwrite-maintainer",
                "--json",
            )
            self.assertEqual(bf_main.returncode, 0, bf_main.stdout + bf_main.stderr)
            res_main = json.loads(bf_main.stdout)
            self.assertEqual(res_main["scanned_ops"], 2)
            saved_main = json.loads(mod_file.read_text(encoding="utf-8"))
            self.assertEqual(saved_main["paths"]["/demo"]["get"]["x-apifox-status"], "released")
            self.assertEqual(saved_main["paths"]["/demo"]["get"]["x-apifox-maintainer"], "承泽")
            self.assertEqual(saved_main["paths"]["/demo/dropLegacy"]["delete"]["x-apifox-status"], "obsolete")
            self.assertNotIn("x-apifox-maintainer", saved_main["paths"]["/demo/dropLegacy"]["delete"])

            subprocess.run(["git", "-C", str(c_repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(c_repo), "-c", "user.name=tester", "-c", "user.email=t@e.com", "commit", "-m", "main meta"],
                check=True,
                capture_output=True,
            )

            # Branch: modify GET /demo summary + add POST /demo/create, then backfill ONLY changed ops vs main -> integrating
            subprocess.run(["git", "-C", str(c_repo), "checkout", "-b", "feat/v2"], check=True, capture_output=True)
            doc_feat = json.loads(mod_file.read_text(encoding="utf-8"))
            doc_feat["paths"]["/demo"]["get"]["summary"] = "列表V2"
            doc_feat["paths"]["/demo/create"] = {"post": make_min_op("新增", "演示", ["v2"])}
            mod_file.write_text(lc.dump_openapi_json(doc_feat), encoding="utf-8")

            bf_feat = run_tool(
                "openapi_lifecycle.py",
                "backfill-meta",
                "--project-dir",
                str(proj),
                "--source-repo",
                str(src_repo),
                "--source-refs",
                "HEAD",
                "--author-map",
                amap,
                "--default-status",
                "integrating",
                "--only-changed-vs",
                "main",
                "--overwrite-status",
                "--overwrite-maintainer",
                "--json",
            )
            self.assertEqual(bf_feat.returncode, 0, bf_feat.stdout + bf_feat.stderr)
            res_feat = json.loads(bf_feat.stdout)
            self.assertEqual(res_feat["scanned_ops"], 2)
            saved_feat = json.loads(mod_file.read_text(encoding="utf-8"))
            self.assertEqual(saved_feat["paths"]["/demo"]["get"]["x-apifox-status"], "integrating")
            self.assertEqual(saved_feat["paths"]["/demo"]["get"]["x-apifox-maintainer"], "承泽")
            self.assertEqual(saved_feat["paths"]["/demo/create"]["post"]["x-apifox-status"], "integrating")
            self.assertEqual(saved_feat["paths"]["/demo/create"]["post"]["x-apifox-maintainer"], "小米")
            self.assertEqual(saved_feat["paths"]["/demo/dropLegacy"]["delete"]["x-apifox-status"], "obsolete")

    def test_enum_and_description_contract_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 1) ENUM-001 (error): bad example / bool-vs-int mismatch; nullable null example passes
            bad_enum_op = make_min_op(
                "枚举校验失败样例",
                "巡检管理",
                desc=(
                    "### 业务说明\n枚举测试。\n\n"
                    "### 使用场景与调用时机\n页面加载时调用。\n\n"
                    "### 前置依赖\n- 无\n\n"
                    "### 参数校验与异常分支\n- 校验失败返回提示。"
                ),
            )
            bad_enum_op["parameters"] = [
                {
                    "name": "status",
                    "in": "query",
                    "description": "启用状态：0-停用，1-启用",
                    "required": False,
                    "example": True,  # bool True must NOT match int 1!
                    "schema": {"type": "integer", "enum": [0, 1]},
                },
                {
                    "name": "mode",
                    "in": "query",
                    "description": "mode 参数",  # generic only -> PARAM-006 hint
                    "required": False,
                    "example": "fast",
                    "schema": {"type": "string"},
                },
            ]
            bad_enum_op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "state": {
                                    "type": "string",
                                    "description": "任务状态：active-启用（仅说明 active）",  # missing inactive -> ENUM-002
                                    "enum": ["active", "inactive"],
                                    "example": "unknown",  # ENUM-001
                                },
                                "title": {
                                    "type": "string",
                                    "description": "title 字段",  # generic only -> REQ-023 hint
                                    "example": "t1",
                                },
                            },
                            "required": ["state", "title"],
                        },
                        "example": {"state": "unknown", "title": "t1"},
                    }
                },
            }
            bad_enum_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"] = {
                "type": "object",
                "description": "响应业务结果对象",
                "properties": {
                    "block_code": {
                        "type": ["string", "null"],
                        "description": "阻断码：drone_required-未选机（未覆盖另一个枚举）",
                        "enum": ["drone_required", "drone_occupied"],
                        "example": "old_code",  # ENUM-001
                    },
                    "kind": {
                        "type": "integer",
                        "description": "类型说明：10-特殊，-1-历史",  # 10/-1 must NOT match enum 1!
                        "enum": [1, 10, -1],
                        "example": 1,
                    },
                    "nullable_flag": {
                        "type": ["integer", "null"],
                        "description": "可空标志：0-否，1-是",
                        "enum": [0, 1],
                        "example": None,
                    },
                },
                "required": ["block_code", "kind", "nullable_flag"],
            }
            p_bad = tmp_dir / "enum-bad.openapi.json"
            p_bad.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "EnumBad", "Desc", "1.0.0", {"/inspection/createOptions": {"post": bad_enum_op}})
                ),
                encoding="utf-8",
            )
            pr_struct = run_tool("validate_openapi.py", "--json", str(p_bad))
            self.assertEqual(pr_struct.returncode, 0, pr_struct.stdout + pr_struct.stderr)
            struct_issues = json.loads(pr_struct.stdout)["files"][0]["issues"]
            self.assertTrue(any(i["code"] == "DESC-001" and i["severity"] == "hint" for i in struct_issues))

            pr_req = run_tool("validate_openapi_request_contract.py", "--json", str(p_bad))
            self.assertEqual(pr_req.returncode, 1)
            req_issues = json.loads(pr_req.stdout)["files"][0]["issues"]
            self.assertEqual(len([i for i in req_issues if i["code"] == "ENUM-001" and i["severity"] == "error"]), 2)
            self.assertTrue(any(i["code"] == "ENUM-002" and i["severity"] == "hint" and "inactive" in i["message"] for i in req_issues))
            self.assertTrue(any(i["code"] == "PARAM-006" and i["severity"] == "hint" for i in req_issues))
            self.assertTrue(any(i["code"] == "REQ-023" and i["severity"] == "hint" for i in req_issues))

            pr_resp = run_tool("validate_openapi_response_contract.py", "--json", str(p_bad))
            self.assertEqual(pr_resp.returncode, 1)
            resp_issues = json.loads(pr_resp.stdout)["files"][0]["issues"]
            enum1_resp = [i for i in resp_issues if i["code"] == "ENUM-001" and i["severity"] == "error"]
            self.assertEqual(len(enum1_resp), 1)
            self.assertIn("block_code", enum1_resp[0]["message"])
            # nullable_flag with example: None must NOT trigger ENUM-001
            self.assertFalse(any("nullable_flag" in i["message"] for i in enum1_resp))
            # kind must report missing explanation for 1 (not fooled by 10 or -1)
            self.assertTrue(any(i["code"] == "ENUM-002" and "kind" in i["message"] and "1" in i["message"] for i in resp_issues))

            # 2) Clean precheck operation with full four-section description + complete enum descriptions -> 0 errors & 0 hints
            good_op = make_min_op(
                "检查单新建预检",
                "巡检管理",
                desc=(
                    "### 业务说明\n"
                    "检查单新建前的一次性预检；不负责航空器列表下拉（请调 /drone/index）。\n\n"
                    "### 使用场景与调用时机\n"
                    "模块列表页自主入口或航班详情页放行前入口点新建时调用；每次切换 SN 或类型必重调。\n\n"
                    "### 前置依赖\n- 无\n\n"
                    "### 参数校验与异常分支\n"
                    "- HTTP 200 业务软阻断：can_create=false 时按 block_code 提示阻断原因，不作请求错误。"
                ),
            )
            good_op["parameters"] = [
                {
                    "name": "status",
                    "in": "query",
                    "description": "启用状态：0-停用，1-启用",
                    "required": False,
                    "example": 1,
                    "schema": {"type": "integer", "enum": [0, 1]},
                }
            ]
            good_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"] = {
                "type": "object",
                "description": "预检返回状态与阻断结果",
                "properties": {
                    "can_create": {"type": "boolean", "description": "是否允许创建", "example": True},
                    "block_code": {
                        "type": ["string", "null"],
                        "description": "阻断标识：drone_required-未选航空器，drone_occupied-航空器被占用",
                        "enum": ["drone_required", "drone_occupied"],
                        "example": "drone_required",
                    },
                },
                "required": ["can_create", "block_code"],
            }
            p_good = tmp_dir / "enum-good.openapi.json"
            p_good.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "EnumGood", "Desc", "1.0.0", {"/inspection/createOptions": {"get": good_op}})
                ),
                encoding="utf-8",
            )
            for script in ("validate_openapi.py", "validate_openapi_request_contract.py", "validate_openapi_response_contract.py"):
                res_p = run_tool(script, "--json", str(p_good))
                self.assertEqual(res_p.returncode, 0, res_p.stdout + res_p.stderr)
                parsed = json.loads(res_p.stdout)
                self.assertEqual(parsed["files"][0]["issues"], [], f"{script} unexpected issues: {parsed}")

    def test_agent_sync_extracts_usage_guidance_and_soft_block_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "contracts"
            self.assertEqual(
                run_tool(
                    "openapi_lifecycle.py",
                    "init-project",
                    "--repo-root",
                    str(repo),
                    "--project-id",
                    "ops-portal",
                    "--display-name",
                    "运营管控",
                    "--latest-version",
                    "v1.0.0",
                ).returncode,
                0,
            )
            proj = repo / "projects" / "ops-portal"
            mod_file = proj / "modules" / "drone" / "precheck.openapi.json"
            mod_file.parent.mkdir(parents=True, exist_ok=True)

            base_precheck = make_min_op(
                "新建预检",
                "检查单管理",
                ["v1.0.0"],
                desc="### 业务说明\n旧版预检说明。\n\n### 前置依赖\n- 无\n\n### 参数校验与异常分支\n- 参数错误返回 422。",
            )
            base_precheck["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"] = {
                "type": "object",
                "description": "预检输出对象",
                "properties": {
                    "can_create": {"type": "boolean", "description": "是否可新建", "example": True},
                    "block_code": {
                        "type": ["string", "null"],
                        "description": "阻断码：drone_required-未选机",
                        "enum": ["drone_required"],
                        "example": "drone_required",
                    },
                },
                "required": ["can_create", "block_code"],
            }
            mod_file.write_text(
                lc.dump_openapi_json(
                    lc.build_openapi_wrapper({}, "检查单", "预检", "v1.0.0", {"/drone/createOptions": {"get": base_precheck}})
                ),
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.local"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "main baseline"], check=True, capture_output=True)

            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/v1.1.0"], check=True, capture_output=True)
            doc = lc.load_json_file(mod_file)
            mod_op = doc["paths"]["/drone/createOptions"]["get"]
            mod_op["description"] = (
                "### 业务说明\n点新建前预检；不负责航空器下拉数据源。\n\n"
                "### 使用场景与调用时机\n检查单列表页自主入口或航班详情页放行前入口点新建时调用；每次切换 SN 必须重调。\n\n"
                "### 前置依赖\n- 自主入口须先调 /drone/index 选 SN。\n\n"
                "### 参数校验与异常分支\n- HTTP 200 软阻断：can_create=false 时按 block_code 引导用户处理。"
            )
            mod_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]["properties"]["block_code"]["enum"] = [
                "drone_required",
                "drone_occupied",
            ]
            mod_op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]["properties"]["block_code"]["description"] = (
                "阻断码：drone_required-未选机，drone_occupied-被他班占用"
            )
            new_op = make_min_op(
                "获取检查单模板",
                "检查单管理",
                ["v1.1.0"],
                desc=(
                    "### 业务说明\n拉取检查单模板。\n\n"
                    "### 使用场景与调用时机\n预检通过后打开填报页时调用。\n\n"
                    "### 前置依赖\n- 先调 /drone/createOptions 确认可建类型。\n\n"
                    "### 参数校验与异常分支\n- 机型无模板返回提示。"
                ),
            )
            doc["paths"]["/drone/template"] = {"get": new_op}
            mod_file.write_text(lc.dump_openapi_json(doc), encoding="utf-8")

            sync_proc = run_tool("openapi_lifecycle.py", "export-agent-sync", "--project-dir", str(proj), "--base", "main")
            self.assertEqual(sync_proc.returncode, 0, sync_proc.stdout + sync_proc.stderr)
            sync_dir = proj / "exports" / "agent-sync" / "worktree"
            diff_md = (sync_dir / "diff-vs-base.md").read_text(encoding="utf-8")
            diff_json = json.loads((sync_dir / "diff.json").read_text(encoding="utf-8"))

            self.assertIn("使用场景与调用时机", diff_md)
            self.assertIn("预检通过后打开填报页时调用", diff_md)
            self.assertIn("最新使用场景与调用时机（供联调对照）", diff_md)
            self.assertIn("检查单列表页自主入口或航班详情页放行前入口点新建时调用", diff_md)
            self.assertIn("不负责航空器下拉数据源", diff_md)
            self.assertIn("最新软阻断/关键枚举摘要", diff_md)
            self.assertIn("block_code", diff_md)
            self.assertIn("联调消费与关联文档同步提醒", diff_md)

            self.assertIn("consumer_guidance", diff_json["added"][0])
            self.assertIn("consumer_guidance", diff_json["modified"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)

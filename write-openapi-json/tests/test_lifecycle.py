#!/usr/bin/env python3
"""生命周期与原子工具（openapi_lifecycle.py）及新校验规则的端到端测试。"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SCRIPTS = SKILL_DIR / "scripts"
GOOD_FIXTURE = TESTS_DIR / "fixtures" / "response-contract-good.openapi.json"
BAD_FIXTURE = TESTS_DIR / "fixtures" / "response-contract-bad.openapi.json"

sys.path.insert(0, str(SCRIPTS))
import openapi_lifecycle as lc  # noqa: E402


def run_tool(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        capture_output=True,
        text=True,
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

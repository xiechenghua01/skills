---
name: write-openapi-json
display_name_zh: 编写接口契约
display_name_en: Write OpenAPI JSON
description: "按指定范围从真实代码生成、修订、审阅与治理可导入 Apifox 的 OpenAPI 3.1 JSON：全内联不写 $ref、只写 200 响应并提取校验异常与前置依赖；支持单接口原子读写、96 KiB 语义拆分守恒、大版本累积 tags、精确前后语义 Diff、前端 Agent 联调切片、静态网页文档、声明式脱敏外部包与 Apifox 自动同步。"
description_en: "Generate, revise, review, and govern Apifox-importable OpenAPI 3.1 JSON from real code: inline schemas with no $ref, 200 responses only, Chinese field descriptions and examples, plus validation error and prerequisite notes. Supports atomic single-operation edits, semantic splitting, cumulative release tags, field-level semantic diffs, frontend Agent sync bundles, standalone static HTML docs, sanitized partner bundles, and Apifox API sync."
version: v20261214
---

# 编写接口契约

按用户指定范围，把代码的真实行为写成可导入 Apifox 的 OpenAPI 3.1 JSON，并在独立契约仓体系下实现长期维护、跨版本语义比对与多角色交付。**技术行为以代码为准，不以旧文档或印象为准；但前端 UI 入口与疑似防御/历史分支不可仅凭后端参数名反推，须核对最新产品口径或向用户确认。**

## 任务路由

| 用户要什么 | 走哪条链 | 读 |
|---|---|---|
| 新建契约文件、补一批接口、按代码整理接口文档 | 生成 | [generate.md](generate.md) |
| 改已有契约字段/说明/schema/路径、查缺补漏、标废弃、拆分迁移 | 编辑 | [edit.md](edit.md) |
| 只审阅、先出问题清单、别动文件 | 编辑 · 诊断 | [edit.md](edit.md) |
| 存量接管、大版本打包、全量/静态页导出、前端 Agent 联调切片、语义对比、脱敏外部包、Apifox 同步、责任人档案与源码回填 | 生命周期治理 | [references/repo-layout.md](references/repo-layout.md) + `scripts/openapi_lifecycle.py`（含 `init-project` / `ingest-check` / `validate-project` / `maintainer-profile` / `backfill-meta` / `export-full` / `export-agent-sync` / `export-docs` / `export-partner` / `sync-apifox`） |
| 判断不出 | 先问一句：新建，还是在已有契约上修订/发版 | — |

## 硬约束

唯一真相源是 [references/format-guide.md](references/format-guide.md)；仓库与版本治理见 [references/repo-layout.md](references/repo-layout.md)；踩过的坑见 [references/pitfalls.md](references/pitfalls.md)。核心铁律：

1. **全内联与单 `200` 响应**：只写 `200` 响应；不写 `components`、`$ref`、`security`、鉴权头；字段全部内联，不抽公共模型。
2. **字段可用性 + 前端接入与测试双视角**：每个字段有中文 `description` 与单值 `example`（有限可穷举的业务码/状态/类型字段须写入 schema `enum` 并配完整中文含义，`ENUM-001` / `ENUM-002`）；`operation.description` 按固定 Markdown 小节组织（`### 业务说明` / `### 使用场景与调用时机` / `### 前置依赖` / `### 参数校验与异常分支`），其中 `### 使用场景与调用时机` 按接口复杂度分层（普通单入口接口 1-2 句说明入口与时机；多入口、预检/配置类、含条件参数组合或软阻断字段的接口须写明「入口 × 传参矩阵」「重调纪律」「不负责什么/关联数据源接口」，`DESC-001`），`### 参数校验与异常分支` 同时写清校验/服务异常与 HTTP 200 业务软阻断（如 `can_create=false` + `block_code`）前端处理方式。
3. **示例与媒体类型真实性**：完整请求示例在媒体类型级 `example`；媒体类型（`application/json`、`multipart/form-data`、`application/x-www-form-urlencoded`）按代码真实读取方式判定，不补 JSON 镜像；不混入服务端调外部系统的出站 HTTP 请求。
4. **单接口原子读写优先**：面对已有大文件（或维护源模块）时，优先用 `scripts/openapi_lifecycle.py` 的 `index` → `extract-op` → `upsert-op` / `deprecate-op` 做小窗口原子编辑，不直接裸手改写几百 KiB 全文。
5. **稳定控制器归属与版本标签纪律**：物理模块目录与 `tags[0]` 永远对齐**稳定控制器/业务资源域**（同控制器可按子能力细分文件与二级 `tags[0]`），**严禁以需求名或版本批次名建顶层模块目录或覆盖老接口 `tags[0]`**（`validate-project`/`audit` 触发 `[CTRL-001]` 硬拦截）；大版本仅在 `tags` 末尾追加版本 tag，日常查缺补漏不加版本 tag（仅写清 commit）；历史误打标签使用 `retag-batch` 守恒纠偏。
6. **废弃先标 `deprecated: true`**：不直接静默物理删除已发布接口；须先 `deprecate-op` 并补充 `### 废弃说明`，经人工确认老客户端下线后再用 `remove-op` 移除并记入清单。
7. **多人协作状态与个人默认责任人（`x-apifox-status` / `x-apifox-maintainer`）**：
   - **首次写契约必查本机责任人默认值**：写/改契约前先运行 `scripts/openapi_lifecycle.py maintainer-profile --require`；若本机尚未持久化默认 `x-apifox-maintainer`（存于 `~/.config/write-openapi-json/profile.json`，不进技能目录或 Git 仓），**立即停下来让用户填写其 Apifox 成员昵称并 `--set` 持久化**，后续自动复用；修订已有接口时保留原接口已有 `x-apifox-maintainer`（避免协作者误抢原作者）。
   - **生命周期状态白名单（`OP-009`）**：`x-apifox-status` 仅允许 `developing`、`integrating`、`testing`、`released`、`deprecated`、`exception`、`obsolete` 7 个枚举，并与 `deprecated` 布尔值一致；对外 `export-partner` 脱敏包自动剥离全部 `x-apifox-*`。

## 门禁摘要

| 链 | 进下一步之前必须有 |
|---|---|
| 生成 | 范围清单已锁定（先查全局 `index` 防重复/防跨目录拆控制器 + 剔除出站调用）→ 按项目技术栈追到响应构造与异常分支（区分代码行为与 UI 入口）→ 建三清单（字段键名 + 业务码枚举全集 + 条件赋值与早退分支）并写完对账 → 三脚本（或 `validate-project`）无未豁免错误 |
| 编辑 / 治理 | 改前基线已记录（`audit`/`index`，接管前跑 `ingest-check`）→ 单接口问题修订须整接口校准、核心 Service 变更联动盘点同控制器关联接口 → 原子写回（默认锁定原文件与 `tags[0]`）→ `compare-issues` 无净新增错误、无 `[CTRL-001]` 分裂 → 拆分/纠偏 100% 守恒 |
| 交付 | 正式发版跑 `release-batch` 转 `released`；面向人浏览用 `export-docs`（静态网页）与 `main` `sync-apifox`；面向前端 Agent 联调导 `export-agent-sync`（精确前后 Diff + 使用场景/软阻断摘要 + 关联历史文档同步提醒 + 几十 KB 变动切片）；外部对接用 `partners/*.json` 显式白名单脱敏导出；并派生项目 `README.md` |

## 不可退让的红线

1. **不确定就问**：代码与需求冲突、动态字段无法确认、或**疑似防御/历史分支是否对应前端 UI 入口**无法确认时，指出差异并询问，不猜字段、不猜状态、不凭后端参数名编造前端入口。
2. **校验不过不许改契约迎合脚本，也不许滥用 `--skip-validate`**：先分清是契约写错，还是接口属合理特例（如业务实体 `app_id`/`app_key`、三方回调签名）；确认属合法特例则在 `project.json` 的 `validation_exceptions` 逐条登记规则码与原因，禁止盲目全关校验。
3. **契约仓单向真相源与 Git 红线**：不在 Apifox 网页端反向手改字段定义；未获明确指令不自动 `commit`/`push`/建仓；严禁将业务契约存入公开技能仓库。
4. **没实际导入过 Apifox，就不说「导入成功」**。

## 不适用

接口实现、鉴权方案、Mock 数据、压测脚本、SDK 生成——不归本技能。

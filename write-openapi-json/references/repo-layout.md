# 独立契约仓库布局、分支与多角色交付规范

本文件定义多项目接口契约的长期组织、版本控制与交付机制。配套命令行工具见 `scripts/openapi_lifecycle.py`。

---

## 一、仓库拓扑与目录布局

采用**统一规范、弹性建仓**：常规内部项目集中在同一独立契约仓库的不同项目目录下；有高保密或权限隔离要求时，复用完全相同的项目目录结构单独建仓。**严禁将业务项目契约放入公开或可分发的技能仓库。**

```text
<独立契约仓库>/
├── README.md                                  # 跨项目总索引
└── projects/
    └── <project_id>/                          # 如 uav-operations-control-system
        ├── README.md                          # 【工具自动派生】人类可读的项目入口目录
        ├── project.json                       # 项目元信息（技术栈、代码源、base_tag、apifox、外部底座配置）
        ├── modules/                           # 【唯一可编辑维护源】按业务模块稳定归属，不按批次建目录
        │   └── <module>/
        │       └── <semantic-name>.openapi.json
        ├── partners/                          # 【可选声明式开放清单】按合作方配置显式白名单与脱敏策略
        │   └── <partner_id>.json
        ├── batches/
        │   └── <major_version>/
        │       └── manifest.json              # 该大版本的 base_tag、代码 commit 及增/改/废弃/下线清单
        └── exports/                           # 【工具派生/忽略提交】不参与维护源重复路径检查
            ├── batches/<major_version>/<project_id>-batch-changes.openapi.json
            ├── full/<version>/<project_id>-full.openapi.json
            ├── docs/<version>/index.html
            ├── agent-sync/<ref>/diff-vs-base.md + diff.json + changed-ops.openapi.json + sync-meta.json
            └── partners/<partner_name>/<partner_name>-api.openapi.json + INTEGRATION.md
```

### `project.json` 与 `partners/<partner_id>.json` 建议字段

```json
{
  "project_id": "uav-operations-control-system",
  "display_name": "无人机运行控制系统",
  "stack": "php-hyperf",
  "source_repo": "git@...:uav-operations-control-system.git",
  "latest_version": "v1.6.3.2",
  "base_tag": "uav-operations-control-system/v1.6.3.1",
  "author_map": {
    "xiechenghua": "承泽"
  },
  "apifox": {
    "project_id": "填写 Apifox 项目数字 ID（可留空由 CI 变量覆盖）",
    "api_base": "https://api.apifox.com",
    "target_endpoint_folder_id": 0,
    "endpoint_overwrite_behavior": "OVERWRITE_EXISTING",
    "update_folder_of_changed_endpoint": true,
    "delete_unmatched_resources": false,
    "branch_targets": {
      "feat/demo-sys/v1.1.0": { "target_branch_id": 123456 }
    }
  },
  "validation_exceptions": [
    {
      "method": "*",
      "path": "/syncConfig/*",
      "codes": ["AUTH-002"],
      "reason": "配置管理实体本身持久化和校验第三方平台 app_id / app_key，非网关公共鉴权"
    },
    {
      "method": "POST",
      "path": "/callback",
      "codes": ["AUTH-001", "AUTH-002"],
      "reason": "第三方回调协议固定携带 signature 头与 appID 请求字段"
    }
  ],
  "partner_defaults": {
    "staging_url": "https://staging-api.example.com",
    "prod_url": "https://api.example.com",
    "auth_scheme": "Bearer JWT + 网关签名校验（不写入单接口契约）",
    "headers": ["Authorization: Bearer <token>"],
    "response_envelope": "统一 HTTP 200 JSON：{code, trace_id, message, data}"
  }
}
```

---

## 二、控制器域归属、防碎片与大版本标签纪律

1. **按稳定控制器/资源域组织目录，禁止按迭代需求建源目录**：
   - **纵向稳定归属 vs 横向需求切片**：`modules/<domain>/` 与 Apifox `tags[0]` 只反映接口的稳定控制器/业务资源归属（如 `modules/user/` 下可按子能力细分账户、运营点、飞行经历、飞行资质、资质审核，二级目录使用 `用户模块/账户模块`、`用户模块/飞行资质审核`）；某次大版本的项目需求名称（如「监管审查」「节点控制」）只是横向迭代切片，**不得用来创建跨控制器的源目录或覆盖既有接口的 `tags[0]`**。
   - **同控制器聚集硬校验（`CTRL-001`）**：`validate-project` 与 `audit` 会扫描全库 URL 一级前缀（自动跳过可选的 `api` / `vN` 前缀）；若同一控制器前缀（如 `/user`、`/flightPlan`）散落在 2 个及以上顶层 `modules/` 目录且未在 `project.json` 的 `validation_exceptions` 显式登记 `CTRL-001` 例外，直接判定为校验 `error` 并阻断通过。
   - **已有接口修订锁定原归属**：使用 `upsert-op` 更新已存在接口时，脚本默认原位写回原文件并**锁定原有 `tags[0]`**（仅并集追加版本 tags），忽略外部带入的冲突需求目录名（除非人工显式传入 `--retag-primary`）。
2. **初始化与存量导出预检**：
   - 新建项目优先运行 `openapi_lifecycle.py init-project` 初始化脚手架；
   - 接管多份历史 Apifox JSON 时，运行 `ingest-check [--project-dir <项目目录>]` 扫描跨导出与存量项目的重叠路径、`tags[0]` 主目录冲突、同控制器跨顶层分组分裂、抓包残留头（`cookie`、`idsrv.session`）、非 `200` 响应与疑似出站外调候选，遵循**“原归属与原 `tags[0]` 优先 + 并集保留历史版本 tags”**原则分诊入仓。
3. **轻量分支隔离与发版定版**：
   - `main`：保存已确认/已发布的稳定基线。
   - 需求分支（如 `feat/<project_id>/<version>`）：大版本开发期间在分支上修订并生成联调变更单；上线定版并经 `release-batch` 将清单由 `draft` 转为 `released`、推进 `project.json` 后合入 `main`，再按工具提示打项目级 Git tag（如 `<project_id>/v1.6.3.2`）冻结快照。
   - 历史版本标签误标时，使用 `retag-batch --from <旧标签> --to <新标签>` 做守恒替换，禁止手工批量正则替换破坏业务 `tags[0]`。
4. **大版本打 tag，日常补漏不打 tag**：
   - **正式大版本**：传入 `--batch <version>`，操作级 `tags` 保留旧版本标签并幂等追加新版本标签（**业务目录标签死守 `tags[0]`**），模块 `info.version` 同步更新为 `<version>`，并记录到 `batches/<version>/manifest.json`。前端/QA 按版本排查改动时，统一在 Apifox 按版本标签（如 `v1.6.3.2`）筛选，或查阅 `export-batch` 单份变更包与 `semantic-diff` 报告，**不以改动 `tags[0]` 为代价**。
   - **日常查缺补漏**：补充遗漏字段、更正类型、完善测试异常说明时，**不传 `--batch`、不加版本标签、不改 `info.version`**，只需在 `git commit` 说明中写清改动接口与内容。
5. **合法校验例外白名单**：
   - 遇到业务实体自带 `app_id`/`app_key`、三方回调签名头、二进制流下载等真实特例，在 `project.json` 的 `validation_exceptions` 按 `(method, path, codes, reason)` 显式登记，再运行 `validate-project` / `upsert-op` / `export-batch`，禁止滥用 `--skip-validate` 关闭全量检查。
6. **跨版本语义对比**：
   - `semantic-diff` 从两个 Git tag（或基线 tag ↔ 当前工作区）加载全量 `modules/`，按 `METHOD + 原始路径` 重建跨文件索引，**完全免疫文件拆分或模块搬迁**，精准输出字段与标签级变更报告（区分 `[仅标签/说明]` 与实体字段变更）。
7. **废弃与物理下线生命周期**：
   - 先使用 `deprecate-op` 标记 `"deprecated": true` 并在 `description` 写明替代接口；
   - 每次大版本通过 `semantic-diff` / `gen-readme` 汇总提醒仍在废弃期的接口，经**人工确认老客户端已全部下线**后，再使用 `remove-op` 执行安全物理移除并记入清单 `removed`；最后用 `gen-readme --repo-root` 同步刷新项目与根索引。

---

## 三、多角色三通道消费与 CI 集成规范

- **后端 / Agent**：优先使用 `openapi_lifecycle.py` 的 `maintainer-profile --require` → `index` → `extract-op` → `upsert-op` / `deprecate-op` 原子工具链编辑单个接口；个人默认 `x-apifox-maintainer` 存于本机 `~/.config/write-openapi-json/profile.json`，存量老接口可用 `backfill-meta` 按源码控制器 `git blame` 多数行归属自动补齐；超限时运行 `split` 按业务语义与体积门禁拆分，并严格验证内容守恒。
- **通道一 · 给人直观查看全量（UI）**：
  - 全分支：CI 先过 `validate-project --strict-exceptions`，再运行 `export-full` 与 `export-docs`（自包含单页 `index.html`，内嵌 OpenAPI JSON 且内置 Scalar + 零外网依赖 DOM 回退查看器，可随 `export-docs-portal` 汇总页通过 GitLab Artifacts/Pages 仅向有仓权限的登录成员开放）。
  - 主干 `main` / 发版 Tag：CI 通过 `sync-apifox`（调用 Apifox Open API，Token 放 CI 变量 `APIFOX_ACCESS_TOKEN`）自动同步全量包到 Apifox 根目录，开发分支禁止覆盖共用 Apifox 主目录。
- **通道二 · 给前端 AI Agent 边开发边联调**：
  - 每次分支推送，CI 运行 `export-agent-sync --project-dir <项目> [--base main]` 自动产出 `diff-vs-base.md`（字段级旧→新精确对照，并自动为新增及描述/软阻断/枚举发生变更的接口摘录「使用场景与调用时机」与软阻断摘要，文末附关联历史文档同步提醒）、`diff.json`、`changed-ops.openapi.json`（仅变动接口的几十 KB 切片）与 `sync-meta.json`；
  - **混合双基线与单一真相源闭环**：前端工程可用 `.contract-sync.json` 记录上次对账 `last_commit`，后端再次推提交时调用 `export-agent-sync --since <last_commit>` 实时只提取本轮净增量，无需每次重读几 MB 全量 JSON，也逐步替代源码仓内单独手写的长篇接口变更通知。
- **通道三 · 第三方开放子集**：
  - 在 `partners/<partner_id>.json` 声明 `allowed_operations`（显式 `METHOD /path` 白名单，默认拒绝）、`servers`、`tag_mapping`、`strip_version_tags` 与 `strip_internal_notes`（在契约描述中用 `<!-- internal:start/end -->` 或 `### 内部备注` / `## 内部说明` 隔离内部信息）；
  - 开发分支由 `validate-project`（规则码 `PARTNER-001`）核验白名单路径有效性但不外发，合入 `main` 或打 Tag 时运行 `export-partner --all` 统一脱敏产出独立 `<partner>-api.openapi.json` + `INTEGRATION.md`。
- **测试（QA）**：阅读 Apifox 或静态网页文档内渲染的结构化 Markdown 小节（`业务说明` / `前置依赖` / `参数校验与异常分支`）以及项目 `README.md`。
- **CI 自包含推荐**：把 `scripts/` 下的纯 Python 标准库脚本锁定版本同步一份到契约仓（如 `tools/openapi/`），并将 `projects/*/exports/` 加入 `.gitignore`，不把 3+ MiB 合并产物回写进 Git 分支。

### Apifox 导入硬性纪律（已实测验证）

1. **单向真相源**：契约仓是字段、类型与中文说明的唯一编辑源；Apifox 仅用于查阅、Mock 与接口测试，不在 Apifox 界面反向手改字段定义。
2. **选对目标目录**：因 `tags[0]` 已自带业务文件夹层级（如 `监管审定/飞行计划`），导入批次文件时必须选定当前模块的**`根目录`**（不能选子文件夹，否则新增接口会被双层嵌套）。
3. **稳定模块名与安全清理**：保持导出文件的 `info.title` 为稳定项目/模块名；导入部分批次合并包时，**严禁启用“删除未包含资源”清理选项**，避免误删未变动的其他模块接口。
4. **默认覆盖同步文案**：默认导入（覆盖）可同步刷新修改后的参数描述、新增枚举和新增响应字段，并保留同路径多 HTTP 方法合并结果。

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
        ├── project.json                       # 项目元信息（技术栈、代码源、base_tag、外部底座配置）
        ├── modules/                           # 【唯一可编辑维护源】按业务模块稳定归属，不按批次建目录
        │   └── <module>/
        │       └── <semantic-name>.openapi.json
        ├── batches/
        │   └── <major_version>/
        │       └── manifest.json              # 该大版本的 base_tag、代码 commit 及增/改/废弃/下线清单
        └── exports/                           # 【工具派生，禁手工编辑】不参与维护源重复路径检查
            ├── batches/<major_version>/<project_id>-batch-changes.openapi.json
            ├── full/<version>/<project_id>-full.openapi.json
            └── partners/<partner_name>/<partner_name>-api.openapi.json + INTEGRATION.md
```

### `project.json` 建议字段

```json
{
  "project_id": "uav-operations-control-system",
  "display_name": "无人机运行控制系统",
  "stack": "php-hyperf",
  "source_repo": "git@...:uav-operations-control-system.git",
  "latest_version": "v1.6.3.2",
  "base_tag": "uav-operations-control-system/v1.6.3.1",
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

## 三、多角色消费与 Apifox 导入 SOP

- **后端 / Agent**：优先使用 `openapi_lifecycle.py` 的 `index` → `extract-op` → `upsert-op` / `deprecate-op` 原子工具链编辑单个接口，避免把几百 KiB 整文件塞进上下文；超限时运行 `split` 按业务语义与体积门禁拆分，并严格验证内容守恒。
- **Apifox 全量建仓 / 全库对齐**：运行 `export-full --project-dir <项目目录> [--ref main|<tag>|WORKTREE]` 无损合并 `modules/` 为单份 `exports/full/<ver>/<project_id>-full.openapi.json`（默认保留 `deprecated: true` 标记，可选 `--exclude-deprecated` 剔除）后一次导入 Apifox。
- **前端联调**：交付单份 `*-batch-changes.openapi.json`（用于 Apifox）+ `semantic-diff` 生成的“vs 上一版”字段级变更报告。
- **测试（QA）**：阅读 Apifox 内渲染的固定结构化 Markdown 小节（`业务说明` / `前置依赖` / `参数校验与异常分支`）以及项目 `README.md`。
- **外部对接方**：运行 `export-partner` 按路径前缀、标签或接口清单裁剪导出独立 OpenAPI JSON（过滤内部接口及默认过滤已废弃接口），并随包输出注入公共底座与鉴权约定的 `INTEGRATION.md`。

### Apifox 导入硬性纪律（已实测验证）

1. **单向真相源**：契约仓是字段、类型与中文说明的唯一编辑源；Apifox 仅用于查阅、Mock 与接口测试，不在 Apifox 界面反向手改字段定义。
2. **选对目标目录**：因 `tags[0]` 已自带业务文件夹层级（如 `监管审定/飞行计划`），导入批次文件时必须选定当前模块的**`根目录`**（不能选子文件夹，否则新增接口会被双层嵌套）。
3. **稳定模块名与安全清理**：保持导出文件的 `info.title` 为稳定项目/模块名；导入部分批次合并包时，**严禁启用“删除未包含资源”清理选项**，避免误删未变动的其他模块接口。
4. **默认覆盖同步文案**：默认导入（覆盖）可同步刷新修改后的参数描述、新增枚举和新增响应字段，并保留同路径多 HTTP 方法合并结果。

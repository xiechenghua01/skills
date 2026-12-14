# 编辑与生命周期治理链

改已有的契约文件：审、改、标废弃、挪、分片、语义对比与多角色导出。**新增一个 operation 走 [generate.md](generate.md)**（写入独立契约仓时可共用 `scripts/openapi_lifecycle.py upsert-op`）。动文件前同样先确认 `openapi_lifecycle.py maintainer-profile --require` 已配置（若未配置先请用户提供 Apifox 成员昵称并用 `--set` 持久化，修订已有接口时脚本默认保留原 `x-apifox-maintainer` 不抢原作者）。

```text
判模式 → 查索引与记基线 → 原子提取/修订/标废弃/迁移 → 拆分守恒与净增校验 → 语义比对与导出交付
```

> 独立契约仓目录结构、轻分支流、Git 快照与 Apifox 导入规范见 [references/repo-layout.md](references/repo-layout.md)。

---

## Step 1 判模式与版本标签边界

| 用户要什么 | 模式 | 动文件吗 | 版本标签规则 |
|---|---|---|---|
| 审阅、查缺、看看契约有什么问题 | 诊断 | **不动** | 不动 |
| 平时查缺补漏（补字段、改类型、改说明、补异常分支） | 修订（补漏） | 动 | **不加版本 tag、不改 `info.version`**，写清 Git commit |
| 正式大版本更新/标废弃/确认下线 | 修订（大版本） | 动 | 保留旧标签并在 `tags[0]` 后追加本大版本 tag，更新 `info.version` 与清单；确认老客户端下线用 `remove-op` |
| 挪文件、合并、超限拆分、存量接管、版本 tag 纠偏 | 迁移 / 接管 | 动 | 原样继承已有 `tags`；仅当历史版本标签确实错打时用 `retag-batch` 守恒替换 |
| 生成联调对比单 / 批次合并包 / 外部对接包 / 正式发版收口 | 对比与交付 | 仅写 `exports/`、报告或清单定版 | 维护源不变；发版收口跑 `release-batch`；导出合并包不回写成第二维护源 |
| 判断不出 | 先问一句 | — | — |

诊断常常是修订的前半段：先出清单，用户确认要改哪些，再进修订。**未经确认不要在诊断后自动开改。**

---

## Step 2 轻量索引定位与记基线

**门禁。** 改之前先用索引定位并留存基线（避免把几十到几百 KiB 整文件全塞进上下文）：

```bash
# 0. 若是新契约仓或待接管零散导出，先初始化并做入仓前预检
python3 <skill 目录>/scripts/openapi_lifecycle.py init-project \
  --repo-root <契约仓根目录> --project-id <project_id> --display-name "<项目中文名>"
python3 <skill 目录>/scripts/openapi_lifecycle.py ingest-check --inputs export1.json export2.json ...

# 1. 独立契约仓先盘点、跑项目级校验与取轻量索引（不含 schema）
python3 <skill 目录>/scripts/openapi_lifecycle.py audit --project-dir <项目目录>
python3 <skill 目录>/scripts/openapi_lifecycle.py validate-project --project-dir <项目目录>
python3 <skill 目录>/scripts/openapi_lifecycle.py index --project-dir <项目目录>

# 2. 对目标文件留存改前结构化基线（供事后净增错误对比）
python3 <skill 目录>/scripts/validate_openapi.py --json <文件> > /tmp/before_struct.json
python3 <skill 目录>/scripts/validate_openapi_request_contract.py --json <文件> > /tmp/before_req.json
python3 <skill 目录>/scripts/validate_openapi_response_contract.py --json <文件> > /tmp/before_resp.json
```

后续使用 `openapi_lifecycle.py compare-issues --before ... --after ...` 比对每条 `(文件, code, message)` 签名，**确保零净新增错误**（防止修掉 1 个旧错同时引入 1 个新错，仅看总条数无法发现）。

---

## Step 3 诊断模式（只读）

脚本能抓的交给脚本（包括 `JSON-002` 重复键、`DUP-001` 跨文件重复、`OP-008` 废弃缺说明），抓不到的四类靠人：

| 脚本抓不到（或只发 hint） | 怎么判 |
|---|---|
| 字段/分支语义与代码是否一致 | 按项目技术栈追码核对所有条件赋值与早退分支，不看旧文档、不以单个入参字段代替整接口语义 |
| 枚举/业务码是否过时或漏项 | 全局追踪 `code`/`status`/`type`/`block_code` 全部赋值点，与契约 `enum` 及中文含义做集合对比 |
| 描述是否有前端接入与异常含义 | 普通接口写清入口与时机；多入口/预检/含 `can_*` 或 `block_code` 接口须核对入口矩阵、重调纪律、「不负责什么」及 HTTP 200 软阻断处理；不凭后端防御分支编造 UI 入口 |
| 同控制器关联接口是否同步 | 查 `index` 盘点同控制器/同 Service 的预检、查询、提交接口，检查是否只改了主流程接口而遗漏预检/查询接口 |
| 范围与目录是否正确 | `tags[0]` 业务分组一致；路径清单与指定范围逐条对 |

输出一张清单，不要散文：

| 文件 | 路径 | 位置 | 问题 | 依据（代码位置） | 建议 |
|---|---|---|---|---|---|

诊断模式下**不改文件、不顺手修**。清单交付即结束。

---

## Step 4 原子修订与废弃处理（推荐替代整文件改写）

面对维护源大文件时，使用**单接口原子读写链路**，把每次修改窗口控制在单个接口（中位数约 10 KiB）内：

```bash
# 1. 只提取目标接口
python3 <skill 目录>/scripts/openapi_lifecycle.py extract-op \
  --project-dir <项目目录> --method GET --path /airspace/index --out op.json

# 2. 修订 op.json 后原子写回（默认自动锁定原文件与原有主目录标签 tags[0]，仅并集追加版本 tag）：
#    - 日常查缺补漏：不传 --batch（不加版本 tag、不改 info.version）
#    - 正式大版本（如 v1.6.3.2）：传 --batch v1.6.3.2 --base-tag <project>/v1.6.3.1
#    - 即使传入了其他需求目录的 tags[0]，默认也会保留原归属并忽略冲突目录标签（显式 --retag-primary 才改主目录）
#    - 新增操作写入跨目录的已有控制器前缀会被 [CTRL-001] 拦截（除非登记例外或 --allow-split-controller）
python3 <skill 目录>/scripts/openapi_lifecycle.py upsert-op \
  --project-dir <项目目录> --op-file op.json [--batch v1.6.3.2 --base-tag <tag>]

# 3. 废弃与安全下线（先标 deprecated: true 并同步 x-apifox-status；经人工确认老客户端下线后再 remove-op）
python3 <skill 目录>/scripts/openapi_lifecycle.py deprecate-op \
  --project-dir <项目目录> --method GET --path /legacy/api \
  --batch v1.6.3.2 --reason "已由新版 xxx 接口替代" [--status obsolete]

# 4. 存量老接口从源码控制器 git blame 回填责任人与初始状态（先 --dry-run 预览）
python3 <skill 目录>/scripts/openapi_lifecycle.py backfill-meta \
  --project-dir <项目目录> --source-repo <源码仓目录> --source-refs HEAD,origin/develop \
  --default-status released --deprecated-status obsolete --dry-run

python3 <skill 目录>/scripts/openapi_lifecycle.py remove-op \
  --project-dir <项目目录> --method GET --path /legacy/api \
  --batch v1.6.3.2 --reason "老客户端已全部下线确认移除"
```

> 若接口属合理契约例外（如实体管理传 `app_id`/`app_key`、三方回调签名），在 `project.json` 的 `validation_exceptions` 登记白名单即可被 `upsert-op` / `validate-project` / `export-batch` 精确识别，不要用 `--skip-validate` 关闭全量校验。

手改或原子修订都必须遵守：

- **单接口问题整接口校准纪律**：因联调报错或线上问题修订单接口时，**禁止只修报错的那一个字段就收工**——必须同步复核该接口的全部入参组合条件、条件字段在不同入口/早退分支的语义、全部业务码 `enum` 取值与 `operation.description` 的使用场景/调用时机。
- **同控制器/同 Service 联动核查**：若改动涉及核心 Service 业务流调整（如新增流程、开放新入口），须先跑 `index` 列出同控制器/同 Service 关联接口（如 `createOptions`、`template`、`detail`、`save`），逐一核对是否需要同步校准。

| 改动 | 额外约束 |
|---|---|
| 补字段 | 必须回代码确认类型、必填、可空、枚举取值；不能凭接口名推测 |
| 改描述 | 写清业务含义、使用位置与调用时机、单位、枚举、条件必填与前置依赖/异常分支（含 HTTP 200 软阻断）；提醒 Apifox 默认覆盖导入以同步文案 |
| 改 schema / enum | 可空与必填同步改；`const` / `enum` 与 `example` 的类型和值必须一起改，并同步更新中文解释 |
| 废弃接口 | 优先使用 `deprecate-op` 标 `deprecated: true` 并写 `### 废弃说明`；仅经确认老客户端下线后才物理移除 |
| 改路径 | 同文件与跨文件均不得重复；路径参数名与 `parameters` 一致 |

**不要重排无关字段、不要顺手格式化整份文件**；字段名保持代码真实拼写，**不许改名**。

---

## Step 5 迁移、语义拆分与存量两阶段接管

| 动作 | 必须做到 |
|---|---|
| 迁移（A → B） | 写入 B、从 A 删除；检查 A、B 无重复路径；两文件的 `info.description` 和文件名同步更新 |
| 合并（A + B → C） | C 保留全部路径；A、B 删除；C 的文件名覆盖合并后的全部业务范围 |
| 语义拆分（超限自动/手动） | 运行 `openapi_lifecycle.py split --project-dir <项目目录> --max-bytes 98304`；若存在 `audit` 报告的 `[SINGLE-OP-EXCEED]` 超大单接口，优先在不删真实字段的前提下收敛冗余示例与重复套话；仍超限作可解释例外不删字段 |
| 存量接管（两阶段） | **① 结构接管**：先跑 `ingest-check [--project-dir <项目目录>]` 排查跨导出/跨已有契约的重叠接口、`tags[0]` 主目录冲突、同控制器跨顶层分组分裂、抓包头（`cookie` 等）、非 `200` 响应与疑似出站外调 → 按“原控制器与原 `tags[0]` 优先 + 并集保留版本 tags”归并到唯一维护源并按 96 KiB 拆分；**② 事实校准**：再逐模块对照多分支真实代码补全字段（区分已发布基线与在研需求分支，必要时用 `retag-batch` 纠正误标版本号） |

**守恒校验（门禁）**：迁移/拆分前后「方法 + 原始路径」集合与完整操作内容 100% 守恒，并通过 `validate_openapi.py` 跨文件重复检查（`DUP-001`）。

---

## Step 6 复检、语义对比与多角色导出交付

1. **全量复检 + 净增对比**：重跑 `validate-project --project-dir <项目目录>` 与三脚本，并用 `compare-issues` 核对无净新增错误；确认无 `components`、`$ref`、`security`、非 `200` 响应、重复 JSON 键（`JSON-002`）。
2. **跨版本语义对比（前端联调 / 历史回顾）**：
   ```bash
   python3 <skill 目录>/scripts/openapi_lifecycle.py semantic-diff \
     --repo-root <契约仓根目录> --modules-rel projects/<project_id>/modules \
     --base <base_tag或指定历史tag> --target <WORKTREE或目标tag>
   ```
   即使中间经历了文件拆分或模块搬迁，也能精确产出字段级**改前 → 改后**变化（含参数必填、类型、枚举、字段解释文案、接口 `description` 变更行）、新标废弃及存量待清理废弃提醒。
3. **生成三通道交付物与发版收口**：
   - 面向人看全量（UI）：`export-full`（合并全量包）+ `export-docs`（自包含 Scalar + 离线零依赖回退页 `index.html`）；主干合入后用 `sync-apifox` 自动推送到 Apifox 根目录（开发分支勿直推共用 Apifox 主目录）；
   - 面向前端 Agent 边开发边联调：`export-agent-sync --project-dir <项目目录> [--base main] [--since <last_commit>]`（产出 `diff-vs-base.md`、`diff.json`、`changed-ops.openapi.json` 及 `--since` 本轮增量包，几十 KB 控上下文，并在 `diff-vs-base.md` 中自动摘录「使用场景与调用时机」、软阻断/关键枚举要点与关联历史文档同步提醒，减少源码仓独立手写联调通知导致的双真相源漂移）；
   - 内部批次包：`export-batch --project-dir <项目目录> --batch <版本号>`；
   - 外部第三方开放包：`export-partner --project-dir <项目目录> --all`（按 `partners/<id>.json` 显式白名单裁剪并剥离内部备注与内部版本 tags，产出独立 JSON + `INTEGRATION.md`）；
   - 刷新入口目录：`gen-readme --project-dir <项目目录> --repo-root <契约仓根目录>`；
   - 正式发版合入基线时：`release-batch --project-dir <项目目录> --batch <版本号>`（自动校验并把清单从 `draft` 转为 `released`、推进 `project.json`，打印建议的手动 Git 命令）。
4. **交付说明固定要素**：改动范围与版本标签处理（大版本 vs commit 补漏）、`compare-issues` 结果、拆分守恒或导出摘要、同控制器关联接口联动核查结论、**与最新代码/契约冲突的源码仓关联文档清单**（如历史基线、计划文档或旧版联调文档）、仍待确认的缺口（不自动执行 `git commit`/`push`）。

---

## 禁止

- 禁止借修订之名重写整份无关文件。
- 禁止改字段名、改路径参数名（除非代码确实改了）。
- 禁止为了让脚本通过而删字段、改类型、加镜像媒体类型。
- 禁止诊断模式下动文件。
- 禁止迁移后旧文件里还留着同路径接口。
- 禁止日常查缺补漏随便追加版本 tag，或把版本 tag 放在 `tags[0]`。
- 禁止在没有基线与 `compare-issues` 对比的情况下声称「只改了一点点」。

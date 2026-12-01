# 事故档案

> 每一条都是真实发生过的问题。写法固定：**病征 → 根因 → 防复发规则 → 现在靠什么挡**。
> 改动本技能前先读这份档案——这些坑每一条都复发过一次。
> 「现在靠」里标了规则码的，已由脚本机械拦截，可直接按码定位；写「人工」或「流程」的，仍要人按步骤做。

---

## 1. 响应字段大面积漏写

**病征**：接口实际返回 22 个顶层字段，文档只写了 10 个；关联对象用 `{}` 占位。
**根因**：没有从 Model 与格式化代码反推字段清单，凭旧文档和印象写。
**防复发**：写之前必须建响应字段清单（`$fillable` / `$appends` / `$hidden` / `$casts` / 关联 select / Resource / 分页器），写之后逐条对账，差异要逐条解释。
**现在靠**：生成链 Step 4 的门禁 + Step 7 对账。**没有规则码**——脚本只能查「写了但写错」，查不出「根本没写」，漏字段只能靠清单对账。

---

## 2. 响应侧缺中文说明，长期无人发现

**病征**：156 处响应字段、数组项、`oneOf` 分支没有中文 `description`；7 处 `code` 的 `example` 与 `const` 类型不一致；部分响应只写 `example` 不写 `schema`。
**根因**：请求侧有自动审计，响应侧只靠人工自觉。
**防复发**：响应必须有内联 `schema`；每个字段、数组项、联合分支都要有业务含义级说明；`const` 字段的 `example` 类型和值必须一致。
**现在靠**：`RES-003`（缺中文说明）、`RES-004`（只重复字段名）、`RES-005`（const 与 example 不一致）、`RES-002`（只有 example 没有 schema）。

---

## 3. Apifox 请求示例是空的

**病征**：结构校验通过，但导入 Apifox 后请求示例为空。
**根因**：只把字段放进 `schema.properties`，没写媒体类型级 `example`；或者写到了 `requestBody.example`、`schema.example`。
**防复发**：完整请求示例只能放在 `requestBody.content.<media>.example`，字段集合要与 `schema.properties` 完全一致（含可选字段）。
**现在靠**：`REQ-014`（示例字段集合与 properties 不一致）、`REQ-022`（缺媒体类型级示例）。

---

## 4. 字段「存在」但文档不可用

**病征**：字段有类型、有示例，但没有中文 `description`；或者描述只重复英文名。
**根因**：以为结构完整就等于文档可用。
**防复发**：每个字段都要说明业务含义、单位、格式、枚举、长度、条件必填；状态字段写清字段名和全部取值含义。
**现在靠**：`RES-003` / `REQ-018` / `PARAM-003`（三侧的中文说明检查）。

---

## 5. JSON Body 字段被塞进 parameters

**病征**：为了让界面显示字段，把 Body 字段复制到 `parameters`。
**根因**：误解 `parameters` 的语义。
**防复发**：`parameters` 只放 query / path；`parameters: []` 表示接口确实没有 query/path 参数，不表示漏了 `requestBody`。
**现在靠**：`REQ-012`（Body 字段重复出现在 parameters）。

---

## 6. 复用旧总文档追加新接口

**病征**：业务域归属错误，或同一路径在两个文件里各有一份。
**根因**：图省事，往已有大文件里追加，没先定目标文件。
**防复发**：先锁目标文件再动手；迁移必须从旧文件删除并检查两边无重复路径；文件名要覆盖合并后的全部范围。
**现在靠**：生成链 Step 1 的文件归属门禁 + Step 7 的残留路径检查；结构脚本一次传多个文件时会比对跨文件重复路径（`DUP-001`）。

---

## 7. 文件上传接口被补了 JSON 镜像

**病征**：接口真实只接受 `multipart/form-data`，契约里却多声明了 `application/json` 镜像；调用方按镜像传参直接失败。
**根因**：没先判定接口真实读取参数的方式，顺着脚本报错改契约。
**防复发**：媒体类型按代码判定；脚本报缺少媒体类型时先分类——是契约写错，还是接口确属 OAuth2 表单（`application/x-www-form-urlencoded`）或异构形态；表单已由脚本原生校验（发 `BODY-006` 提醒核对），同时声明多种形态时脚本会逐一检查所有已声明形态（`BODY-005`/`REQ-021`）。
**现在靠**：`MP-001` ~ `MP-010`（multipart 结构完整性）、`BODY-002`/`BODY-003`/`BODY-004`/`BODY-007`（合法内联媒体类型校验）、双媒体并行检查。

---

## 8. `items: {}` 让响应看似完整

**病征**：数组字段只写 `items: {}`，导入后展开不出字段。
**根因**：懒，或没追到数组元素的构造处。
**防复发**：能从代码确定结构就必须展开（附件要展开路径/大小/上传时间，等级选项要展开 `value`/`label`）；只有确认是动态结构才允许空 `items`。
**现在靠**：`REQ-015` / `RES-006`（items 空结构）。

---

## 9. 二次导入后中文说明没更新

**病征**：契约里改了字段说明，重新导入 Apifox 后界面还是旧文案。
**根因**：Apifox 的「智能合并」会保留旧文件里已编辑的中文名、参数说明、请求/响应示例；路径与方法相同时以已有数据为准。
**防复发**：契约仓作为唯一真相源，不在 Apifox 网页端反向手改字段定义；导入时采用默认覆盖模式（已在 2026-11-27 实测验证可同步刷新参数中文描述、新增枚举和新增字段）。**不要假设智能合并一定能刷新文案。**
**现在靠**：导入 SOP 与人工核对；脚本层看不到导入侧选项，已写入编辑链与仓库规范。

---

## 10. 文件编码或语法导致解析直接失败

**病征**：导入报解析错误，或脚本抛 `Unexpected UTF-8 BOM`。
**根因**：文件带 BOM、末尾多逗号、用了 Tab 缩进、或末尾没有换行。
**防复发**：UTF-8 无 BOM、两空格缩进、文件末尾留一个换行、JSON 不允许尾随逗号。
**现在靠**：`JSON-001`（解析失败）、`FILE-002`（非 UTF-8 或带 BOM）。能挡住，但报错文案不一定指向根因，所以规则写在 format-guide《文件与编码》。

---

## 11. JSON 存在重复键被普通解析器静默吞掉

**病征**：同一个对象或 `paths` 里不小心写了两个同名键，标准 `json.loads` 不报错直接覆盖，导致前一段接口或字段定义静默丢失。
**根因**：大文件手工编辑时上下文错位，普通解析器默认后键覆盖前键。
**防复发**：尽量使用 `openapi_lifecycle.py` 的 `extract-op` / `upsert-op` 单接口原子读写；所有解析入口启用严格重复键检测。
**现在靠**：`JSON-002`（`_openapi_common.py` 的 `strict_json_loads` 机械拦截重复键）。

---

## 12. Apifox 导入目标选成子目录导致目录双层嵌套

**病征**：导入后已存在接口原地更新，但新增接口跑进了 `业务目录 / 业务目录 / 子模块` 的双层目录里。
**根因**：操作级 `tags[0]` 已包含完整路径（如 `PoC测试目录/巡检管理`），导入弹窗若误选 `PoC测试目录` 作为目标目录，Apifox 会把 `tags[0]` 再拼到它下面。此外，`info.title` 会在新建模块时直接成为 Apifox 模块名。
**防复发**：导入批次合并包时目标目录**必须选当前模块的`根目录`**，`info.title` 保持稳定项目/模块名，并确保“资源清理/删除未包含接口”保持关闭。
**现在靠**：`references/repo-layout.md` 导入 SOP 与 `export-batch` 稳定标题生成（2026-11-27 已通过 Apifox 实测验证）。

---

## 13. 业务目录被大版本标签顶替或日常补漏乱加版本 tag

**病征**：把 `v1.6.3.2` 写到 `tags[0]` 导致 Apifox 目录下多出一整棵以版本号命名的树；或平时改一个 typo 也往接口塞版本号，导致大版本范围失真；或者初期把未来版本 tag 错打在已发布基线上却手工全局替换把目录也改乱。
**根因**：未区分 Apifox 目录位置（`tags[0]`）、大版本筛选标签（`tags[1..n]`）与日常修补记录（Git commit）。
**防复发**：业务分组永远占 `tags[0]`；**仅正式大版本**才追加版本 tag 并写入 `manifest.json`；发现历史错打版本 tag 时统一用 `retag-batch` 守恒纠偏。
**现在靠**：`upsert-op` / `deprecate-op` 的 `--batch` 可选开关、`retag-batch` 与 `primary_business_tag` 提取规则。

---

## 14. 出站调用混入契约、以及滥用 `--skip-validate` 掩盖真实错误

**病征**：导入多份历史 Apifox JSON 时把系统主动调第三方网关的客户端代码混进服务端 API；或者某几个配置/回调接口因带了 `app_id`/`signature` 触发 `AUTH-001`/`AUTH-002`，直接加 `--skip-validate` 绕过校验结果把缺字段说明、重复键也放过去了。
**根因**：入仓前缺乏结构化体检，且缺少“精确到具体接口和规则码的受控豁免机制”。
**防复发**：入仓前先跑 `ingest-check` 剔除出站调用与抓包头；真正属于业务实体或三方回调协议的 `AUTH-*` / `RESP-002` 等特例，在 `project.json` 的 `validation_exceptions` 按 `(method, path, codes, reason)` 显式登记，禁止全关校验。
**现在靠**：`ingest-check`、`validate-project`、`validation_exceptions` 精确降级机制（且 `JSON-002`/`DUP-001`/`FORBID-001` 永不可豁免）。

---

## 15. 按需求建重复接口并覆盖老接口的 `tags[0]` 与历史版本标签

**病征**：新大版本（如 `v1.6.3.1` 监管审查、`v1.6.3.2` 节点控制）修改已有接口（如 `POST /user/save`、`POST /flightPlan/save`、`GET /airspace/index`）时，在 Apifox 新需求目录下重走“新建/拷贝”，入仓合流时用新需求目录名（如 `监管审查/用户基础资料`）覆写了原业务 `tags[0]`（如 `用户模块/账户模块`），并丢掉 `v1.0`/`v1.2`/`v1.4` 等历史版本标签；同时 `/user/*` 散落在 3 个顶层目录。
**根因**：混淆了“纵向稳定资源归属（控制器域 + 子功能）”与“横向迭代需求切片（版本变更）”，且写入端缺少主标签锁定与同控制器聚拢检查。
**防复发**：物理目录与 `tags[0]` 永远对齐稳定控制器及其子能力，需求变更只保留原 `tags[0]` 并在末尾追加版本 tag；前端/测试按版本筛选标签或消费 `export-batch` / `semantic-diff` 变更单。
**现在靠**：`CTRL-001`（`validate-project`/`audit` 硬拦截同控制器前缀跨顶层目录分散，以及 `upsert-op` 新增写入拦拆散）、`upsert-op` 默认锁定已有接口 `tags[0]` 并并集保留历史版本 tags、`ingest-check` 跨导出与跨项目 `tags[0]` 冲突报告。

---

## 16. 第三方白名单漏控、内部备注外泄与静态 HTML 嵌入风险

**病征**：① 用 `--prefix` 给第三方筛选导出接口时，未来新增同前缀内部管理接口会被顺带暴露；② `operation.description` 里的内部排障或表名备注原样导给第三方；③ 第三方 JSON 直接写入 `servers` 时撞上内部维护源的 `SRV-001` 校验；④ 在内网 GitLab Artifacts 浏览器或本地双击查看静态文档页时，相对路径 `fetch('./openapi.json')` 触发跨域/鉴权失败，或接口注释里出现 `</script>` 提前闭合 `<script id="openapi-spec">` 标签，或外网 CDN 不可达导致白屏。
**防复发**：
- 第三方接入统一走 `partners/<partner_id>.json` **显式 `allowed_operations` 白名单**（默认拒绝，由 `validate-project` 按 `PARTNER-001` 检查路径有效性），并用 `<!-- internal:start/end -->` 与 `### 内部备注`/`## 内部说明` 在导出时自动剥离；内部契约仍保持 `servers: []`，仅在三脚本校验通过后向第三方交付包注入外部 `servers`。
- `export-docs` 生成自包含单页 HTML：将 OpenAPI JSON `<` 转义为 `\u003c` 后内联嵌入页面（无需二次 `fetch`），并内置 Scalar + 零依赖原生 DOM 回退视图，内网隔离或断网也能正常查接口。

---

## 17. Apifox Open API 因默认 `Python-urllib` 请求头被 WAF 返回假 `201` 空响应

**病征**：使用 Python 标准库 `urllib.request` 调用 `https://api.apifox.com/v1/projects/{projectId}/import-openapi` 时，HTTP 返回看似正常的 `201` 且响应体为空（`Content-Type: text/html; Content-Length: 0`），Apifox 项目内接口却未更新。
**根因**：Apifox 服务前置 WAF 拦截了默认的 `User-Agent: Python-urllib/*`，直接返回空体 `201` 而未转发至后端（而同参数带常规 `User-Agent` 或 `curl` 可直达应用服务并返回 `{"data":{"counters":{...}}}` 或 JSON 报错）。
**防复发**：`sync_apifox_openapi` 显式设置 `User-Agent: apifox-sync-cli/1.0`；同时强制校验响应体必须是含 JSON 对象的有效响应且无 `errors` / `endpointFailed`，遇到空响应或 `text/html` 直接返回非零退出码阻断流水线。

---

## 18. Git 契约缺失 `x-apifox-status`/`x-apifox-maintainer` 被 CI 全量覆盖重置，或外泄内部成员姓名

**病征**：① 在 Apifox 界面手动改好了「测试中」和「责任人」，但下一次 CI 以 `OVERWRITE_EXISTING` 覆盖导入后状态和责任人被重置；② 若直接把 `x-apifox-status` / `x-apifox-maintainer` 写进契约却不做白名单清洗，既会被旧门禁 `OP-002` 拦截，又会把内部人员昵称和过程状态透传进对外开放包。
**根因**：生命周期元信息与契约正文不在同一个事实源（路线 A 应由 Git 统一维护），且脚本早期未将 `x-apifox-*` 纳入受控校验与脱敏范围。
**防复发**：
- 维护源单接口统一维护 `x-apifox-status`（严格限定 7 个枚举，与 `deprecated` 一致，`OP-009`）与 `x-apifox-maintainer`（`OP-010`）；新增接口从本机 `~/.config/write-openapi-json/profile.json` 读取个人默认责任人，修订老接口默认保留原责任人，正式发版 `release-batch` 自动流转为 `released`。
- `export-partner` 强制递归剥离所有 `x-apifox-*` 与 `x-run-in-apifox`，确保对外零泄密。

---

## 冻结决策（别再翻案）

这三条被质疑过多次，结论已定，不要再改：

| 决策 | 理由 |
|---|---|
| 不写 `components` / `$ref`，字段全部内联 | 项目按业务域分文件维护，每份契约要能独立导入；抽公共模型会让单文件失去自解释性，也让「哪份文件覆盖哪些接口」变模糊 |
| 只写 `200` 响应 | 这份契约统一采用 HTTP 200 JSON 业务封装导入 Apifox；校验失败、业务异常码与前置依赖统一写入 `operation.description` 的固定 Markdown 小节（已实测在 Apifox 文档预览渲染良好），不捏造多套 HTTP 状态码响应 |
| 字段级示例用单值 `example`，不用 `examples` 数组 | 3.1 确实把 `schema.example` 标为 deprecated 并推荐 `examples` 数组，但现行契约已按 `example` 全量导入验证过；换成数组的导入效果未验证，收益为零、风险非零 |

要动这三条，先做一次真实导入验证，再改档案和 format-guide，别只改一处。

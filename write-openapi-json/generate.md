# 生成链

从代码写到契约文件。写**新的** operation 走本链；改已有的 operation 走 [edit.md](edit.md)。

```
锁范围 → 追踪代码 → 命名落位 → 建字段清单 → 编写 → 三脚本校验 → 对账交付
```

四道门禁：范围、追踪、字段清单、校验。任何一道不过就停，不要边写边补。

---

## Step 1 锁范围与文件归属

**门禁。** 开始写契约前先核对两件事：

1. **本机个人默认责任人**：运行 `python3 <skill 目录>/scripts/openapi_lifecycle.py maintainer-profile --require`。若返回未配置，先询问用户自己的 Apifox 团队昵称（如 `"承泽"`），再用 `--set "<昵称>"` 持久化到本机用户配置（`~/.config/write-openapi-json/profile.json`）；该配置属低频个人偏好，不入库、不跨人共享，设置后新增接口自动继承。
2. **范围与文件归属清单**：动手前先产出一张清单，八列缺一不可：

| 业务域 | 目标文件 | 方法 | 路径 | Controller 方法 | Request 场景 | 参数来源 | 响应构造位置 |
|---|---|---|---|---|---|---|---|

文件归属规则：

| 用户说 | 规则 |
|---|---|
| 「单独一个文件」 | 只能写进该文件，不得追加到总文件或别的业务域文件 |
| 「合并到一个文件」 | 相关业务域只能进这一份，不得每个域再建一份 |
| 「从 A 挪到 B」 | 迁移后必须从 A 删除，并检查 A、B 无重复路径 |

写入前和写入后各打印一次路径清单，文件数、路径数、方法与清单逐项对齐。**结构校验通过不代表范围正确**——写进了错误的文件，属于失败。

范围里有互不相关的业务域、**混入系统向第三方发起的出站 HTTP 客户端调用**，或边界不清时，先核对路由定义并询问是否剔除或拆文件。

---

## Step 2 追踪代码（按项目技术栈适配器）

**门禁。** 顺着真实调用链读，不能只看 Controller 方法名。先查看项目 `project.json` 中的 `"stack"`（未配置或属 PHP/Hyperf 时读 [references/stacks/php-hyperf.md](references/stacks/php-hyperf.md)），追齐：

1. **路由与路径参数**（保留原始大小写）；
2. **入参来源与媒体类型判定**（Query / Path / JSON Body / Multipart / Raw Stream）；
3. **测试视角关键信息**：Request 校验失败条件与提示文案、Service 关键业务异常分支与错误码、调用前置依赖（例如先查列表拿 ID）；
4. **最终响应结构**：追到最终构造与分页元数据，完整展开嵌套对象与可空字段，禁止用 `{}` 占位。

补充规则：

- 「当前有改动的接口」要同时看 Git diff 和完整代码，只看 diff 会漏掉未改动但相关的部分。
- 代码与需求冲突、动态字段无法确认时，停下来问，不要猜。
- 只复用已有接口的**说明风格和响应封装**，不复制与当前接口不一致的字段或旧模型。

---

## Step 3 命名、落位与标签归属

规则见 [references/format-guide.md](references/format-guide.md)《文件命名》与 [references/repo-layout.md](references/repo-layout.md)：

- **独立契约仓项目**：**先跑 `openapi_lifecycle.py index --project-dir <项目目录>` 检查两件事**：
  1. 目标 `(METHOD, path)` **若已存在**：直接转 [edit.md](edit.md) 走 `extract-op` → `upsert-op` 原位更新并追加版本 tag，**严禁在别的需求目录下新建重复接口或覆盖原 `tags[0]`**；
  2. 目标路径的一级控制器前缀（如 `/user`、`/flightPlan`）**若已有归属目录**：必须写进该控制器所属 `modules/<domain>/` 目录（可按子功能拆分文件及使用二级 `tags[0]`，如 `用户模块/飞行资质审核`），**禁止以版本需求名（如 `regulatory-review`、`node-control`）另建目录拆散控制器**（会触发 `[CTRL-001]` 错误）。
  确属全新独立控制器时，才按 `projects/<project_id>/modules/<稳定业务域>/<semantic>.openapi.json` 新建目录；需要插入已有模块优先用 `upsert-op` 原子写入。
- **独立单文件任务**：用户未指定目录时，仓库有 `doc/` 就写 `doc/`，否则写当前文档目录；文件名必须覆盖全部范围，不把带点版本号、日期或 `new`/`final` 写进文件名。
- **标签位置**：Apifox 业务目录固定占 `tags[0]`；仅当用户指定本次为正式开发大版本（如 `--batch v1.6.3.2`）时才把版本 tag 追加在 `tags` 末尾。

---

## Step 4 建响应字段清单，再动笔

**门禁。** 在写 JSON 之前，为每个接口列一张响应字段清单（包括模型定义/序列化字段、关联列、格式化重命名字段、按场景裁剪字段及隐藏/忽略字段；PHP 具体清单项见 [references/stacks/php-hyperf.md](references/stacks/php-hyperf.md)）。

没有清单就开始写，结果一定是「文档写了 10 个字段，接口实际返回 22 个」。

---

## Step 5 编写（含结构化接口说明）

按 [references/format-guide.md](references/format-guide.md) 写。四个重点单独强调：

1. **媒体类型**：先判定接口真实怎么读参数——JSON body、`multipart/form-data`、表单、还是没有请求体。判定依据不明确时，在交付说明里写出判断过程和代码出处。
2. **示例位置**：完整请求示例在 `requestBody.content.<media>.example`，字段示例在字段自己的 `example`。两处都要有。
3. **可空 ≠ 缺省**：`required` 管「字段是否出现」，类型数组管「出现时能否为 null」。两者要分别声明，并写清新增与编辑场景的差别。
4. **测试与联调小节**：`operation.description` 按固定小节编写 `### 业务说明`、`### 前置依赖`、`### 参数校验与异常分支`，让测试同事与前端一眼看清前置条件和校验/异常分支。
5. **状态与责任人**：新增接口在单接口操作上写清 `x-apifox-status`（默认 `developing`，处于联调阶段可写 `integrating`，仅允许 `developing`/`integrating`/`testing`/`released`/`deprecated`/`exception`/`obsolete`）与 `x-apifox-maintainer`（通过 `upsert-op` 且本机配置了 `maintainer-profile` 时自动补齐）。

---

## Step 6 三脚本校验

**门禁。** 三条命令，全部通过才算交付：

```bash
python3 <skill 目录>/scripts/validate_openapi.py [--project-dir <项目目录>] <文件>
python3 <skill 目录>/scripts/validate_openapi_request_contract.py [--project-dir <项目目录>] <文件>   # 有 JSON body / multipart / 表单时
python3 <skill 目录>/scripts/validate_openapi_response_contract.py [--project-dir <项目目录>] <文件>
# 独立契约仓中也可一键全量校验：
python3 <skill 目录>/scripts/openapi_lifecycle.py validate-project --project-dir <项目目录>
```

- 每条问题都带规则码（如 `RES-005`），修复时按码定位，不要靠复述文案；多文件在独立契约仓内会自动查找上级 `project.json` 的 `validation_exceptions`（也可用 `--no-exceptions` 强制严格核验）。
- 同一业务域有多份契约时，`validate_openapi.py` 可一次传多个文件，它会额外比对**跨文件重复路径**（`DUP-001`）。
- 加 `--json` 输出结构化结果，便于机械对比修复前后的差异。

任何一步失败，修完必须**三条重跑**，不能只重跑失败那条。

失败先分类，再动手：

| 情况 | 处理 |
|---|---|
| 契约确实写漏或写错 | 按提示补齐，重跑 |
| 接口确属合理特例（如业务配置入参包含 `app_id`/`app_key`、三方回调签名头、二进制流下载） | 保留与代码一致的真实契约；在项目 `project.json` 的 `validation_exceptions` 按 `(method, path, codes, reason)` 显式登记豁免并在交付说明写清原因 |
| 脚本发 `hint`（如 `BODY-005`/`BODY-006` 多媒体/表单、`AUTH-003` 响应凭据字段、`RESP-003` 二进制响应） | 回代码确认真实形态属实即可放行，不把只支持一种形态的接口强行凑成两种 |

**不许为了让脚本通过而改契约。** 补一个接口并不接受的 `application/json` 镜像，调用方按镜像传参会直接失败——这正是过去踩过的坑之一。

---

## Step 7 对账与交付

逐接口把 JSON 的 `properties` 与 Step 4 的清单对账：每个字段要么出现，要么逐条解释差异（`$hidden` 不输出、字段拆到别的接口按需查询）。**不允许静默缺失**，关联对象不许用空对象占位。

再确认四件事：

- 全局搜不到 `components`、`security`、`securitySchemes`、`$ref`、非 `200` 响应。
- 文件名能表达用户指定的全部范围。
- 旧文件没有残留路径或与新文件重复的路径。
- 路由清单与文件实际路径一一对应。

交付说明固定五要素：输出路径、覆盖的接口清单、请求示例位置、三脚本结果、仍无法从代码确认的缺口。

---

## 完成清单

- 范围清单八列齐全，写入前后各核对一次。
- 调用链追到响应构造处，不是只看了 Controller。
- 写之前建了响应字段清单，写之后逐条对账。
- 媒体类型按真实读取方式判定，没有补镜像。
- 三个脚本全过；有未通过项时已说明原因。
- 交付说明写了五要素，没有声称「已导入 Apifox」。

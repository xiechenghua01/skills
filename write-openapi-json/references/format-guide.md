# OpenAPI JSON 格式规范

本规范提炼自 `aero-manufacture-drone-operations.openapi.json`，用于保持后续接口文档结构一致。

## 顶层结构

固定使用以下结构和顺序：

```json
{
  "openapi": "3.1.0",
  "info": {
    "title": "业务范围或项目稳定名称",
    "description": "说明文档用途及包含范围",
    "version": "1.0.0"
  },
  "tags": [
    {
      "name": "业务模块"
    }
  ],
  "paths": {},
  "webhooks": {},
  "servers": []
}
```

- 不增加 `components`。
- 不增加鉴权、安全方案、公共参数、公共响应或公共模型。
- `info.title` 用于 Apifox 新建模块命名，批次导出时应保持稳定项目或模块名称，不拼入临时批次后缀。
- `info.description` 明确文档只包含用户指定范围；对外对接裁剪包可在其中补充测试环境地址与配套 `INTEGRATION.md` 指引。
- `info.version` 口径：维护源模块记录最近一次影响该模块内容的大版本（日常补漏不改），批次交付文件记录本批大版本号。

## 操作结构

每个接口使用以下字段顺序：

```json
{
  "summary": "简短接口名称",
  "deprecated": false,
  "description": "### 业务说明\n说明核心业务行为与权限范围（易混淆接口需补一句「不负责什么」，并指出对应接口）。\n\n### 使用场景与调用时机\n说明页面入口与触发时机；多入口、预检/配置类、含条件参数或软阻断字段的接口须列「入口 × 传参矩阵」及重调纪律。\n\n### 前置依赖\n- 说明前置接口或状态条件（无则写明无）。\n\n### 参数校验与异常分支\n- 提取 Request 校验错误、Service 业务异常码，以及 HTTP 200 业务软阻断（如 can_create=false / block_code）前端处理方式。",
  "tags": [
    "业务模块"
  ],
  "parameters": [],
  "requestBody": {},
  "responses": {
    "200": {}
  }
}
```

- `tags[0]` 永远保留为业务分类目录（支持 `/` 分隔多级目录）；大版本批次标签（如 `v1.6.3.2`）仅允许保留旧版并**追加在 `tags[0]` 之后**，不得替换第一位，也不因日常查缺补漏追加版本标签。
- `deprecated` 为布尔值：正常接口为 `false`；确定废弃且处于过渡期的接口设为 `true`，并在 `description` 增加 `### 废弃说明` 小节写明废弃版本与替代接口。
- `description` 按四段式固定 Markdown 小节组织（`### 业务说明`、`### 使用场景与调用时机`、`### 前置依赖`、`### 参数校验与异常分支`，废弃时加 `### 废弃说明`），兼顾前端接入、测试验证与“只写 `200` 响应”结构；`### 使用场景与调用时机` 采用**按接口复杂度分层策略**（由 `validate_openapi.py` 的 `DESC-001` `hint` 提醒）：
  - **普通单入口接口**（简单列表、详情、提交、开关）：1-2 句写清页面入口与调用时机即可，不写冗余矩阵。
  - **高复杂度接口**（多入口聚合、预检/配置类如 `createOptions`、`responses` 含 `can_*` / `block_code` / `block_reason` / `allowed_types` / `forced_type` 等软阻断字段，或存在跨参数互斥条件）：必须写清① **入口 × 传参矩阵**、② **调用与重调时机**（如切换某参数必重调、不可缓存）、③ **不负责什么与关联数据源接口**（如「不是全量下拉源，下拉请调 `/drone/index`」）、④ 在 `### 参数校验与异常分支` 明确 **HTTP 200 业务软阻断前端处理方式**（如 `can_create=false` 属业务阻断而非请求报错，按 `block_code` / `block_reason` 提示或跳转）。
- GET 参数内联到 `parameters`。
- POST、PUT、PATCH、DELETE 的 JSON Body 内联到 `requestBody`。
- 没有请求体时省略 `requestBody`，没有查询或路径参数时仍保留空的 `parameters`。
- 不写 `operationId`、公共参数引用或公共响应引用。
- `summary` 会成为 Apifox 里的接口名（优先级 `summary` > `operationId` > 路径），所以它必须是人能读的业务名，不能是 Controller 方法名或英文动词短语。
- 可选扩展元信息（仅用于内部协作与 Apifox 同步，对外脱敏导出时自动剥离）：
  - `x-apifox-status`：生命周期状态枚举，仅允许 `developing`（开发中）、`integrating`（联调中）、`testing`（测试中）、`released`（已发布）、`deprecated`（将废弃）、`exception`（有异常）、`obsolete`（已废弃），且需与 `deprecated` 布尔值自洽（`OP-009`）；
  - `x-apifox-maintainer`：非空字符串（`OP-010`），填写接口开发者对应的 Apifox 团队昵称/用户名。

## 参数格式

```json
{
  "name": "status",
  "in": "query",
  "description": "航空器启用状态：0-禁用，1-启用",
  "required": false,
  "example": 1,
  "schema": {
    "type": "integer",
    "enum": [
      0,
      1
    ]
  }
}
```

- 参数类型、边界、默认值、数组序列化方式必须来自 Request 或实际解析代码。
- 状态描述包含字段业务名称和完整枚举含义；若参数受其他参数影响存在**跨参数组合条件或早退拦截**（例如“自主入口不传 `drone_id` 时返回 `block_code=drone_required` 且 `candidate_drones` 为空”），必须在参数 `description` 中写明该组合条件与不传时的真实行为。
- 参数 `schema` 若声明了 `enum`，`example` 必须严格落在 `enum` 内且类型一致（`ENUM-001` error），`description` 须解释全部非空枚举值（`ENUM-002` hint）且不能只写通用词（`PARAM-006` hint）。

## 请求体格式

```json
{
  "required": true,
  "content": {
    "application/json": {
      "schema": {
        "type": "object",
        "properties": {
          "id": {
            "type": "integer",
            "minimum": 1,
            "description": "资源ID",
            "example": 1
          }
        },
        "required": [
          "id"
        ]
      },
      "example": {
        "id": 1
      }
    }
  }
}
```

- 使用内联 schema，不使用 `$ref`。
- 先按接口真实读取参数的方式确定媒体类型：JSON body 用 `application/json`，文件/表单上传用 `multipart/form-data`（见下节）。不为了通过校验声明接口不接受的媒体类型；判定方法与冲突处理见本文《媒体类型判定》。
- 校验相关的描述从 Request、Service 实际代码提炼，写清真实校验条件与失败提示；可空字段、数组字段写清 `null`、空数组、缺省在新增与编辑场景下的差别。
- 条件必填可以使用 OpenAPI 3.1 的 `if`、`then`、`allOf`。
- 多个典型请求场景时，媒体类型级可以用 `examples` 命名多组；字段级一律用单值 `example`，不要写成数组形式（理由见《为什么这样约束》）。
- `schema.properties` 中的每个请求字段必须有中文 `description` 和字段级 `example`；媒体类型级 `example` 必须覆盖全部字段，包括可选字段。
- 媒体类型级 `example` 用于 Apifox/Swagger UI 直接展示完整传参；不能只写字段结构而省略完整请求示例。
- 完整示例必须位于 `content.application/json.example`，不能放在 `requestBody.example`，也不能用 `schema.example` 替代。
- `parameters` 只放 query/path 参数；不要把 JSON Body 字段复制到 `parameters`。`parameters: []` 只表示接口确实没有 query/path 参数，不能表示遗漏了 `requestBody`。

## 媒体类型判定

写 `requestBody` 之前，先沿路由 → Controller → Request → Service 确认接口**真实怎么接收参数**，再决定声明哪种媒体类型。

| 代码里的迹象 | 应声明的媒体类型 |
|---|---|
| Request 定义了 `rules()`/`scene()` 的字段规则，Controller 用 `$request->input()` / `validated()` | `application/json` |
| Controller 用 `$request->file()` / `$request->hasFile()`（含 `prepareForValidation()` 把 `json_data` 字符串先解包后再校验的表单+文件场景） | `multipart/form-data` |
| 明确按 OAuth2/标准表单约定读取键值对（`application/x-www-form-urlencoded`） | `application/x-www-form-urlencoded`（格式与 `application/json` 同样要求内联 `object` schema、中文说明、字段级及媒体类型级 `example`） |
| 直接读 `php://input` 原始流 | 纯二进制，按真实情况声明 |

三条纪律：

1. **接口真实同时支持多种形态时才同时声明多种**，并在 `description` 里说明各形态的字段差异；校验脚本会逐一验证每种已声明的媒体类型；只支持一种就只写一种。
2. **不为了通过校验补 `application/json` 镜像**。接口不接受 JSON 请求体时，镜像会让调用方按错误方式传参并直接失败。这是已发生过的事故，见 pitfalls 第 7 条。
3. **脚本报错或提示时先分类再动手**：是契约写漏/写错，就修契约；脚本对 `application/x-www-form-urlencoded`、多形态或响应凭据字段发出 `hint` 时回代码核对即可；接口确属合理特例（如业务配置实体的 `app_id`/`app_key` 入参、三方回调签名头、二进制响应），保留与代码一致的真实契约并在 `project.json` 的 `validation_exceptions` 逐条登记。

判定依据不明确时，在交付说明里写出判断过程和代码出处，不要凭接口名猜。

---

## multipart 上传请求体

Controller 通过 `$request->file(...)`、`$request->hasFile()` 等读取文件、Request 未定义 JSON body 规则时，接口属于 multipart 上传，请求体声明为 `multipart/form-data`。这类接口通常按下面的结构写：

```json
{
  "required": true,
  "content": {
    "multipart/form-data": {
      "schema": {
        "type": "object",
        "properties": {
          "file": {
            "type": "string",
            "format": "binary",
            "description": "上传的 PDF 资格证明文件，必填，仅接受 PDF 格式，单个不超过 10MB，超出时提示 文件大小超出限制",
            "example": "qualification-certificate.pdf"
          },
          "remark": {
            "type": [
              "string",
              "null"
            ],
            "description": "文件备注，说明文件用途或有效期等附加信息，可选，不传或传 null 时不记录备注",
            "example": "2026 年度资质审核用"
          }
        },
        "required": [
          "file"
        ]
      },
      "example": {
        "file": "qualification-certificate.pdf",
        "remark": "2026 年度资质审核用"
      }
    }
  }
}
```

这是这类接口的常见写法参考，不是唯一强制模板；字段集合、校验规则以代码实际读取为准：

- `requestBody.required: true`，`schema.type: object`；`schema.required` 与 Request 校验规则对应：Request 中声明必填的字段（如文件字段的 `required` 规则）列入 `required`，条件必填在字段 `description` 写清触发条件。
- 文件字段使用 `type: "string"` + `format: "binary"`；多文件上传使用 `type: "array"`，并在 `items` 内声明 `type: "string"` + `format: "binary"`。
- 文件字段的中文 `description` 写清字段业务名称、允许的文件类型、大小上限、是否必填，以及超限或类型不符时的真实失败提示；从 Request、Service 代码提炼，不凭印象编写校验条件。
- 文件字段的字段级 `example` 使用符合规则的文件名（含扩展名），不使用二进制内容、加密值或真实敏感文件。
- 除文件外的普通表单字段（如备注、场景标识、关联 ID）一并写入 `properties` 并给出中文说明和字段级 `example`，`required` 按真实规则。
- 媒体类型级 `example` 是完整表单对象，放在 `content["multipart/form-data"].example`，字段集合与 `schema.properties` 一致，包括可选字段；文件字段的示例值用文件名。
- 这类接口通常只声明 `multipart/form-data`；接口真实不接受 JSON 请求体时不补 `application/json` 镜像，理由见本文《媒体类型判定》与 pitfalls 第 7 条。

## 响应格式

只保留 `200`。返回业务数据的接口必须完整描述响应封装和 `data`：

```json
{
  "200": {
    "description": "成功",
    "content": {
      "application/json": {
        "schema": {
          "type": "object",
          "properties": {
            "code": {
              "type": "integer",
              "const": 200,
              "description": "HTTP业务响应码"
            },
            "trace_id": {
              "type": "string",
              "description": "请求链路ID"
            },
            "message": {
              "type": "string",
              "description": "响应消息"
            },
            "data": {
              "type": "object",
              "description": "接口真实返回数据",
              "properties": {}
            }
          },
          "required": [
            "code",
            "trace_id",
            "message",
            "data"
          ]
        }
      }
    }
  }
}
```

只返回空数据的操作接口也必须内联 schema，可以同时保留完整响应 example：

```json
{
  "200": {
    "description": "成功",
    "content": {
      "application/json": {
        "schema": {
          "type": "object",
          "properties": {
            "code": {
              "type": "integer",
              "const": 200,
              "example": 200,
              "description": "HTTP业务响应码，成功固定为 200"
            },
            "trace_id": {
              "type": "string",
              "description": "请求链路ID"
            },
            "message": {
              "type": "string",
              "description": "响应消息"
            },
            "data": {
              "type": "array",
              "description": "操作接口无业务数据，固定返回空数组"
            }
          },
          "required": [
            "code",
            "trace_id",
            "message",
            "data"
          ]
        },
        "example": {
          "code": 200,
          "trace_id": "01J00000000000000000000000",
          "message": "成功",
          "data": []
        }
      }
    }
  }
}
```

## 字段完整性

- 从最终响应构造处开始反向追踪，不能只看 Controller 的表面返回。
- 展开分页元数据、列表元素、详情对象、关联对象和最新记录等嵌套数据。
- `required` 表示响应对象一定出现该字段；字段值可为 `null` 时仍可列入 `required`，并把类型声明为可空。
- 动态数组确实无固定结构时才使用空的 `items: {}`；能从代码确定结构时必须展开。
- 只要代码、Model、Resource 或 Request 能确定数组项结构，就禁止使用空 `items: {}`；例如附件要展开路径、大小、上传时间，等级选项要展开 `value`、`label`。
- 请求和响应对象的每个实际字段都要有中文 `description`；字段说明应包含业务含义、单位、格式、枚举、长度、可空和条件必填信息。
- 示例值必须符合代码校验规则，不能使用加密值、摘要、Token 或真实敏感数据；声明了 `enum` 的字段，其 `example` 必须严格落在 `enum` 取值范围且类型一致（`ENUM-001` error），例如 `bool` 的 `True` 不得匹配 `int` 的 `1`。
- **有限集合业务码强制写 `enum`**：代码可穷举的状态、类型、来源、阻断码（如 `block_code`、`status`、`type`、`category`）必须写入 schema `enum` 数组并在 `description` 中逐项列出中文含义，不得遗漏 `null`、未知或历史兼容值，也不得保留代码已删除的旧枚举值（`ENUM-002` hint 检查 `description` 是否覆盖所有枚举取值）；只有真正开放自由扩展的外部透传码才允许仅在 `description` 列举。
- **条件赋值字段写清分支语义**：凡由多条 `if/else` 或早退分支决定返回结果的字段（如 `candidate_drones`、`forced_type`、`allowed_types`），必须在 `description` 中逐分支写明「什么入参/状态下为空、返回单条回显、还是返回候选全集」，严禁笼统概括或沿用旧设计稿描述。
- 时间戳写清秒或毫秒；金额、距离、时长等写清单位。
- 写响应 schema 前，先建立**三类对账清单**：① 响应字段键名清单（Model `$fillable` / `$appends` / `$hidden` / `$casts`、关联 `select`、Resource/格式化附加字段、分页元数据）、② 业务码/枚举全集清单、③ 条件赋值与早退分支清单。写完后逐接口把 `properties`、`enum` 与条件说明同清单对账；`$hidden` 不输出、字段拆分到其他接口等差异必须逐条解释，不允许静默缺失。
- `200` 响应的每个字段、数组项、`additionalProperties` 动态映射值和 oneOf/anyOf/allOf 分支都必须有包含业务含义的中文 `description`，说明单位、枚举、可空等信息；不能只重复字段英文名，也不能只写"字段"等通用词。
- **动态键名映射对象（如 PHP 以区域 ID 或日期为 key 的关联数组）**：使用 `type: "object"` + `additionalProperties` 明确值结构并写清键语义和值字段说明；禁止只写空 `{}`。
- **异构响应封装特例（如 OAuth2 令牌端点、第三方回调协议、直接返回二进制流的文件下载）**：必须忠实还原真实返回字段结构（例如 OAuth2 直接平铺 `access_token`，回调按对方协议返回状态字段，文件流声明 `schema: {"type": "string", "format": "binary"}`），不得硬套业务系统的 `{code, trace_id, message, data}`。
- 有 `const` 的字段必须带 `example`，且 `example` 的类型和值与 `const` 完全一致；例如 `const: 200` 时 `example` 必须是整数 `200`，不能是字符串 `"200"`。
- `200` 响应必须内联 `schema`；只写媒体类型级 `example` 而不写 `schema` 属于缺失，无法导入字段结构。
- **单接口逼近 96 KiB（`98,304 B`）上限的收敛原则**：遇到数百字段的超宽遥测/日志查询接口时，优先精简冗余的跨字段复制文本与超长重复套话，绝不删减任何真实返回字段；若孤立为单文件单接口仍超限，在 `audit` 下视为 `[SINGLE-OP-EXCEED]` 可解释例外。

## 文件命名

使用业务语义明确的英文 kebab-case：

```text
<system-or-domain>-<resource-or-capability>-<operation-set>.openapi.json
```

规则：

- 合并同一业务域的相关接口，使用能覆盖全部接口的最小上位概念。
- 只有一个接口时可用“领域 + 动作”，例如 `drone-detail.openapi.json`。
- 不把 HTTP 方法、日期、开发者姓名或 `new`、`final` 写入文件名。
- 范围跨多个无关业务域时先请求拆分，不制造含糊的大文件名。

## 可空、必填、缺省是三件事

| 概念 | 由谁表达 | 回答的问题 |
|---|---|---|
| 是否必填 | `required` 数组 | 这个字段必须出现吗 |
| 是否可为 null | 类型数组，如 `["string", "null"]` | 出现时值可以是 null 吗 |
| 缺省行为 | `description`（必要时加 `default`） | 不传时按什么处理 |

三者混用是最常见的描述错误：把「可以不传」写成「可空」，或把「可空」写成「非必填」。三者都要分别声明，并写清新增与编辑场景的差别，以及**跨参数条件组合下的缺省/早退行为**——例如「新增时不传按 0 处理，编辑时传 null 表示清空，编辑时不传表示不修改」，又如「不传 `flight_plan_id` 走自主入口时若再不传 `drone_id`，直接命中 `drone_required` 早退且 `candidate_drones` 为空」。

---

## 文件与编码

- UTF-8，**不带 BOM**：带 BOM 会让 JSON 解析器直接抛 `Unexpected UTF-8 BOM`。
- 两空格缩进，**文件末尾保留一个换行**。
- 不允许尾随逗号，不允许 Tab 缩进——严格解析会直接拒绝，报错信息通常不指向根因。

---

## 为什么这样约束

三条冻结决策，被质疑过多次，结论已定：

| 约束 | 理由 |
|---|---|
| 不写 `components` / `$ref`，字段全部内联 | 每份契约按业务域独立维护、独立导入；抽公共模型会让单文件失去自解释性，也让「哪份文件覆盖哪些接口」变模糊 |
| 只写 `200` 响应 | 契约的用途是导入 Apifox 生成接口条目，错误码由实现侧业务约定表达；写进契约只会与真实行为脱节 |
| 字段级示例用单值 `example`，不用 `examples` 数组 | 3.1 把 `schema.example` 标为 deprecated、推荐 `examples` 数组，但现行契约已按 `example` 全量导入验证；换数组的导入效果未验证，收益为零、风险非零 |

要动这三条，先做一次真实导入验证，再同步修改本文件与 pitfalls 的冻结决策，不要只改一处。

---

## 禁止项

- `components`
- `schemas` 独立模型区
- `$ref`
- `security`、`securitySchemes`
- Authorization、Token、AppId、AppKey、sign 等鉴权参数
- 除 `200` 外的任何响应状态
- 用户未指定范围内的接口

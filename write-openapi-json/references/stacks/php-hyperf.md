# 技术栈追码适配器：PHP / Hyperf / Laravel

> 本文件作为 `project.json` 中 `stack: "php-hyperf"`（或 Laravel 系项目）的追码适配器。
> 其他技术栈（如 `python-fastapi`、`go-gin`、`java-spring`、`ts-nestjs`）遵循同一条**通用追码契约**，只替换具体语法落点。

## 通用追码五步核对点（跨语言适用）

无论项目使用哪种语言，生成或校准任意接口前都必须追齐五件事：
1. **路由与路径参数**：确认 HTTP 方法、完整原始路径（保留大小写）及路径参数类型/约束。
2. **入参来源与媒体类型**：真实读取 Query、Path、JSON Body、Multipart 还是 Raw Stream。
3. **参数校验与失败提示**（面向测试消费）：提取必填、条件必填、跨参数组合规则、枚举范围、长度/上下限及真实拦截报错文案。
4. **前置依赖、业务码全集与软阻断**（面向前端与测试消费）：梳理前置状态要求、Service 抛出的业务异常码/提示、所有有限业务码/枚举赋值点，以及 HTTP 200 业务软阻断（如 `can_create=false` + `block_code`）与早退 `return` 分支。
5. **最终响应序列化形态**：追到最终返回体构造处，而非停在 Controller 方法名或表面 return；同时区分技术行为与 UI 入口口径（不凭后端参数分支编造页面入口）。

---

## PHP / Hyperf / Laravel 具体追踪路径

| 要写的内容 | 追到哪里 |
|---|---|
| 路由与路径参数 | 路由定义文件（`config/routes.php` 或控制器注解 `#[Controller]` / `#[GetMapping]` / `#[PostMapping]`） |
| 请求字段与校验提示 | Controller → Request 的 `rules()`、`scene()`、`messages()`、`validated()` → Service 实际读取的 `$request->input()` / `$request->all()` |
| 媒体类型判定 | 有 `rules()`/`scene()` 且读取 `input()`/`validated()` → `application/json`；Controller 用 `$request->file()` / `$request->hasFile()` 且无 JSON 规则 → `multipart/form-data`；读取 `php://input` → 按原始流声明 |
| 响应字段与嵌套结构 | Service 返回值 → Model 的 `$fillable` / `$appends` / `$hidden` / `$casts` → 关联关系 `with()` / `select()` 列 → Resource / 格式化方法 → 统一响应封装 → 分页器元数据 |
| 业务码枚举、软阻断与异常分支 | Service 与 Validator 中的条件判断、`throw new BusinessException(...)`、失败错误码与提示文案；全局搜索 `block_code` / `status` / `type` 等全部赋值点、早退 `return` 分支与 HTTP 200 软阻断字段 |

## PHP 项目追踪必查的四类实战细节

写请求与响应 `schema` 前，除先列清单外还须逐项核对以下四类高频真实形态：
1. **`$hidden` 字段**：Model 存在但序列化时不输出，须在清单登记原因，避免对账时误判漏写或误写入契约。
2. **Resource / 格式化重命名字段**：数据库列名与实际输出 JSON key 不一致时，以实际输出 key 为准；**以 `area_id`、日期等为动态 key 的 PHP 关联数组**（`array_column(..., null, 'id')`、`keyBy()` 等）在 JSON 中序列化为对象而非数组，应声明为 `type: "object"` + `additionalProperties`（含中文说明），不要错写成 `array`。
3. **FormRequest `prepareForValidation()` 与双形态/导出接口**：
   - 先查 `prepareForValidation()`：若上传表单里的某字符串字段（如 `json_data`）在校验前被 `json_decode` 拆解校验、且接口同时读取 `$request->file()`，仍属于 `multipart/form-data`（并在该字段说明中写清 JSON 字符串格式与子键校验规则）；
   - `export*` 导出接口不要凭名字猜二进制下载流：须确认代码究竟是生成 `.xlsx` 后返回 `{code, message, data: {url}}` 标准 JSON，还是直接输出文件响应流（`download()` / `application/octet-stream`）。
4. **按场景裁剪与“入站路由 vs 出站外调”边界**：
   - 同一 Model 在列表与详情、或不同 `scene` 下返回列不同，须分别核对；多分支并行开发时应核对对应版本特性分支，避免遗漏未合入分支的新增字段；
   - Service 中通过 `Guzzle` / `Http` 主动请求外部网关/三方平台（如推送回调、拉取 token、上传媒体到三方）的代码属于**出站客户端调用**，不与本系统暴露在 `routes.php` 的入站 API 混写在同一份服务接口契约中。
5. **预检/多入口聚合接口与防御分支边界**：
   - 类似 `createOptions`、`precheck` 的多分支聚合方法，往往在入口处初始化空数组并在多处条件分支里按场景填充或早退返回（如未传 `drone_id` 直接返 `block_code=drone_required` 且候选列表保持 `[]`）。追码时必须逐条列出所有早退与填充分支，再写清每个条件字段在不同入口下的真实语义；
   - 代码里同时支持某些参数组合（例如历史兼容或防御分支），**不等于产品端存在对应的 UI 入口**；必须与最新产品/交互文档交叉核对，有疑义立即向用户确认。

---

## 其他技术栈拓展指引

新增非 PHP 项目时，可在 `references/stacks/<stack>.md` 新增对应追码说明并在 `project.json` 的 `"stack"` 字段声明：
- **Python (`python-fastapi`)**：追踪 APIRouter 装饰器、Pydantic `BaseModel`（`Field`、validator、枚举）、`Depends` 前置依赖与 `HTTPException`/业务异常处理器。
- **Go (`go-gin` / `go-kratos`)**：追踪 Router 注册、Bind struct tag（`json`/`form`/`binding`）、自定义 validator 与统一 Response/Error 封装函数。
- **Java (`java-spring`)**：追踪 `@RequestMapping`、`@Valid`/`@Validated` DTO、`@JsonProperty`/`@JsonIgnore`、全局 `@RestControllerAdvice` 异常映射。
- **TypeScript (`ts-nestjs`)**：追踪 Controller 装饰器、DTO (`class-validator` / `zod`)、Interceptor 响应包装与 ExceptionFilter。

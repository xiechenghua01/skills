# 技术栈追码适配器：PHP / Hyperf / Laravel

> 本文件作为 `project.json` 中 `stack: "php-hyperf"`（或 Laravel 系项目）的追码适配器。
> 其他技术栈（如 `python-fastapi`、`go-gin`、`java-spring`、`ts-nestjs`）遵循同一条**通用追码契约**，只替换具体语法落点。

## 通用追码五步核对点（跨语言适用）

无论项目使用哪种语言，生成或校准任意接口前都必须追齐五件事：
1. **路由与路径参数**：确认 HTTP 方法、完整原始路径（保留大小写）及路径参数类型/约束。
2. **入参来源与媒体类型**：真实读取 Query、Path、JSON Body、Multipart 还是 Raw Stream。
3. **参数校验与失败提示**（面向测试消费）：提取必填、条件必填、枚举范围、长度/上下限及真实拦截报错文案。
4. **前置调用依赖与关键业务异常分支**（面向测试消费）：梳理前置状态要求、Service 抛出的业务异常码/提示及权限定界。
5. **最终响应序列化形态**：追到最终返回体构造处，而非停在 Controller 方法名或表面 return。

---

## PHP / Hyperf / Laravel 具体追踪路径

| 要写的内容 | 追到哪里 |
|---|---|
| 路由与路径参数 | 路由定义文件（`config/routes.php` 或控制器注解 `#[Controller]` / `#[GetMapping]` / `#[PostMapping]`） |
| 请求字段与校验提示 | Controller → Request 的 `rules()`、`scene()`、`messages()`、`validated()` → Service 实际读取的 `$request->input()` / `$request->all()` |
| 媒体类型判定 | 有 `rules()`/`scene()` 且读取 `input()`/`validated()` → `application/json`；Controller 用 `$request->file()` / `$request->hasFile()` 且无 JSON 规则 → `multipart/form-data`；读取 `php://input` → 按原始流声明 |
| 响应字段与嵌套结构 | Service 返回值 → Model 的 `$fillable` / `$appends` / `$hidden` / `$casts` → 关联关系 `with()` / `select()` 列 → Resource / 格式化方法 → 统一响应封装 → 分页器元数据 |
| 业务异常分支 | Service 与 Validator 中的条件判断、`throw new BusinessException(...)`、失败错误码与提示文案 |

## PHP 项目响应字段清单必记三类特例

写响应 `schema` 前先列清单，明确标记以下三类字段：
1. **`$hidden` 字段**：Model 存在但序列化时不输出，须在清单登记原因，避免对账时误判漏写或误写入契约。
2. **Resource / 格式化重命名字段**：数据库列名与实际输出 JSON key 不一致时，以实际输出 key 为准。
3. **按场景裁剪的字段**：同一 Model 在列表与详情、或不同 `scene` 下返回列不同，须分别核对。

---

## 其他技术栈拓展指引

新增非 PHP 项目时，可在 `references/stacks/<stack>.md` 新增对应追码说明并在 `project.json` 的 `"stack"` 字段声明：
- **Python (`python-fastapi`)**：追踪 APIRouter 装饰器、Pydantic `BaseModel`（`Field`、validator、枚举）、`Depends` 前置依赖与 `HTTPException`/业务异常处理器。
- **Go (`go-gin` / `go-kratos`)**：追踪 Router 注册、Bind struct tag（`json`/`form`/`binding`）、自定义 validator 与统一 Response/Error 封装函数。
- **Java (`java-spring`)**：追踪 `@RequestMapping`、`@Valid`/`@Validated` DTO、`@JsonProperty`/`@JsonIgnore`、全局 `@RestControllerAdvice` 异常映射。
- **TypeScript (`ts-nestjs`)**：追踪 Controller 装饰器、DTO (`class-validator` / `zod`)、Interceptor 响应包装与 ExceptionFilter。

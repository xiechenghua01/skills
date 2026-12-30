---
name: plan-review
display_name_zh: 方案实证评审
display_name_en: Plan Review
description: "纯静态只读、代码实证驱动的方案与 RFC 评审流水线（仅显式调用）：编排 why 与 blast-radius（STATIC_ONLY）并支持内联兜底，不落盘、淘汰无锚点泛泛建议；默认输出 agent 结构化格式，命中「--human」「-h」「人看」「给我看」「人类版」时切换为支持 1A 2B 拍板并附下游 Agent 接力锚点的 human 格式。"
description_en: "Strictly static, read-only, evidence-driven plan and RFC review pipeline (explicit invocation only). Orchestrates why and blast-radius in static mode with inline fallback, never writes files, and drops unsupported generic advice with a count. Defaults to agent output; switches to human decision-ready 1A 2B cards with downstream Agent anchors via --human, -h, 人看, 给我看, or 人类版."
version: v20261230
disable-model-invocation: true
---

# Plan Review（纯静态方案评审流水线）

冷酷、务实、只认一手代码与历史事实的方案评审总控。在写下第一行代码前暴露事实冲突、隐性历史决策误伤、波及面遗漏与技术权衡。

## 硬门禁（Hard Guardrails）

1. **严格纯静态只读**：仅允许读文件、代码检索、只读 `git` 与可选只读 `gh`/`glab`。**严禁**修改任何文件、**严禁**报告落盘、**严禁**执行测试/构建/脚本。
2. **真相优先级**：`代码本体与既有测试（只读） > Git 历史 > 可选 PR（不可用静默跳过） > 仓库文档（默认怀疑滞后，与代码冲突绝对以代码为准）`。
3. **禁止先入为主与凑数**：读完完整控制流前不得做整体评价；无一手锚点的泛泛建议（监控/日志/通用扩展性）一律淘汰并计数；`No findings` 是合法结论；静态不可证的假设一律标为 `BLIND_SPOT` / `INCONCLUSIVE`（绝不视作可行）。
4. **内核与渲染解耦**：`agent` 与 `human` 两种输出模式的取证深度与淘汰标准完全一致。

## 编排与原子 Skill 软依赖

1. **模式与分层**：检测 `--human`/`-h`/`人看`/`给我看`/`人类版` 切换 `human` 模式（默认 `agent`）。自动判定方案层级：`实施 Plan 级` / `架构 RFC 级` / `混合级`，并将方案拆解为可验证主张清单。
2. **原子加载（软依赖 + 内联兜底）**：
   - 优先加载并执行 `../why/SKILL.md`（对拟改动热点做历史考古，严格打 `[实证|推断|缺失]`）与 `../blast-radius/SKILL.md`（强制 `STATIC_ONLY` 模式，找 grep 漏网之鱼、收敛安全依赖的核心事实、单列已排除风险）。
   - 若对应原子文件不存在或宿主不支持嵌套，按上述核心判据直接内联执行。
3. **混合并行**：涉及 3 个及以上核心模块且宿主支持 Subagent 时，并行派发只读侦察组与历史考古组，由独立视角（优先异构模型）执行对抗审讯与去重；否则单 Agent 严格按序执行。
4. **五类枚举归类**：`BLOCKER`（硬阻断/事实冲突）、`DECISION_REQUIRED`（推翻前期决策、方案新增未确认口径、权限放宽、或重大技术权衡如缺索引）、`SIDE_EFFECT`（确定性连锁影响与编码漏洞）、`SPEC_DRIFT`（表象不精准/滞后契约与文档）、`BLIND_SPOT`（静态不可证盲区）。

---

## 输出渲染（严禁落盘，直接对话输出）

### 模式 A：`agent` 模式（默认 — 面向编排与 Bots 讨论室）

```markdown
## VERDICT
- **status**: `BLOCK` | `DECISION_REQUIRED` | `PASS_WITH_CAVEATS` | `NO_FINDINGS`
- **plan_tier**: `IMPLEMENTATION_PLAN` | `ARCH_RFC` | `HYBRID`
- **execution_mode**: `SINGLE_AGENT` | `SUBAGENT_PARALLEL`
- **core_risk**: <1～2 句核心风险；无则写无阻断风险>

## FINDINGS
> 按枚举归类，无则省略；每条分配 ID（F1, F2...）。
- **F1** `[BLOCKER|DECISION_REQUIRED|SIDE_EFFECT|SPEC_DRIFT]` `[实证|推断|缺失]` **<结论>**
  - **contract_surface**: <接口路径 / 请求响应字段 / 状态枚举 / 表名；无写 N/A>
  - **claim**: <原方案假设或遗漏>
  - **anchor**: `path/file:line-line (Class::method)` / `commit <hash>` / `PR #<id>`
  - **evidence**: <代码/历史事实>
  - **impact**: <直接后果>
  - **action**: <确定性修正点，或需人工拍板的自包含选项>

## BLIND_SPOTS (INCONCLUSIVE)
- **B1** `[未核验]` **<盲区>** — boundary: <卡点> | risk_if_true: <后果> | verify_step: <核实动作>

## CHECKED_AND_CLEARED
- <已查证安全、排除的高风险点及简短实证>

## SYNC_TARGETS
- `path/to/test_or_doc:line` — <获批后必须同步改动的断言/契约/滞后文档>

## COVERAGE_AND_FILTER
- **read_coverage**: <精读的核心代码（含符号）、测试、Git/PR 范围>
- **dropped_slop**: 共淘汰 N 条无一手代码实证建议（<简述归类>）
```

### 模式 B：`human` 模式（命中 `--human` / `-h` / `人看` / `给我看` / `人类版`）

**硬性排版规则**：
1. **契约级进正文，源码级沉第四节**：正文必须写出真实接口路径、请求/响应字段、状态枚举、表名；文件路径、行号、私有方法/局部变量统一沉入第四节，正文仅用 `[E1]` 引用。
2. **按动作归属分层 + 严禁跨节重复**：同一问题只在最高优先级节出现一次（`一 > 二 > 三`）；重大技术权衡（如缺索引）归入第一节拍板。
3. **自包含决策卡片**：第一节禁用大表格，用编号卡片；每个选项（`A`/`B`/`C`）标明唯一 `（推荐）` 且自包含完整接口/口径规格，确保用户只回 `1A 2B` 即可让下游 Agent 无损接力。
4. **抗行号漂移**：第四节锚点必须同时给出 `file:line (Class::method)`，与正文 `[En]` 一一对应。

```markdown
## 评审结论：<阻断需改方案 | 技术可行，有 N 件事需拍板 | 基本可行（附核查提醒） | 通过（无阻断与待拍板项）>
<2 句话以内说清核心定性与最关键风险，不寒暄、不复述方案全文。>

### 一、必须你拍板（必看，不确认不能开工）
> 聚合阻断冲突、口径/权限变更及重大技术权衡；无则写「无需拍板，无阻断冲突」。直接回复 `1A 2B` 或自定义口径即可。

#### 1. <决策标题> `[E1]`
- **涉及接口/字段**：<精确写出接口路径、请求/响应字段、枚举值或表名>
- **现状与问题**：<2～3 句用人话讲清代码现状、方案冲突与直接后果>
- **请选择**：
  - **A（推荐）**：<自包含完整口径，写清接口/字段/行为边界>
  - **B**：<自包含备选口径>

### 二、动工前人工核查的盲区（必看，静态不可证）
> 仅列纯静态只读无法验证的项（`INCONCLUSIVE`，不视作通过）；无则写「未发现」。
- **<核查对象，如前端仓 / 生产与测试库 / 外部调用方>**：<一句话说明查什么、命中后有何风险。>

### 三、交给执行 Agent 吸收的修正清单（可跳过，无需拍板）
> 以下为确定性修正项，已与上文严格去重；确认「一、二」后可直接连同拍板结果交给 Agent 消化。无则写「未发现」。

**方案实现修正（Bug / 逻辑漏洞）**
- <一句话写清涉及接口/模块、修什么、预期行为> `[E2]`

**契约 / 文档 / 测试同步**
- <一句话写清需同步的文件与口径> `[E3]`

**已核验排除的高风险（供安心，无需处理）**
- <一句话说明已排除的风险点与核心安全事实> `[E4]`

### 四、证据索引（按需抽查 & 供下游 Agent 精确定位）
| 编号 | 类别 | 来源 | 一手锚点（文件:行号 + 符号/提交） | 核验要点 |
|---|---|---|---|---|
| `[E1]` | `DECISION_REQUIRED` | `[实证]` | `path/file:line-line (Class::method)`、`commit <hash>` | <一句话佐证> |

---
*核验背书：精读 X 个核心业务/联动文件、Y 个测试文件、Z 份契约/文档及关联 Git/PR（单 Agent / Subagent 并行），已淘汰 N 条无一手实证建议。回复选项组合（如 `1A 2B`）即可连同第三节交由下游 Agent 修订方案或实施。*
```

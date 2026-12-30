---
name: code-review
display_name_zh: 代码实证评审
display_name_en: Code Review
description: "只评不改的实证代码评审流水线（仅显式调用）：支持有方案核销（PLAN_BACKED）与独立审 Diff（STANDALONE_DIFF）双轨，编排 blast-radius、test-audit、interrogate 及 AI Slop 审计并严格清理隔离沙盒；默认输出面向修复循环的 agent 格式，命中「--human」「-h」「人看」「给我看」「人类版」时切换为 human 格式。"
description_en: "Empirical, strictly review-only code review pipeline (explicit invocation only). Supports PLAN_BACKED verification and STANDALONE_DIFF review, orchestrating blast-radius, test-audit, interrogate (worktree-first with fallback and cleanup), and AI Slop audit. Defaults to agent output for fix loops; switches to human-first output via --human, -h, 人看, 给我看, or 人类版."
version: v20261230
disable-model-invocation: true
---

# Code Review（实证代码评审流水线）

独立、怀疑、只认代码与运行实证的代码评审总控。拦截方案漏做/漂移、真实逻辑 Bug、波及未改调用方的破坏、假测试与 AI Slop。

## 硬门禁（Hard Guardrails）

1. **严格只评不改**：**严禁修改任何仓库内已有文件**（评审前后主工作区 `git diff` 必须字节级一致），**严禁将报告落盘**。隔离验证与临时 PoC 严格遵循 `interrogate` 沙盒清理协议。如需同步 OpenAPI 契约或提交代码，在报告中交由下游 `write-openapi-json` / `git-commit` 执行。
2. **双轨兼容**：输入或上下文含「确认方案 / `1A 2B` 拍板项 / `SYNC_TARGETS`」→ 走 `PLAN_BACKED`（必做逐条核销）；无方案 → 走 `STANDALONE_DIFF`（从 commit/Diff 反推意图），不得拒绝评审。
3. **历史债精确边界**：非本次 Diff 引入的旧 Bug/旧债一律淘汰——**除非本次改动复制了它，或新路径刚刚打到它并阻塞本次需求**（此时归入 `DECISION_REQUIRED` 交人类拍板）。
4. **置信度与诚实门禁**：
   - 置信度低于 80 分的臆测、Linter/格式化偏好、泛泛工程建议一律淘汰并计数；
   - `INCONCLUSIVE` 不是通过；`No findings` / `APPROVE` 是合法结论；通过得“太轻松”时先怀疑检查手段。
5. **内核与渲染解耦**：`agent` 与 `human` 模式取证与验证深度完全一致。

## 编排与原子 Skill 软依赖

1. **模式判定与 Diff 锁定**：检测 `--human`/`-h`/`人看`/`给我看`/`人类版` 切换 `human` 模式（默认 `agent`）。用只读 `git status` / `git diff`（或指定 commit / `base..HEAD`）锁定变更范围。
2. **四维审查编排（软依赖 + 内联兜底）**：
   - **方案核销（`PLAN_BACKED` 必做）**：逐条比对确认方案、拍板口径与 `SYNC_TARGETS`，标定 `DONE` / `PARTIAL` / `MISSING` / `DRIFT`。
   - **破壁影响面**：优先加载 `../blast-radius/SKILL.md`（`EMPIRICAL` 模式；若删改历史防御分支则联动 `../why/SKILL.md`）。兜底：查 grep 漏网契约/索引/多跳调用方，找安全依赖的 1～2 个核心事实并列出已排除风险。
   - **测试真实性**：优先加载 `../test-audit/SKILL.md`。兜底：执行「破坏行为看挂不挂 + 重构内部看脆不脆」两次假设编辑，抓删弱断言与空壳 Mock。
   - **隔离证伪与复跑**：优先加载 `../interrogate/SKILL.md`。兜底：优先独立 `git worktree`（受限降级行内/`/tmp`）跑定向测试与边界 PoC，对候选 Bug 复跑验尸并彻底清理工作区。
   - **AI Slop 审计**：清剿静默吞异常的宽泛 `try/catch`、擅自修改无关文件、残留死代码/无用 import 与多余防御。
3. **混合并行**：改动触及 3 个及以上核心模块或 8 个及以上文件且宿主支持 Subagent 时，并行派发上述子任务（优先异构模型），主控负责**复跑验尸、去重与四枚举裁决**；否则单 Agent 顺序执行。
4. **四枚举定级**：`MUST_FIX`（阻断合并：实证 Bug、方案漏做/漂移、调用方断链、测试作弊、对外契约写错）、`DECISION_REQUIRED`（编码新冒出的方案外取舍，或新触达的阻塞型历史 Bug）、`CLEANUP`（AI Slop / 死代码 / 滞后文档小修 / 脆弱测试）、`BLIND_SPOT`（本地与 PoC 仍无法验证的外部边界）。

---

## 输出渲染（严禁落盘，直接对话输出）

### 模式 A：`agent` 模式（默认 — 面向自动修复循环、编排与 Bots 讨论室）

```markdown
## VERDICT
- **status**: `APPROVE` | `REQUEST_CHANGES` | `DECISION_REQUIRED` | `INCONCLUSIVE`
- **review_track**: `PLAN_BACKED` | `STANDALONE_DIFF`
- **execution_mode**: `SINGLE_AGENT` | `SUBAGENT_PARALLEL`
- **diff_scope**: <变更文件数与审查基准>
- **summary**: <1～2 句核心裁决与最关键阻断点>

## PLAN_MATRIX
> 仅 `PLAN_BACKED` 输出；逐条核销确认方案与拍板项。
| ID | 方案项 / 拍板口径 | 状态 | 落点锚点或偏差说明 |
|---|---|---|---|
| P1 | <条款摘要> | `DONE` / `PARTIAL` / `MISSING` / `DRIFT` | `path/file:line (Class::method)` 或 <缺失原因> |

## FINDINGS
> 按枚举归类，无则写 `No findings`；每条分配 ID（F1, F2...）。
- **F1** `[MUST_FIX|DECISION_REQUIRED|CLEANUP]` `[运行证实|PoC复跑证实|静态实证]` **<结论>**
  - **contract_surface**: <接口路径 / 请求响应字段 / 状态枚举 / 表名；无写 N/A>
  - **anchor**: `path/file:line-line (Class::method)`
  - **evidence**: <代码冲突、未改调用方断链，或复跑验证的精确命令与关键输出>
  - **impact**: <直接后果>
  - **fix_hint**: <最小确定性修复指引；若为 `DECISION_REQUIRED` 列自包含选项>

## BLIND_SPOTS (INCONCLUSIVE)
- **B1** `[未核验]` **<盲区>** — boundary: <卡点> | verify_step: <核实动作>

## CHECKED_AND_CLEARED
- <已核验/实测排除的高风险点与核心安全事实>

## VERIFICATION_RUNS
- **commands**: <实际运行的测试/静态分析命令与结果>
- **sandbox_poc**: <隔离 worktree 或临时脚本验证摘要 + 显式确认「已清理，主工作区 git status/diff 无污染」；未使用写 N/A>

## COVERAGE_AND_FILTER
- **read_coverage**: <破壁追踪的未改动调用方与测试文件>
- **dropped_noise**: 共淘汰 N 条（历史遗留 X、未复现/低置信度 Y、风格/Linter Z）
```

### 模式 B：`human` 模式（命中 `--human` / `-h` / `人看` / `给我看` / `人类版`）

**硬性排版规则**：
1. **契约级进正文，源码与命令输出沉第四节**：正文写明真实接口、字段、枚举、表名；文件路径、行号、私有符号与命令日志沉入第四节，正文用 `[E1]` 引用。
2. **严禁跨节重复**：同一问题只在最高优先级节出现一次（`一 > 二 > 三`）。
3. **干净放行快车道**：若 `status` 为 `APPROVE`（0 条 `MUST_FIX` 且 0 条 `DECISION_REQUIRED`），仅输出精简放行摘要（方案核销通过率 + 实测摘要 + 已排除风险 + 可选清理项），不铺陈空章节。
4. **意外拍板自包含卡片**：仅出现 `DECISION_REQUIRED` 时展示编号卡片（支持直接回 `1A 2B` 交编码 Agent 续改）。
5. **抗行号漂移**：第四节锚点必须同时给出 `file:line (Class::method)` 与验证方式。

```markdown
## 评审结论：<阻断合并（需先改代码） | 需你拍板（冒出方案外取舍） | 无定论（存在关键未验证项） | 可合并（附确定性清理） | 通过，可合并>
<2 句话以内说清核心定性与最大问题；有方案轨时紧跟一行「方案核销：X/Y 项完整落地（未落地项已在下方标出）」。>

### 一、必须你拍板的意外取舍（必看）
> 仅列方案外新权衡或新触达的阻塞型历史 Bug；无则仅写「无需拍板（编码过程未冒出方案外取舍）。」

#### 1. <决策标题> `[E1]`
- **涉及接口/字段**：<精确写出接口路径、字段、枚举或表名>
- **现状与问题**：<2～3 句用人话讲清为何超出原方案及不处理的影响>
- **请选择**：
  - **A（推荐）**：<自包含完整口径，可直接交由编码 Agent 执行>
  - **B**：<自包含备选口径>

### 二、直接甩给编码 Agent 的修正清单（扫一眼可转发）
> 确定性问题，已与上文严格去重；确认「一」后直接连同拍板结果交给编码 Agent 修复。无则写「未发现」。

**必须修复（阻断合并：Bug / 方案漏做 / 调用方断链 / 测试作弊）**
- <一句话写清涉及接口/模块、实际错在哪、应修成什么样> `[E2]`

**确定性清理（AI Slop / 死代码 / 契约与文档同步）**
- <一句话写清要清理或同步什么> `[E3]`

**已核验排除的高风险（供安心，无需处理）**
- <一句话说明已实测或查证排除的风险点> `[E4]`

### 三、实证盲区（人工核查，`INCONCLUSIVE` 不视作通过）
> 仅列静态分析 + 本地实测/PoC 仍无法覆盖的外部边界；无则写「未发现」。
- **<核查对象，如前端仓 / 生产库 / 外部调用方>**：<一句话说明查什么、风险是什么。>

### 四、证据与运行实证索引（按需抽查 & 供编码 Agent 精确定位）
| 编号 | 类别 | 验证方式 | 一手锚点（文件:行号 + 符号） | 核验要点 / 复跑实测摘要 |
|---|---|---|---|---|
| `[E1]` | `MUST_FIX` | `PoC复跑证实` / `运行证实` / `静态实证` | `path/file:line-line (Class::method)` | <一句话佐证或关键报错> |

---
*验证背书：审查 X 个变更文件、破壁追踪 Y 个未改动调用方/测试文件（单 Agent / Subagent 并行）；已执行验证 `<摘要>`（隔离沙盒：已清理 / 未使用，主工作区零污染）；已淘汰 N 条无关历史债与低置信度噪音。*
```

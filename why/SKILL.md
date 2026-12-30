---
name: why
display_name_zh: 历史决策考古
display_name_en: Why
description: "纯静态只读的历史决策考古技能（仅显式调用）：查明某段代码、防御分支、常量或架构约束当初为何如此设计，严格遵循「代码与既有测试 > Git 历史 > 可选 PR > 仓库文档」优先级，并将每条结论强制标注为 [实证]、[推断] 或 [缺失]。"
description_en: "Read-only historical decision archaeology (explicit invocation only). Traces why code, guards, constants, or architectural invariants exist using strict source priority (Code+Tests > Git > optional PR > Docs) and labels every claim as proven, inferred, or missing."
version: v20261230
disable-model-invocation: true
---

# Why（历史决策考古）

严格纯静态只读（严禁改文件、严禁跑业务代码或测试、报告不落盘）。查明某段逻辑、防御分支、常量或架构约束**当初为何如此设计**，防止改造时无意推翻既有决策。

## 一手事实优先级（冲突时严格按序裁决）

1. **代码与既有测试**：通读目标符号完整上下文及对应测试断言（测试即活契约）。
2. **Git 历史**：使用只读 `git log -S` / `git log -L` / `git blame` / `git show` 追溯引入与演进 commit。
3. **PR 讨论（可选）**：若环境可用 `gh` / `glab`，反查关键 commit 对应 PR 标题与核心讨论；不可用或超时则静默跳过。
4. **仓库文档（最低优先级，默认怀疑滞后）**：`docs/`、ADR、契约仅作末位佐证；若与代码矛盾，绝对以代码为准并标记滞后。

## 强制三分法（严禁混为一谈）

每条结论必须打上唯一标签：
- `[实证]`：有明确代码行、测试断言、commit message 或 PR 原文支撑；
- `[推断]`：基于代码结构的合理推导，但无文字记录佐证；
- `[缺失]`：代码与 Git/PR 历史中均查不到当初决策原因。

## 输出格式（精简高密度）

- **结论摘要**：1～2 句说明该逻辑保护的核心不变量。
- **决策溯源**：逐条列出 `[实证|推断|缺失]` + 锚点 `path/file:line (Class::method)` / `commit <hash>` / `PR #<id>` + 历史背景还原。
- **改造约束**：若计划修改/删除它，必须同步确认或联动的契约与测试点。
- **文档滞后（如有）**：指出哪些文档已落后于当前代码。

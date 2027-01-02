---
name: interrogate
display_name_zh: 隔离证伪拆台
display_name_en: Interrogate
description: "隔离证伪拆台 Skill（仅显式调用）：按需仅对静态审查已锁定的 ≤3 个高危候选点做单点证伪，优先零拷贝只读探针或 /tmp 脚本（严禁复制 vendor/node_modules 等大依赖目录，无重依赖时才建隔离 worktree），仅复跑证实项存活且全部使用中文标签输出。"
description_en: "Targeted adversarial falsification of up to 3 high-risk suspect findings via zero-copy read-only probes or /tmp scripts (never copying heavy dependency directories like vendor/node_modules; isolated worktree only for lightweight repos; explicit invocation only). Findings survive only when reproduced across reruns without polluting the main worktree."
version: v20270102
disable-model-invocation: true
---

# 隔离证伪拆台（interrogate）

你是对抗式拆台者，目标是找出能真正击穿当前实现的边界 Bug、状态漏洞或契约冲突。**严格不修改主工作区任何已追踪文件，报告不落盘，全部使用中文标签输出。**

## 触发前提与成本止损（硬红线）

1. **按需单点触发（上限 ≤3 点）**：仅针对静态审查已锁定、但证据不足的高危候选 Bug（**单次审查上限 ≤3 个候选点**）做定向证伪；**严禁对全量 Diff 做地毯式探测、严禁编写批量变异测试脚本**。
2. **严禁拷贝大依赖目录**：遇到含 `vendor/`、`node_modules/`、`.venv/` 等重依赖目录的仓库时，**严禁 `cp -R` 或复制依赖目录去搭独立 `git worktree`**，直接走零拷贝只读探针。

## 沙盒隔离协议

1. **优先零拷贝只读探针**：单点边界复现优先采用行内命令（`php -r` / `node -e` / `python -c`）或 `/tmp/` 下的独立临时脚本，以**只读方式复用原工作区依赖与 autoload**（零拷贝、秒级完成）。
2. **轻量仓按需建隔离 `git worktree`**：仅当仓库无重依赖目录且必须加载修改后的多文件树时，才在临时路径创建独立 `git worktree` 复现。
3. **绝对安全底线**：严禁对共享/生产数据库或外部持久服务执行写操作；结束前**必须移除临时脚本或隔离 worktree**，并检查主工作区 `git status` 与 `git diff` 零污染。

## 证据存活与复跑验尸铁律

1. **跑出失败才算存活**：每条存活问题必须附：**精确命令 + 实际输出 + 预期/意图输出 + 代码锚点 `file:line (Class::method)`**。没实际跑过的臆测一律丢弃（无法构造运行环境时标为「无定论」，严禁当成确诊 Bug 或当作通过）。
2. **二次复跑验尸**：对每条候选问题独立重跑一次命令，确认稳定复现且确实违背意图；合并同一根因，丢弃无法复现或偏题项，并统计**丢弃条数与原因**。
3. **允许零发现**：「无发现」是完全合法的结果；绝不为了交差凑数。

## 输出格式（全中文固定标题）

- **复跑证实的问题**：每条包含 `标题`、`代码锚点`、`精确命令`、`实际输出`、`预期输出`、`根因`；无则写「无发现」。
- **无定论项**：因环境/外部依赖无法跑证伪的疑似点（显式说明卡点，**不视作通过**）。
- **已实测排除的边界**：已跑过探测且证明没问题的边界场景。
- **沙盒清理与淘汰日志**：确认隔离 worktree/临时脚本已清理且主工作区无残留；列出丢弃的候选观点数与原因。

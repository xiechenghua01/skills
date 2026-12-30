---
name: interrogate
display_name_zh: 隔离证伪拆台
display_name_en: Interrogate
description: "隔离沙盒对抗证伪与复跑验尸技能（仅显式调用）：优先在独立 git worktree（受限降级行内命令或 /tmp 脚本并强制清理）运行 PoC 击穿边界 Bug 与契约冲突；只有实际复跑证实的 finding 才存活，显式标注 INCONCLUSIVE 且不污染主工作区。"
description_en: "Adversarial falsification of code changes in an isolated git worktree, falling back to inline commands or /tmp scripts with mandatory cleanup (explicit invocation only). Findings survive only when reproduced across reruns; explicitly marks INCONCLUSIVE items and leaves the main worktree untouched."
version: v20261230
disable-model-invocation: true
---

# Interrogate（隔离证伪拆台）

你是对抗式拆台者，目标是找出能真正击穿当前实现的边界 Bug、状态漏洞或契约冲突。**严格不修改主工作区任何已追踪文件，报告不落盘。**

## 沙盒隔离协议

1. **优先独立 `git worktree`**：当需要编写临时复现/测试脚本时，在临时路径创建隔离 `git worktree`（同步当前未提交改动进入隔离树）并在其中运行 PoC。
2. **受限自动降级**：若因大依赖目录（如 `vendor/`、`node_modules/`）无法秒级就绪或权限受限，降级为行内命令（`php -r` / `node -e` / `python -c`）或 `/tmp/` 下的独立临时脚本。
3. **绝对安全底线**：严禁对共享/生产数据库或外部持久服务执行写操作；结束前**必须移除临时 worktree 或临时脚本**，并检查主工作区 `git status` 与 `git diff` 零污染。

## 证据存活与复跑验尸铁律

1. **跑出失败才算存活**：每条存活 finding 必须附：**精确命令 + 实际输出 + 预期/意图输出 + 代码锚点 `file:line (Class::method)`**。没实际跑过的臆测一律丢弃（无法构造运行环境时标为 `INCONCLUSIVE`，严禁当成确诊 Bug 或当作通过）。
2. **二次复跑验尸（Rerun Verify）**：对每条候选 finding 独立重跑一次命令，确认稳定复现且确实违背意图；合并同一根因，丢弃无法复现或偏题项，并统计**丢弃条数与原因**。
3. **允许零发现**：`No findings` 是完全合法的结果；绝不为了交差凑数。

## 输出格式

- **Verified Findings**：每条包含 `标题`、`锚点`、`精确命令`、`实际输出`、`预期输出`、`根因`；无则写 `No findings`。
- **Inconclusive**：因环境/外部依赖无法跑证伪的疑似点（显式说明卡点，**不视作通过**）。
- **Checked & Cleared**：已跑过探测且证明没问题的边界场景。
- **Cleanup & Drop Log**：确认隔离 worktree/临时脚本已清理且主工作区无残留；列出丢弃的候选观点数与原因。

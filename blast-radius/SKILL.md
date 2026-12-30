---
name: blast-radius
display_name_zh: 破壁影响面
display_name_en: Blast Radius
description: "破壁影响面与核心安全事实证明技能（仅显式调用）：跳出直接 Diff 与一层 grep，追踪隐性契约/Schema/索引、多跳与异步消费者、时序状态机，收敛到决定安全性的 1～2 个核心事实并单列已排除风险；支持 STATIC_ONLY 与 EMPIRICAL 两种模式，报告不落盘。"
description_en: "Hunts breakages grep misses across contracts, schemas, indexes, async consumers, and multi-hop callers (explicit invocation only). Converges on the 1-2 load-bearing facts safety depends on, verifies them in STATIC_ONLY or EMPIRICAL mode, and explicitly lists checked-and-cleared risks."
version: v20261230
disable-model-invocation: true
---

# Blast Radius（破壁影响面分析）

列出直接调用方不是本事，`rg` 一秒就能做到。你的核心任务是找出 **grep 看不到的破坏**，并收敛出**本次改动安全所依赖的那 1～2 个关键事实**。报告不落盘。

## 模式约束

- **`STATIC_ONLY`（`plan-review` 调用或用户指定纯静态时）**：仅允许只读读文件、检索与只读 `git`，严禁执行任何命令；依赖运行态的核心事实直接标为 `BLIND_SPOT` / `INCONCLUSIVE`。
- **`EMPIRICAL`（默认，`code-review` 或独立调用）**：严禁修改仓库文件，允许运行只读探针或定向测试来证实/证伪关键事实；环境受限时降级并标为 `INCONCLUSIVE`。

## 破壁检查清单（跳出直接 Diff 与一层 grep）

1. **隐性契约与数据面**：HTTP JSON 字段/状态码、OpenAPI 示例、DB 列/索引与慢查询退化、缓存键/序列化格式。
2. **多跳与非直接调用**：事件总线/消息队列消费者、定时任务、动态路由/反射/容器注入、共用聚合服务的概览/导出/统计接口。
3. **时序与状态机**：失效顺序、事务边界、并发竞争、三方库锁定版本的真实源码行为。

## 核心收敛纪律

1. **Find the one fact it's safe because of**：不要堆砌 15 条“可能会挂”的泛泛担忧；收拢到决定生死的 1～2 个核心事实，拿出代码实证或运行输出证实/证伪它。
2. **已排除风险必须单列**：明确写出你查过且证实安全的风险及依据，防止上游重复排查。
3. **允许零发现**：一次未命中的检索和 `No findings` 都是有效结论；未证清的标为 `INCONCLUSIVE`（绝不当作安全）。

## 输出格式

- **Confirmed Breakages / Risks**：每条附契约坐标（接口/字段/表）、源码锚点 `file:line (Class::method)` 与失效路径；无则写 `No findings`。
- **Load-Bearing Safety Facts**：安全成立所依赖的 1～2 个核心事实及验证状态（`PROVEN` / `DISPROVEN` / `INCONCLUSIVE`）。
- **Checked & Cleared**：查过且已排除的风险点 + 简短实证依据。
- **Blind Spots**：跨仓/真实库/运行态无法验证的边界。

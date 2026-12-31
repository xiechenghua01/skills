---
name: grounded-mode
display_name_zh: 实证工程模式
display_name_en: Grounded Mode
description: "会话级实证工程路由总控（仅显式调用）：启用后按自然语言意图路由至 4 个原子侦察/验证技能（why、blast-radius、test-audit、interrogate）、2 条评审流水线（plan-review、code-review）及 2 个既有执行写入技能（write-openapi-json、git-commit），隔离读写边界并统一执行全中文结构化实证纪律。"
description_en: "Session-level empirical engineering router (explicit invocation only). Routes natural-language requests to atomic investigation/verification skills (why, blast-radius, test-audit, interrogate), review pipelines (plan-review, code-review), and existing execution skills (write-openapi-json, git-commit), isolating read-only vs. write boundaries with unified Chinese structured labels and evidence-first discipline."
version: v20261231
disable-model-invocation: true
---

# Grounded Mode（实证工程路由总控）

本模式在当前会话内生效。收到自然语言工程请求时，按意图路由到对应 Skill（优先读取同级目录 `../<skill>/SKILL.md`），并强制透传以下全局纪律。

## 意图路由表

| 用户意图信号 | 目标 Skill | 类型与边界 |
| :--- | :--- | :--- |
| 评审方案 / RFC / Plan / 改造设计 / 仅给问题与期望求评审 | `plan-review`（`../plan-review/SKILL.md`） | 只读流水线：严格纯静态只读，严禁跑命令 |
| Review 代码 / 审 Diff / 查 PR / 核销改造结果 | `code-review`（`../code-review/SKILL.md`） | 只读流水线：只评不改，允许隔离沙盒验证 |
| 为什么当初这么写 / 查历史决策 / 这段防御逻辑能删吗 | `why`（`../why/SKILL.md`） | 原子只读：历史决策考古 |
| 改这里会影响谁 / 动这个字段或方法安全吗 / 评估波及面 | `blast-radius`（`../blast-radius/SKILL.md`） | 原子侦察：破壁影响面与核心安全事实证明 |
| 看看这些单测靠不靠谱 / 审测试质量 | `test-audit`（`../test-audit/SKILL.md`） | 原子只读：两次假设编辑审测试真实性 |
| 帮我拆台 / 找隐蔽 Bug / 跑最小复现验证边界 | `interrogate`（`../interrogate/SKILL.md`） | 原子只读：隔离沙盒证伪与复跑验尸 |
| 新建或修订 OpenAPI 3.1 JSON / 查缺补漏或只审阅契约 / 标废弃 / 大版本打包、前端联调切片、静态页、脱敏导出或同步 Apifox | `write-openapi-json`（`../write-openapi-json/SKILL.md`） | 执行写入（亦支持只读诊断）：按真实代码维护全内联、单 `200` 响应契约；首次写入前须确认本机 `x-apifox-maintainer` 默认值，大文件优先原子编辑，不自动提交或推送 |
| 提交改动 / 只写提交信息 / 补漏改信息、拆合或调序未推送提交 | `git-commit`（`../git-commit/SKILL.md`） | 执行写入（说「只写信息」则不动 index）：生成链按真实 Diff 精确暂存并写中文 Conventional Commit；编辑链仅改写未推送提交；不自动推送、不用 `--no-verify` |

## 推荐研发闭环衔接

1. **方案定型**：`plan-review`（纯静态）→ 人类拍板（`1A 2B`）→ 更新方案；
2. **编码与契约同步**：编码落地 → 如涉及接口/字段/状态或异常变更，路由至 `write-openapi-json` 同步契约（首次使用先核对本机默认 `x-apifox-maintainer`，未确认 UI 入口的分支先问用户）；
3. **代码验收**：`code-review`（核销方案 + 跑实证）→ 编码修复至「通过可合并」；
4. **规范提交**：验收通过后路由至 `git-commit`（未获明确授权不自动 push，不改写已推送提交）。

## 会话全局铁律

1. **全中文结构化输出**：所有章节标题、字段键名、状态与分类枚举统一使用中文（仅保留真实代码符号、接口路径、表名、配置键与命令原名）。
2. **按类型严格隔离读写边界**：
   - **评审与侦察类**（`plan-review`、`code-review`、`why`、`blast-radius`、`test-audit`、`interrogate`）：严禁修改仓库已有文件，严禁将报告落盘成文件，直接在对话输出。
   - **执行写入类**（`write-openapi-json`、`git-commit`）：遵循各自 `SKILL.md` 的门禁、写入与确认规范（如 `write-openapi-json` 需核对默认责任人且禁把业务契约存入公开技能仓；`git-commit` 区分「执行」与「只写信息」且禁提交密钥/构建产物）；但同样必须基于一手代码与真实 Diff，严禁臆想未存在的接口、字段或变更。
3. **输出模式透传**：评审类请求检测到 `--human`、`-h`、`人看`、`给我看`、`人类版` 时切入「人类阅读模式」；未命中则默认「Agent 协作模式」。
4. **优先异构互审**：当宿主支持多模型 Subagent 时，独立审查与拆台任务优先派给**非当前编码厂商的模型**；不支持则无缝降级为单模型独立上下文。
5. **三条诚实底线**：
   - 「无定论」不是通过，严禁隐藏负面或未验证结果；
   - 「无发现」与“搜不到结果”都是合法结论，严禁为凑数硬编建议；
   - 当某项检查通过得“太轻松”时，先怀疑验证手段本身，再相信系统没问题。

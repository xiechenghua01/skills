---
name: test-audit
display_name_zh: 测试真实性审计
display_name_en: Test Audit
description: "测试真实性审计技能（仅显式调用，只评不改）：通过「破坏真实行为看是否仍通过」与「重构内部实现看是否反而报错」两次假设编辑，拦截测试作弊、空壳断言、过度 Mock、删弱既有断言与内部细节耦合；报告不落盘。"
description_en: "Audits tests for reward hacking, fake assertions, weakened assertions, and implementation coupling using two hypothetical edits: break behavior vs. refactor internals (explicit invocation only, review-only). Never edits tracked files or writes report files."
version: v20261230
disable-model-invocation: true
---

# Test Audit（测试真实性审计）

只评不改（严禁修改仓库文件，报告不落盘）。专门拦截 AI 写测试时常见的「测试作弊」「空壳绿灯」与「脆弱耦合」。

## 核心判据：两次假设编辑

对本次新增、修改或依赖的每个关键测试，逐一执行以下推演：

1. **编辑 1 · 破坏真实行为（抓假测试 → `MUST_FIX`）**
   - 设想把被测代码的真实行为改坏（返回错误值、漏做/重复做副作用、绕过校验）。
   - 如果该测试**依然会通过**，它什么也没证明。常见病因：断言过松、预期值竟由被测代码算出来、过度 Mock 被测主体、断言的只是测试自己造的假数据。
2. **编辑 2 · 重构内部实现（抓脆弱测试 → `CLEANUP`）**
   - 设想重写内部实现但保持所有外部可观测结果不变。
   - 如果该测试**反而会挂**，说明它绑死了内部私有细节（如断言内部私有方法调用次数）。

## 三条附加铁律

1. **Diff 防作弊**：审查测试 Diff 中是否偷偷删除、注释或放宽了原有断言以强行让测试变绿（除非对应已确认的产品决策变更）。
2. **反例配对**：凡断言“某事绝不会发生”的用例，必须存在对应反例证明该防线或触发路径真的生效。
3. **断言契约而非文案**：断言调用方分支所依赖的错误类型、错误码或结构字段，而非易变的提示文案。

## 运行核验

环境允许时运行相关定向测试。**如果测试通过得“太轻松”（例如未触发预期分支或耗时异常短），先怀疑测试本身是否走空，再相信代码无误。** 无运行环境则降级纯静态并在结论注明 `INCONCLUSIVE`。

## 输出格式

- **Findings**：按 `MUST_FIX`（假测试/删断言/核心分支缺测）与 `CLEANUP`（实现耦合/文案硬断言）列出，每条附 `test_file:line (testMethod)` + 哪次假设编辑失守。无则写 `No findings`。
- **Checked & Cleared**：已确认真实有效的核心测试覆盖。
- **Run Result**：执行的测试命令与结果（或降级原因）。

# 工程技能

日常代码工作中使用的工程技能集合。每个技能都维护在独立目录中，仓库会随实际需求持续扩充。

## 在 ZCode 中安装

本仓库也是名为 `chengze-skills` 的插件市场，每个技能对应一个可独立安装、启用或停用的插件。

1. 打开 ZCode **设置 → 插件管理 → 发现**，点击 **添加市场（+）**。
2. 选择本仓库根目录。本机路径为 `/Users/xiechenghua/Codes/xch/skills`；在其他机器上使用实际克隆路径，不要选择某个技能子目录。
3. 添加成功后，在该市场中分别安装需要的 `git-commit`、`write-openapi-json`、`write-knowledge-doc`、`ste`、`skill-development`、`multi-agent-development`、`dsh-web-browser`、`grounded-mode`、`why`、`blast-radius`、`test-audit`、`interrogate`、`plan-review` 或 `code-review` 插件。仅添加市场不会自动安装技能。
4. 安装并启用后，在技能设置或 `/` 菜单中确认技能可用。

根目录的 `marketplace.json` 登记市场及插件来源，各技能目录中的 `.zcode-plugin/plugin.json` 声明插件信息。插件清单中的 `"skills": "."` 相对于插件根目录解析，直接加载已有的 `SKILL.md`，无需移动技能或附属资源。

## 在 DeepSeek Harness 中安装

同一个仓库也发布 DSH 技能市场索引（Skill Market Index Format 1），因此不用改任何技能文件，就能把同一批技能装进 DeepSeek Harness（DSH）。两份市场各管一条安装链路，互不影响：`marketplace.json` 给 ZCode，根目录 `index.json` 给 DSH。

1. 打开 DSH 的「技能」面板，切到 **市场**，点击添加源。
2. 填入索引地址：`https://cdn.jsdelivr.net/gh/xiechenghua01/skills@main/index.json`
3. 刷新市场，搜索或浏览技能，选择安装。默认落到用户级技能目录 `~/.dsh/skills/<技能名>/`。
4. 安装后刷新技能列表，即可在 `/` 菜单或模型自动选择中看到这些技能。

索引与技能文件都经 jsDelivr（`cdn.jsdelivr.net`）分发，不用 `raw.githubusercontent.com`：后者在部分网络下会 TLS 中断，直接越过宿主的索引源超时预算；jsDelivr 背后聚合多家 CDN，可达性更稳。

`@main` 是分支地址，默认走 jsDelivr 的 12 小时分支缓存。仓库的 CI 在每次推送到 `main` 后会调用 purge 端点主动刷新，通常几分钟内生效；个别 CDN 节点没清到时，最迟 12 小时自然过期。已安装的技能不受影响——它们的文件 URL 固定到具体 commit，是永久缓存。

DSH 安装器会校验每个文件的 sha256 与大小，索引里的文件 URL 固定到具体 commit 并走 jsDelivr，内容不会在安装过程中漂移。安装后的技能目录只包含技能自身文件（`.zcode-plugin/` 等隐藏目录被跳过），`~/.dsh/skills/<技能名>/` 可被 DSH 直接扫描加载。

维护者发布索引的流程见 [AGENTS.md](./AGENTS.md) 的「DSH 技能市场索引」，命令是：

```bash
python3 scripts/build-skill-market-index.py          # 生成 / 更新 index.json
python3 scripts/build-skill-market-index.py --check  # 只校验
python3 scripts/build-skill-market-index.py --latest # 每个技能只保留最新版本
```

索引只在技能内容提交并推送后生成、单独提交；`index.json` 是生成产物，不参与技能包版本递增。

## 调用方式

技能按调用策略分为两类：

- **用户调用**：仅在用户明确输入技能名称时使用。
- **模型调用**：模型可根据任务语义主动选择，用户也可以明确调用。

## 用户调用

以下 7 个实证工程技能均设置了 `disable-model-invocation: true`（`agents/openai.yaml` 中为 `policy.allow_implicit_invocation: false`），仅在显式调用时触发。推荐闭环：`plan-review`（纯静态方案评审）→ 人工拍板（`1A 2B`）→ 编码并按需用 `write-openapi-json` 同步接口契约 → `code-review`（核销方案 + 跑实证）→ `git-commit` 规范提交；也可以直接启用 `grounded-mode` 由它在当前会话内按意图统一路由。

[**grounded-mode**](./grounded-mode/SKILL.md) — 会话级实证工程路由总控：将自然语言工程请求路由到 4 个原子侦察/核验技能（`why`、`blast-radius`、`test-audit`、`interrogate`）、2 条评审流水线（`plan-review`、`code-review`）以及仓库既有写入技能（`write-openapi-json`、`git-commit`），严格隔离只读评审与执行写入边界。

[**why**](./why/SKILL.md) — 原子技能 · 历史决策考古（纯静态只读）：按「代码与测试 > Git 历史 > 可选 PR > 仓库文档」追溯约束与防御分支由来，强制标注 `[实证]`、`[推断]` 或 `[缺失]`。

[**blast-radius**](./blast-radius/SKILL.md) — 原子技能 · 破壁影响面：跳出直接 Diff 与一层 grep，追踪隐性契约/索引、异步消费者与多跳调用，收敛安全依赖的 1～2 个核心事实并单列已排除风险；支持 `STATIC_ONLY` 与 `EMPIRICAL` 双模式。

[**test-audit**](./test-audit/SKILL.md) — 原子技能 · 测试真实性审计（只评不改）：以「破坏真实行为」与「重构内部实现」两次假设编辑拦截假测试、删弱断言与内部细节耦合。

[**interrogate**](./interrogate/SKILL.md) — 原子技能 · 隔离证伪拆台：优先在独立 `git worktree`（降级行内命令或 `/tmp` 脚本并强制清理）运行 PoC 与复跑验尸，仅复跑证实项存活且不污染主工作区。

[**plan-review**](./plan-review/SKILL.md) — 流水线 · 纯静态方案评审：编排 `why` 与 `blast-radius`（`STATIC_ONLY`）并支持内联兜底，不落盘、淘汰无锚点泛泛建议；默认输出 `agent` 结构化格式，命中 `--human`、`-h`、`人看`、`给我看`、`人类版` 切换为支持 `1A 2B` 拍板并附下游 Agent 接力锚点的 `human` 格式。

[**code-review**](./code-review/SKILL.md) — 流水线 · 实证代码评审（只评不改）：支持方案核销（`PLAN_BACKED`）与独立审 Diff（`STANDALONE_DIFF`）双轨，编排 `blast-radius`、`test-audit`、`interrogate` 与 AI Slop 审计；默认输出面向修复循环的 `agent` 格式，支持 `--human` 等切换 `human` 格式。

## 模型调用

[**git-commit**](./git-commit/SKILL.md) — 生成或改写 Git 提交：生成链判断改动边界、精确暂存、写中文 Conventional Commit 并复核；编辑链处理补漏、改信息、拆分、合并与调序。

[**write-openapi-json**](./write-openapi-json/SKILL.md) — 按指定范围从真实代码生成、修订、审阅与治理可导入 Apifox 的 OpenAPI 3.1 JSON：全内联、只写 200 响应并提取异常与前置依赖；支持单接口原子编辑、语义拆分、大版本累积 tags、Git 跨文件语义 Diff、单份批次合并导出与外部对接包生成。

[**write-knowledge-doc**](./write-knowledge-doc/SKILL.md) — 把技术知识沉淀成可检索的知识文档，并负责读懂与修订已有文档：生成链界定篇边界、按编号五章骨架成文、标注成熟度/核实状态/适用版本，并以理解链验收；理解链只凭文档回答读者问题；编辑链处理内容修订、结构调整与状态维护。

[**ste**](./ste/SKILL.md) — 基于 ASD-STE100 本土化的简化技术中文（STE-ZH）受控写作与审查：生成链按需求、注释、ADR、汇报四种文体写受控文本，理解链只出违规清单，编辑链按清单改写并复检；分 pragmatic 与 strict 两档强度，严守受控情态词与执行/验证解耦状态词。

[**skill-development**](./skill-development/SKILL.md) — 新建、编辑与理解 Agent Skill：清晰需求直接推进，按最小结构实现，分别验证静态契约、任务路由、真实产物与可选对照；理解默认只读，安装和发布不包含在开发授权中。

可显式调用 `/skill-development`，或在 Codex 使用 `$skill-development`。新增源码和市场登记不等于已安装；安装启用后才验证目标宿主的实际触发。

[**multi-agent-development**](./multi-agent-development/SKILL.md) — DSH 插件实施阶段的多模型协作交付：主控拆解与跟进，快模型实现，独立审查和按风险 GPT 深审，主控进行 ego lite 实机验收；外部子 agent 仍在运行时不得提前宣称交付完成。

安装后可直接说「按刚才确认的方案开始开发插件」，或显式调用 `/multi-agent-development`。语义自动选择不保证每次命中；如需更稳定地沿用分工，可在实际插件开发工作区的规则中加入一条指针：

> DSH 插件任务获得明确实施授权且范围清楚时，加载 `multi-agent-development`；仅讨论方案或未授权写入时不开始实施。具体插件 API 和浏览器操作分别遵循 `cordis-plugin-development` 与 `ego-browser`。

该技能不切换主会话模型、不修改全局模型或权限配置，也不创建实时后台状态 UI。阶段性「仍在运行」消息只是静态告知，不能替代 DSH 的持续运行提示。技能安装、全局规则修改与市场发布分别需要对应授权；未发布的新技能不会自动出现在 DSH 市场索引中。

[**dsh-web-browser**](./dsh-web-browser/SKILL.md) — 让 ego lite 连上本机 DSH Web GUI：自动探测运行端口、离线签出认证 cookie，一条命令打开页面并取得 snapshot；不需要 token，重启后不必重新推理认证方式。

## 扩展约定

新增技能时：

1. 使用 kebab-case 命名独立目录，并在其中提供 `SKILL.md`。
2. 在 `SKILL.md` 的 frontmatter 中填写六个字段：`name`、`display_name_zh`、`display_name_en`、`description`、`description_en`、`version`（`v` + 内容定稿日期，如 `v20261028`）。两个 `description` 都写成一行并用双引号包裹，内部不要出现 ASCII 双引号。
3. 按需添加 `agents/openai.yaml`，维护技能在 Codex 中的展示名称、简短说明和默认提示词。
4. 根据调用策略，将技能链接和一句话说明加入上方对应分区。
5. 仅允许用户显式调用的技能，需要在 `agents/openai.yaml` 中设置 `policy.allow_implicit_invocation: false`。
6. 在技能目录下添加 `.zcode-plugin/plugin.json`，填写与目录一致的插件名称、版本、描述及 `"skills": "."`。
7. 在根目录 `marketplace.json` 的 `plugins` 中登记同名插件，`source` 使用相对仓库根目录的路径，例如 `./<skill-name>`。
8. 在同一条目中填写 `displayName` 和 `displayName_i18n`，让插件在中文界面显示中文名，见下方「插件显示名」。
9. 需要展示图标时，把图标放入根目录 `assets/`，并在 `marketplace.json` 该插件的 `icon` 字段填入其 HTTPS 地址。
10. 技能内容提交并推送后，运行 `python3 scripts/build-skill-market-index.py` 重新生成 `index.json` 并单独提交，DSH 市场才会拿到新版本（详见 [AGENTS.md](./AGENTS.md)）。

推荐的最小目录结构：

```text
marketplace.json
index.json
scripts/
└── build-skill-market-index.py
assets/
└── <skill-name>.png
<skill-name>/
├── .zcode-plugin/
│   └── plugin.json
├── SKILL.md
└── agents/
    └── openai.yaml
```

## 插件显示名

技能在 ZCode 中展示的名称来自插件的市场条目字段 `displayName` / `displayName_i18n`，而不是 `SKILL.md` 的 `name`。解读顺序：先按语言前缀匹配 `displayName_i18n`（`zh-CN` 会命中 `zh` 开头的键），再回退到 `displayName`，都没有时才把插件名自动标题化（`write-openapi-json` → `Write Openapi Json`）。官方插件正是用这两个字段显示「技能创建器」「飞书 CLI」「电脑控制」等中文名。

- **名称本身保持 ASCII**：插件名、目录名、`SKILL.md` 的 `name` 都必须是 kebab-case ASCII，客户端按 `^[a-z0-9][a-z0-9._-]{0,127}$` 校验。中文名只写在市场条目里，`name` 仍是 `/` 菜单和 `$<skill-name>` 的调用标识。
- **没有技能级显示名**：`SKILL.md` 的 frontmatter 只识别 `name`、`description`、`when_to_use`、`license`、`metadata`，技能行仍显示 ASCII 技能名；中文名作用在插件分组标题上。本仓库一个插件一个技能，分组标题即技能名称。
- **不要写进 `plugin.json`**：安装时客户端只从市场条目读取该字段，`.zcode-plugin/plugin.json` 里的 `displayName` 会被剔除，写了不生效。
- **改动需推送**：与图标相同，市场更新读取 GitHub 上的 `marketplace.json`，修改后需先 `push`，再在 **设置 → 插件管理 → 发现** 中更新市场才能看到新名称。

修改后运行 `python3 scripts/check-display-names.py` 校验：脚本先用官方市场的已知事实校准解析逻辑，再逐项检查本仓库的显示名、名称合法性、`source` 路径和 `SKILL.md` 的 `name` 一致性。

## 插件图标

图标显示在插件市场的卡片、插件详情页，以及技能设置页的分组标题和技能行上。约束如下：

- **只认 HTTPS 绝对地址**：客户端仅在 `icon` 以 `https://` 开头时才加载图片，本地相对路径、`data:` 地址一律回退为通用图标。因此图标必须托管到 HTTPS。
- **本仓库用 jsDelivr**：`assets/<skill-name>.png` 通过 jsDelivr 指向本仓库，形如
  `https://cdn.jsdelivr.net/gh/xiechenghua01/skills@main/assets/<skill-name>.png`。
- **推荐 PNG**：同时保留同名 `.svg` 作为源文件便于修改；用 256×256（或更大）PNG 作为线上图，与官方市场图标规格一致。
- **PNG 由 SVG 渲染，不单独画**：`svg` 是唯一真源，改完 SVG 后执行 `swift scripts/render-icon.swift assets/<skill-name>.svg assets/<skill-name>.png` 重新生成 256×256 PNG。两边各画各的必然形状漂移。
- **不要用 `qlmanage` 渲染 SVG**：它在 48 尺寸下把内容渲染到画布左上角，且在白底上合成会让圆角外变成不透明白色、圆角边缘混出一条白色弧线。仓库自带的 `scripts/render-icon.swift` 支持本仓库用到的 `rect`（含 `rx` 圆角）、`circle` 与 `path`（`M/L/H/V/C/A/Z`，绝对与相对命令均可用，支持 `fill` 与 `stroke`）图元，按文档顺序绘制。
- **改动需推送**：jsDelivr 与市场更新都读取 GitHub 上的内容，修改后需先 `push`，再在 **设置 → 插件管理 → 发现** 中更新市场才能看到新图标。

> 注意：技能设置页的分组由**插件**决定，一个插件一个分组。同组展示多个技能（如 GitHub 插件的 10 个技能）需要把它们放进同一个插件；独立的插件会各占一个分组，即使图标相同。

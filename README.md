# zhuud/rule

面向 Cursor、Claude Code 和 Codex 的项目规则与 Agent Skill 集合。规则提供可检索的工程约定，Skill 提供按任务调用的工作流；真正可执行的格式化、lint、测试和 CI 仍由目标项目负责。

## 能做什么

- `rules/general.mdc`：通用入口、需求分流、风险治理、验证和交付格式。
- 前端规则按职责拆分：
  - `style-js-ts.mdc`：JavaScript / TypeScript 的工具链与 tsconfig、类型与运行时边界、异步与错误、模块和命名。
  - `style-vue.mdc`：Vue 3 SFC、响应式、composable、Router 和 Pinia。
  - `style-css.mdc`：CSS、Sass、Less、token、布局和可访问性。
  - `style-js-vue-test.mdc` 覆盖 JS、TS 与 Vue 的行为断言、异步与副作用、视觉回归。
  - Web 工程专题按任务查阅对应章节。[内容渲染、凭证与浏览器安全](rules/style-web-engineering.mdc#security) · [性能、依赖与 CI](rules/style-web-engineering.mdc#quality) · [组件库与包发布](rules/style-web-engineering.mdc#packages) · [SSR](rules/style-web-engineering.mdc#ssr) · [中后台权限与 CRUD](rules/style-web-engineering.mdc#admin)
- [style-readme.mdc](rules/style-readme.mdc)：项目和包的 README 编写规范。
- Go 代码的工具与 CI 门禁、命名、错误处理、Context、并发与测试约定见 [style-go.mdc](rules/style-go.mdc)。
- [api-proto.mdc](rules/api-proto.mdc)：HTTP、gRPC 与 proto 的接口设计约定：字段编号与兼容、错误与状态映射、分页与幂等、超时与版本。
- `schema-mysql.mdc` 覆盖 MySQL 表与索引设计、迁移，以及团队查库时的 MCP 选择。
- `skills/`：`guide-concept`、`plan-project`、`plan-requirement`、[ui-fidelity](skills/ui-fidelity/SKILL.md)（按稿还原 UI；可单独复制整个技能目录使用）。
- [界面优化](dsh/sidebar-menu/)：DeepSeek Harness 的独立插件，固定侧栏入口顺序并简化名称。在「插件 → 添加插件」中选择该本地目录；规则安装脚本不会安装它。

规则编号是跨文件引用的契约。`BASE`、`CODE`、`STATE`、`UI`、`QA`、`SAFE`、`TOOL`、`NAME` 等语义前缀保留；升级、整理或新增同类规则时，可在原前缀内重新排列编号并同步更新引用。新增独立模块可使用 `GO-*`、`VUE-*`、`ADMIN-*`、`MYSQL-*`、`PROTO-*`、`HTTP-*`、`TEST-*`。

## 安装

在本仓库根目录执行。需要 Bash、Python 3.9+ 和目标客户端已经安装。

```bash
# 一次安装 Cursor 用户级 Rule、Skill、Hook
scripts/install.sh cursor

# 一次安装 Claude Code 用户级 Rule、Skill、Hook
scripts/install.sh claude

# 一次安装 Codex 用户级 Rule、Skill、Hook
scripts/install.sh codex
```

每次选择一个客户端。安装成功时，终端会显示客户端名称和 Hook 配置文件路径。安装器会替换共享目录里的同名 Skill，Skill 和 Hook 优先软链到当前仓库，软链失败时复制。

仓库中存在 `mcps/mcp.json` 时，`install.sh` 会读取其中的 `mcpServers` 并写入所选客户端的配置。文件缺失时跳过 MCP。

| 客户端 | MCP 默认用户配置 | 安装行为 |
|---|---|---|
| Cursor | `~/.cursor/mcp.json` | 用源文件完整覆盖 |
| Claude Code | `~/.claude.json` | 按名称更新 `mcpServers`，保留其他服务和用户设置；设置 `CLAUDE_CONFIG_DIR` 时写到该目录下的 `.claude.json` |
| Codex | `~/.codex/config.toml` | 使用 Codex CLI 更新同名 `mcp_servers` 表，支持 `CODEX_HOME`。优先从 PATH 查找 CLI，macOS 也会查找 Codex 或 ChatGPT 桌面应用内置的 CLI |

Claude Code 将命令和 URL 分别注册为 stdio 和 HTTP 服务，也支持显式 SSE。标记 `disabled: true` 的服务从 Claude 用户注册表移除。Codex 支持 stdio 和 HTTP，将 `disabled` 转为 `enabled`，将 `timeout` 作为工具调用超时秒数。Claude Code 的服务配置省略该超时字段。

安装器先读取已有 Hook 配置，合并本仓库管理的命令，再安装文件并原子写入配置。配置 JSON 损坏时，修复提示中的文件后可重新安装。

## 加载方式

| 客户端 | 用户级规则 | Skill 目录 | Hook 配置 |
|---|---|---|---|
| Cursor | `~/.cursor/rules/` | `~/.agents/skills/` | `~/.cursor/hooks.json` |
| Claude Code | `~/.claude/rules/` | `~/.agents/skills/` | `~/.claude/settings.json` |
| Codex | `~/.codex/AGENTS.md` | `~/.agents/skills/` | `~/.codex/hooks.json` |

Claude Code 使用 [英文规则入口](rules/en/general.mdc)，回复语言跟随用户偏好。入口始终加载，带 `paths` 的规则按文件匹配，仅有描述的专题通过入口中的英文链接查阅。Cursor 和 Codex 使用 [中文规则入口](rules/general.mdc)；Cursor 安装时将入口中的技能链接指向共享目录。

Cursor 重装时会清理指向本仓库已删除规则的同名软链。早期安装若使用了文件副本，重装时会保留该副本。

Claude 安装器直接把 Skill 安装到共享目录 `~/.agents/skills/`。Hook 脚本位于 `~/.claude/hooks/`，其中 `claude-format.py` 在 `Edit`、`Write` 后执行，`claude-lint.py` 在 `Stop` 时执行。重装会迁移旧版生成的规则和 Hook 注册项。设置 `CLAUDE_CONFIG_DIR` 可替换 `~/.claude/`，共享 Skill 目录始终使用 `~/.agents/skills/`。

Cursor 在编辑后格式化文件。它注册了 Stop Hook，但编辑时不记录文件，因此常规编辑不会触发文件 lint。Codex 和 Claude Code 在编辑时记录本会话的文件，在 Stop 时运行共享 lint，并按各自的事件协议返回结果。

不同客户端的上下文加载语义不同，规则文本不等于执行约束。需要强制的行为应在目标项目配置 formatter、ESLint、golangci-lint、hook、测试或 CI，并在规则编号后标记 `〔lint〕`。

## 维护与验证

以 `rules/*.mdc` 为中文原文，`rules/en/` 保存同名英文译文。在同一次变更中同步维护两版。

| 操作 | 同步更新 |
|---|---|
| 新增 | 新条目在两版同一模块使用相同编号。新增模块时成对创建文件，在中英文 `general.mdc` 的模块索引中分别登记本语言的本地链接和远程备用链接。 |
| 修改 | 对照更新适用范围、加载条件、约束强度、例外和示例。调整编号或文件名时，同步更新两个入口及所有受影响的引用。 |
| 删除 | 同时删除两版对应条目。删除整个模块时，同时删除文件对、两个入口中的索引行，以及其他规则、Skill 和文档中的失效引用。 |

新增、调整或删除由 lint 强制的条目时，同步更新两版的 `〔lint〕` 标记和 `lint/` 中对应的配置与编号注释。Claude 的回复语言跟随用户偏好，译文仍须保留原文对代码注释等产物的语言要求。

`scripts/check.py` 校验文件配对、加载条件、编号、约束强度、lint 标记和链接，与安装器共用 `scripts/rule_source.py` 解析规则头部。正文中的适用条件、例外和示例需逐条对照。三个客户端的安装回归用例集中在 `scripts/test_install.py`，使用临时用户目录验证安装、重装、Hook 和可选 MCP 配置。

```bash
python3 scripts/check.py
python3 -m unittest discover -s scripts
shellcheck scripts/install.sh
python3 -m compileall -q hooks scripts
git diff --check
```

校验通过后，重新运行对应客户端的安装命令，更新生成的规则。

## 新项目或团队引用

推荐用 Git 子模块锁定版本，规则仓库和业务仓库分开升级：

```bash
git submodule add https://github.com/zhuud/rule.git .tools/rule
git -C .tools/rule checkout <tag-or-commit>

# 在业务项目根目录执行，安装到当前用户的 Agent 配置
.tools/rule/scripts/install.sh cursor
.tools/rule/scripts/install.sh claude
.tools/rule/scripts/install.sh codex
```

固定版本后，把子模块提交到业务仓库；升级时只更新子模块提交并重新运行对应安装命令。CI 可直接运行 `python3 .tools/rule/scripts/check.py`，检查规则仓库自身的编号、引用、链接、frontmatter 和预算。团队还应在业务项目保留最终的 formatter、ESLint、golangci-lint、测试和例外配置，规则文本不会替代这些执行工具。

无法使用 Git 子模块时，可以固定 commit 复制 `rules/`、`skills/`、`hooks/`、`lint/` 和 `scripts/`，再执行同样的安装命令。保留这份本地副本，供已安装的软链和规则索引读取。

# zhuud/rule

面向 Cursor、Claude Code、Codex 和 DeepSeek Harness 的项目规则与 Agent Skill 集合。规则提供可检索的工程约定，Skill 提供按任务调用的工作流；真正可执行的格式化、lint、测试和 CI 仍由目标项目负责。

## 能做什么

- `rules/general.mdc`：通用入口、需求分流、风险治理、验证和交付格式。
- 前端规则按职责拆分：
  - `style-js-ts.mdc`：JavaScript / TypeScript 的工具链与 tsconfig、类型与运行时边界、异步与错误、模块和命名。
  - `style-vue.mdc`：Vue 3 SFC、响应式、composable、Router 和 Pinia。
  - `style-css.mdc`：CSS、Sass、Less、token、布局和可访问性。
  - `style-js-vue-test.mdc` 覆盖 JS、TS 与 Vue 的行为断言、异步与副作用、视觉回归。
  - Web 工程专题按任务查阅对应章节。[内容渲染、凭证与浏览器安全](rules/style-web-engineering.mdc#security) · [性能、依赖与 CI](rules/style-web-engineering.mdc#quality) · [组件库与包发布](rules/style-web-engineering.mdc#packages) · [SSR](rules/style-web-engineering.mdc#ssr) · [中后台权限与 CRUD](rules/style-web-engineering.mdc#admin)
- [style-readme.mdc](rules/style-readme.mdc)：项目和包的 README 编写规范。
- [Go 核心规则](rules/style-go.mdc)覆盖工具与 CI 门禁、命名、代码组织、错误处理、Context、并发与测试。
- 编写、重构或审查 Go 业务代码时，另读 [Go 业务代码组织规范](rules/style-go-business.mdc)，检查业务能力复用、文件与方法归属、调用分层、查询与组装、写入一致性。
- [api-proto.mdc](rules/api-proto.mdc)：HTTP、gRPC 与 proto 的接口设计约定：字段编号与兼容、错误与状态映射、分页与幂等、超时与版本。
- [MySQL 规则](rules/schema-mysql.mdc) 覆盖表与索引设计、迁移、回填和团队查库：指定 SQLQuery 时走只读流程，使用 MCP 时按环境与目标库选连接。
- 讲解和交付：[概念讲解](skills/guide-concept/SKILL.md)、[新项目规划](skills/plan-project/SKILL.md)、[已有系统实施计划](skills/plan-requirement/SKILL.md)、[评审用 TRD](skills/write-trd/SKILL.md)、[按稿还原 UI](skills/ui-fidelity/SKILL.md)（可单独复制整个技能目录）。
- 团队工具：[GitLab](skills/gitlab/SKILL.md)、[统一登录](skills/sy-sso/SKILL.md)、[Lite 原型](skills/sy-lite/SKILL.md)、[PM 排期](skills/sy-pm/SKILL.md)、[SQLQuery 只读查库](skills/sy-sqlquery/SKILL.md)、[Wharf 构建与交付](skills/sy-wharf/SKILL.md)。安装 Skill 不会登录这些服务，也不授予写权限。
- [界面优化](dsh/sidebar-menu/)：DeepSeek Harness 的独立插件，固定侧栏入口顺序并简化名称。在「插件 → 添加插件」中选择该本地目录；规则安装脚本不会安装它。

规则编号是跨文件引用的契约。`BASE`、`CODE`、`STATE`、`UI`、`QA`、`SAFE`、`TOOL`、`NAME` 等语义前缀保留；升级、整理或新增同类规则时，可在原前缀内重新排列编号并同步更新引用。新增独立模块可使用 `GO-*`、`VUE-*`、`ADMIN-*`、`MYSQL-*`、`PROTO-*`、`HTTP-*`、`TEST-*`。

## 安装

在仓库根目录选一条命令执行。需要 Bash、Python 3.9+ 和目标客户端。首次运行前检查 `mcps/mcp.json` 是否存在；如不需要同步 MCP，不要创建它。

```bash
# 一次安装 Cursor 用户级 Rule、Skill、Hook
scripts/install.sh cursor

# 一次安装 Claude Code 用户级 Rule、Skill、Hook
scripts/install.sh claude

# 一次安装 Codex 用户级 Rule、Skill、Hook
scripts/install.sh codex

# 一次安装 DeepSeek Harness 用户级 Rule、Skill、Hook
scripts/install.sh deepseek
```

成功时按 rule、skill、mcp、hook 各打印一行。路径是绝对路径，下例用 `~` 代指用户目录：

```text
rule 安装配置到 ~/.cursor/rules
skill 安装配置到 ~/.agents/skills
mcp 安装配置到 ~/.cursor/mcp.json
hook 安装配置到 ~/.cursor/hooks.json
```

四端共享 Skill，按名称或描述触发，不写进入口规则的模块索引。Skill 和 Hook 优先软链到仓库，软链失败时复制。重装时复用内容相同的 Skill 副本，替换同名软链；同名的实体目录或文件若需替换，先移到 `~/.agents/skill-backups/`，终端会打印备份路径。

### 可选 MCP

安装器只读 [示例](mcps/mcp.example.json) 同目录下的 `mcp.json`，不自动启用示例。缺少源文件时打印 `mcp 未安装`，不删除已注册的服务。首次创建可执行：

```bash
(umask 077; set -C; cat mcps/mcp.example.json > mcps/mcp.json)
```

若文件已存在，上述命令会拒绝覆盖。只保留需要的服务，并核对本机命令、目标环境和权限；数据库查询优先用只读账号。`env` / `headers` 可能以明文写入客户端配置。私有源已经被 Git 忽略，建议执行 `chmod 600 mcps/mcp.json`，不要把凭据放在示例、日志或截图中。

| 客户端 | MCP 默认用户配置 | 安装行为 |
|---|---|---|
| Cursor | `~/.cursor/mcp.json` | 用源文件完整覆盖 |
| Claude Code | `~/.claude.json` | 按名称更新 `mcpServers`，保留其他服务和用户设置；设置 `CLAUDE_CONFIG_DIR` 时写到该目录下的 `.claude.json` |
| Codex | `~/.codex/config.toml` | 使用 Codex CLI 更新同名 `mcp_servers` 表，支持 `CODEX_HOME`。优先从 PATH 查找 CLI，macOS 也会查找 Codex 或 ChatGPT 桌面应用内置的 CLI |
| DeepSeek Harness | `~/.dsh/profiles/desktop/cordis.patch.yml` | 只在 `insert` 的直属插件中按 `mcp-server-<名称>` 替换同名服务，缺失时追加；同名行的 `env`、`headers` 等以仓库为准 |

Claude Code 将命令和 URL 分别注册为 stdio 和 HTTP 服务，也支持显式 SSE。标记 `disabled: true` 的服务从 Claude 用户注册表移除。Codex 支持 stdio 和 HTTP，将 `disabled` 转为 `enabled`，将 `timeout` 作为工具调用超时秒数。Claude Code 的服务配置省略该超时字段。DeepSeek Harness 只支持 stdio 和 streamable-http，服务名限字母、数字、下划线和连字符；`disabled: true` 写成行级 `disabled`，`timeout` 写成毫秒的 `toolCallTimeoutMs`，`env` 和 `headers` 原样写入。

每个配置文件单独原子替换，不是跨文件事务。Hook JSON 损坏、AGENTS.md 受管标记不完整或 DSH 插件 ID 冲突时，请先修复报错文件，再重跑同一条命令。

## 加载方式

| 客户端 | 用户级规则 | Skill 目录 | Hook 配置 |
|---|---|---|---|
| Cursor | `~/.cursor/rules/` | `~/.agents/skills/` | `~/.cursor/hooks.json` |
| Claude Code | `~/.claude/rules/` | `~/.agents/skills/` | `~/.claude/settings.json` |
| Codex | `~/.codex/AGENTS.md` | `~/.agents/skills/` | `~/.codex/hooks.json` |
| DeepSeek Harness | `~/.agents/AGENTS.md` | `~/.agents/skills/` | `~/.dsh/hooks.json` |

Claude Code 使用 [英文规则入口](rules/en/general.mdc)，回复语言跟随用户偏好。入口始终加载，带 `paths` 的规则按文件匹配，仅有描述的专题通过入口中的英文链接查阅。Cursor、Codex 和 DeepSeek Harness 使用 [中文规则入口](rules/general.mdc)；后两者只替换 `AGENTS.md` 中 `zhuud/rule:begin` 与 `zhuud/rule:end` 之间的内容。

Cursor 重装时会清理指向本仓库已删除规则的同名软链。早期安装若使用了文件副本，重装时会保留该副本。

Claude 安装器直接把 Skill 安装到共享目录 `~/.agents/skills/`。`~/.claude/hooks/claude-format.py` 在 `Edit`、`Write` 后执行。重装会迁移旧版生成的规则和 Hook 注册项。设置 `CLAUDE_CONFIG_DIR` 可替换 `~/.claude/`，共享 Skill 目录始终使用 `~/.agents/skills/`。

### DeepSeek Harness

安装器生成 `~/.dsh/hooks.json`，在脚本就绪后写入桌面补丁。即使不安装 MCP，也会注册桥接；已有桥接只更新 `configPath`，保留禁用状态、超时和其他选项。适配器针对 DSH 生成的分行列表；复杂 YAML（如多行标量、别名或自定义标签）不在支持范围，请不要强行覆盖原文件。

**Hook 写入不等于已加载。** `@deepseek-ai/dsh-hooks-claude-code` 是桥接依赖，不一定能在插件页搜索到。安装器会提示缺少的桥接包或协议包，不代装。先核对 DSH 版本；以下只适用于 `0.3.0-rc.1` 且桌面 profile 使用 pnpm 的情况，需要 Node.js 和 pnpm：

```bash
(cd "$HOME/.dsh/profiles/desktop" && pnpm add --save-exact @deepseek-ai/dsh-hooks-claude-code@0.3.0-rc.1 @deepseek-ai/dsh-hook-protocol@0.3.0-rc.1)
```

重启 DSH 后，在有格式化工具的临时项目中编辑源码，检查 `PostToolUse` 是否格式化。`str_replace_editor` 的 `view` 不计入编辑。`bash` 只尝试识别简单输出重定向或补丁，不追踪任意脚本的副作用。

### 格式化与 lint

四端 Hook 只在编辑后格式化，不记录待检查清单，也不在 AI 回复结束时跑 lint 或要求返工。重装会移除本仓库旧版 `Stop` / `stop` 注册项，保留其他 Hook。安装器不修改 Git 配置或业务项目的 CI。

[通用规则第 6 节](rules/general.mdc#6-证据与验证)另行约束 AI 主动执行的命令：日常改动默认静态审查，不重复格式化或自动编译。缺陷修复、重大风险和关键链路保留针对性测试，按用户要求或项目门禁执行的检查不受影响。规则不是终端命令拦截器。

- Go 优先使用目标项目的 golangci-lint 配置，否则使用[仓库模板](lint/golangci.yml)。命名检查不能区分 `UserId` 和 `UserID`，团队的 `Id` 约定仍需评审。
- 前端 Hook 只调用目标项目 `node_modules/.bin` 中的 Prettier，不安装依赖。`.sass` 与 `.scss` 都进入格式化流程；缩进式 Sass 需要项目的格式化工具支持。
- [ESLint 模板](lint/eslint.config.mjs) 需按项目合并；纯 JS 无需类型服务，TS 和 Vue 需要 tsconfig 覆盖。
- `〔lint〕` 表示规则有对应的检查项，不保证所有语义或例外都能由工具判定。

### 提交前和 CI 执行完整 lint

按[项目接入方式](#新项目或团队引用)把本仓库固定到 `.tools/rule`。在业务项目的 Git `pre-commit` 钩子和 CI 检查步骤中分别调用[同一脚本](scripts/lint.py)，任一失败都应阻止提交或合并。已有钩子请合并命令，不要覆盖原有检查。

```sh
# 在业务项目根目录执行，CI 需先检出子模块并准备好项目依赖
python3 .tools/rule/scripts/lint.py || exit $?
```

脚本检查当前工作目录的完整项目，不限于 Git 暂存内容。多模块项目请分别在各模块根目录调用并调整脚本路径。

- `go.mod`：运行 `golangci-lint run ./...`，默认设置子进程 `GOMAXPROCS=2`，可用同名环境变量覆盖。
- `package.json`：运行项目本地 `eslint .`；有 `tsconfig.json` 时再用项目的 `vue-tsc --noEmit` 或 `tsc --noEmit` 检查当前配置。只通过 `references` 聚合子项目时，请保留项目自己的构建和类型检查步骤，脚本不会递归构建引用链。
- 缺少适用的工具、不是上述项目或检查失败时返回非零。脚本不替代项目的格式校验、单测或构建。

## 维护与验证

以 `rules/*.mdc` 为中文原文，`rules/en/` 保存同名英文译文。在同一次变更中同步维护两版。

| 操作 | 同步更新 |
|---|---|
| 新增 | 新条目在两版同一模块使用相同编号。新增模块时成对创建文件，在中英文 `general.mdc` 的模块索引中分别登记本语言的本地链接和远程备用链接。 |
| 修改 | 对照更新适用范围、加载条件、约束强度、例外和示例。调整编号或文件名时，同步更新两个入口及所有受影响的引用。 |
| 删除 | 同时删除两版对应条目。删除整个模块时，同时删除文件对、两个入口中的索引行，以及其他规则、Skill 和文档中的失效引用。 |

新增、调整或删除由 lint 强制的条目时，同步更新两版的 `〔lint〕` 标记和 `lint/` 中对应的配置与编号注释。Claude 的回复语言跟随用户偏好，译文仍须保留原文对代码注释等产物的语言要求。

`scripts/check.py` 校验双语规则的加载条件、编号、约束强度与 lint 标记，并检查 Skill 入口、已声明的可执行命令和本地链接。正文等价性、业务边界与例外仍需人工复核。安装回归使用临时 HOME 和独立仓库夹具，不依赖私有 MCP 配置。

```bash
python3 scripts/check.py
python3 -m unittest discover -s scripts
shellcheck scripts/install.sh
python3 -m compileall -q hooks scripts
git diff --check
```

[CI](.github/workflows/check.yml) 还会安装 SQLQuery 和 Wharf 的测试依赖，运行六套技能测试。校验通过后，按需重新运行对应客户端的安装命令以更新生成文件。

## 新项目或团队引用

推荐用 Git 子模块锁定版本，规则仓库和业务仓库分开升级：

```bash
git submodule add https://github.com/zhuud/rule.git .tools/rule
git -C .tools/rule checkout <tag-or-commit>

# 在业务项目根目录执行，安装到当前用户的 Agent 配置
.tools/rule/scripts/install.sh cursor
.tools/rule/scripts/install.sh claude
.tools/rule/scripts/install.sh codex
.tools/rule/scripts/install.sh deepseek
```

固定版本后，把子模块提交到业务仓库；升级时只更新子模块提交并重新运行对应安装命令。CI 可直接运行 `python3 .tools/rule/scripts/check.py`，检查规则仓库自身的编号、引用、链接、frontmatter 和预算。团队还应在业务项目保留最终的 formatter、ESLint、golangci-lint、测试和例外配置，规则文本不会替代这些执行工具。

无法使用 Git 子模块时，可以固定 commit 复制 `rules/`、`skills/`、`hooks/`、`lint/` 和 `scripts/`，再执行同样的安装命令。保留这份本地副本，供已安装的软链和规则索引读取。

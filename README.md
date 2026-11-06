# zhuud/rule

面向 Cursor、Claude Code 和 Codex 的项目规则与 Agent Skill 集合。规则提供可检索的工程约定，Skill 提供按任务调用的工作流；真正可执行的格式化、lint、测试和 CI 仍由目标项目负责。

## 能做什么

- `rules/general.mdc`：通用入口、需求分流、风险治理、验证和交付格式。
- 前端规则按职责拆分：
  - `style-js-ts.mdc`：JavaScript / TypeScript 类型、异步、模块和目录。
  - `style-vue.mdc`：Vue 3 SFC、响应式、composable、Router 和 Pinia。
  - `style-css.mdc`：CSS、Sass、Less、token、布局和可访问性。
  - `style-web-security.mdc`：XSS、URL、凭证、CSRF、postMessage 和敏感数据。
  - `style-web-quality.mdc`：性能、构建、依赖审计和 CI 质量门禁。
- `style-go.mdc`、`style-go-io.mdc`、`style-go-test.mdc`：Go 及外部 IO、测试规范。
- `style-vue-admin.mdc`、`style-vue-lib.mdc`：Vue 中后台、组件库、monorepo 与 SSR 专题。
- `schema-mysql.mdc`：MySQL DDL 和迁移约定。
- `skills/`：`guide-concept`、`plan-project`、`plan-requirement`。

规则编号是跨文件引用的契约。`BASE`、`CODE`、`STATE`、`UI`、`QA`、`SAFE`、`TOOL`、`NAME` 等语义前缀保留；升级、整理或新增同类规则时，可在原前缀内重新排列编号并同步更新引用。新增独立模块可使用 `GO-*`、`VUE-*`、`ADMIN-*`、`MYSQL-*`。

## 安装

在本仓库根目录执行。需要 Bash、Python 3.9+ 和目标客户端已经安装。

```bash
# 一次安装 Cursor 用户级 Rule、Skill、Hook
scripts/install.sh cursor

# 一次安装 Codex 用户级 Rule、Skill、Hook
scripts/install.sh codex
```

安装器只接受 `cursor` 和 `codex` 两个参数。规则、Skill 和 Hook 都安装到用户级目录；默认强制覆盖，优先软链，软链失败时复制。

## 加载方式

Cursor 用户级规则位于 `~/.cursor/rules/`，Hook 配置位于 `~/.cursor/hooks.json`。Codex 用户级规则入口位于 `~/.codex/AGENTS.md`，Hook 配置位于 `~/.codex/hooks.json`。两边的 Skill 都位于 `~/.agents/skills/`。规则按客户端的匹配机制加载，Skill 按名称或描述调用，Hook 在对应事件触发。

不同客户端的上下文加载语义不同，规则文本不等于执行约束。需要强制的行为应在目标项目配置 formatter、ESLint、golangci-lint、hook、测试或 CI，并在规则编号后标记 `〔lint〕`。

## 维护与验证

```bash
python3 scripts/check.py
python3 -m compileall -q hooks scripts
git diff --check
```

规则改动后同步更新 `rules/general.mdc` 的模块索引和依赖链接。编号调整时同步更新跨文件引用；只改一处正文，其他模块通过编号或链接引用。安装器生成的文件不要手工维护，重新运行安装命令即可更新。

## 新项目或团队引用

推荐用 Git 子模块锁定版本，规则仓库和业务仓库分开升级：

```bash
git submodule add https://github.com/zhuud/rule.git .tools/rule
git -C .tools/rule checkout <tag-or-commit>

# 在业务项目根目录执行，安装到当前用户的 Agent 配置
.tools/rule/scripts/install.sh cursor
.tools/rule/scripts/install.sh codex
```

固定版本后，把子模块提交到业务仓库；升级时只更新子模块提交并重新运行对应安装命令。CI 可直接运行 `python3 .tools/rule/scripts/check.py`，检查规则仓库自身的编号、引用、链接、frontmatter 和预算。团队还应在业务项目保留最终的 formatter、ESLint、golangci-lint、测试和例外配置，规则文本不会替代这些执行工具。

无法使用 Git 子模块时，可以固定 commit 复制 `rules/`、`skills/`、`lint/` 和 `scripts/`，再执行同样的安装命令。用户级配置只在本机安装，不应依赖业务仓库运行时目录。

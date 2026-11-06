# 规则仓库维护约定

本文只在修改本仓库时适用，不随规则安装。

## 结构

| 层 | 位置 | 加载方式 | 预算 |
|---|---|---|---|
| 入口 | `rules/general.mdc` | `alwaysApply: true`；Claude Code 由 `claude` 生成无 `paths` 的规则，Codex 由 `codex` 写入 `AGENTS.md` | ≤ 120 行 |
| 风格 | `rules/style-*.mdc`、`rules/schema-*.mdc` | JS/TS、Vue、CSS、安全按职责拆分并按 `globs` 加载；测试按测试文件 `globs` 加载；质量与 CI 及低频专题（外部 IO、组件库与 SSR、中后台）只写 `description`，按描述加载 | 前端拆分模块目标 ≤ 100 行，其他核心 ≤ 200 行，专题 ≤ 100 行，硬上限 500 |
| 流程 | `skills/<name>/SKILL.md`，细则放同目录 `reference.md` | Skill，按描述或名称调用 | `SKILL.md` ≤ 500 行 |
| 强制 | `lint/`、`hooks/lib.py`、`hooks/cursor/`、`hooks/codex/`、`hooks/claude/` | lint 配置供项目使用；Cursor、Codex、Claude Code 共用同一套格式化和 lint，只是事件适配不同 | — |
| 工具 | `scripts/` | `install.sh` 安装，`check.py` 校验 | — |

依赖方向：Skill 和风格规则依赖入口，入口只通过模块索引指向它们；风格规则之间只单向引用：专题与测试规则依赖所属语言的核心规则，核心规则只在开头列出它们。

## 编写

- 只服务一个 agent 的目录、文件和安装子命令必须写出该 agent，如 `hooks/cursor/`、`hooks cursor`。多个 agent 共用的不写 agent 名。
- 每条规则只有一个归属模块，其他模块用编号或章节名引用，不复制正文。跨模块共享的约定（规范用语、澄清、证据与验证、风险、方案变化、交付）归 `general.mdc`。
- 前端规则拆为 JS/TS、Vue、CSS、Web 安全、Web 质量五个模块；模块之间只通过入口和依赖链接关联。
- 约束类写规则，带输出模板的工作流写 Skill。能由 formatter、linter 或 hook 强制的，优先配工具，不写进规则。
- 只写和通用习惯不同的约定，以及模型反复犯的错；低频场景放专题规则，不堆进核心层。模型本来就会的常识、写给维护者的说明和章节导航表不写进规则。示例只给反直觉的规则配，不覆盖规则正文。
- 规则 `description` 写清适用任务和不适用的边界，不放链接；`globs` 用逗号分隔，不用花括号。Skill 的 `description` 用第三人称，同时写做什么和何时用。
- 跨模块链接写本地相对路径，不存在则读 `https://github.com/zhuud/rule/blob/master/<仓库内路径>`。依赖在文件开头声明一次。
- 由 lint 强制的条目在编号后标〔lint〕，正文压到一句；lint 配置注释标注对应编号，`check.py` 校验两边一致。
- 规则编号按语义前缀管理：`BASE`、`CODE`、`STATE`、`UI`、`QA`、`SAFE`、`TOOL`、`NAME` 等已有前缀保留；升级、整理或新增同类规则时可在原前缀内重新排列编号，并同步更新所有跨文件引用。新增模块可使用 `GO-*`、`VUE-*`、`ADMIN-*`、`MYSQL-*`，同时登记到 `general.mdc` 的模块索引。
- `MUST` 只用于能从代码、配置或输出客观判断的要求，其余用 `SHOULD`。用语定义见 `general.mdc`，各模块不重复定义。

## 校验与安装

```bash
python3 scripts/check.py                       # 编号、引用、链接、索引登记、〔lint〕一致、frontmatter、行数预算
scripts/install.sh cursor                      # 安装 Cursor 用户级 Rule、Skill、Hook
scripts/install.sh codex                       # 安装 Codex 用户级 Rule、Skill、Hook
```

安装器只接受 `cursor` 或 `codex`；默认强制覆盖，优先软链，失败时复制。Cursor 目标为 `~/.cursor/rules/`、`~/.cursor/hooks.json`；Codex 目标为 `~/.codex/AGENTS.md`、`~/.codex/hooks.json`。两边的 Skill 都安装到 `~/.agents/skills/`。Codex 的 `~/.codex/rules/*.rules` 是命令审批策略，不放代码规范。

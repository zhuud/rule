# 规则仓库维护约定

本文只在修改本仓库时适用，不随规则安装。

## 结构

| 层 | 位置 | 加载方式 | 预算 |
|---|---|---|---|
| 入口 | `rules/general.mdc`、`rules/en/general.mdc` | `alwaysApply: true`；Claude Code 将英文入口生成为无 `paths` 的规则，Codex 将中文入口写入 `AGENTS.md` | ≤ 120 行 |
| 风格 | `rules/*.mdc` 与 `rules/en/` 下的同名译文 | Go 规则匹配 `.go` 文件，前端测试按测试文件匹配。Web 工程专题通过描述或入口索引选用 | 前端拆分模块目标 ≤ 100 行，其他核心 ≤ 200 行，专题 ≤ 100 行，硬上限 500 |
| 流程 | `skills/<name>/SKILL.md`，细则放同目录 `reference.md` | Skill，按描述或名称调用 | `SKILL.md` ≤ 500 行 |
| 强制 | `lint/`、`hooks/lib.py`、`hooks/cursor/`、`hooks/codex/`、`hooks/claude/`、`hooks/deepseek/` | lint 配置供项目使用；Cursor、Codex、Claude Code、DeepSeek Harness 只在编辑后执行格式化，完整 lint 由业务项目在提交前和 CI 调用 `scripts/lint.py` | — |
| 工具 | `scripts/` | `install.sh` 安装规则、Skill、Hook 和可选 MCP。`check.py` 校验仓库，两者共用 `rule_source.py` 解析规则头部。`test_install.py` 通过安装命令测试四个客户端 | — |

依赖方向：风格规则依赖入口，入口通过模块索引指向它们。Skill 依赖入口的澄清、风险与交付约定，按 description 调用，不写入模块索引。风格规则之间只单向引用：专题与测试规则依赖所属语言的核心规则，核心规则只在开头列出它们。

## 编写

- 只服务一个客户端的目录、文件和安装命令必须写出客户端名，如 `hooks/cursor/`、`scripts/install.sh cursor`。多个客户端共用的文件使用通用名称。
- 以 `rules/` 的中文规则为准，同步维护 `rules/en/` 的同名译文，包括加载条件、编号、强度和 lint 标记。英文入口的回复语言（跟随用户偏好）和 Claude Code 入口说明是有意差异，不按中文回改。增删模块时同步更新两个入口，以及规则、Skill、文档和安装测试中的引用。
- 每条规则只有一个归属模块，其他模块用编号或章节名引用，不复制正文。跨模块共享的约定（规范用语、澄清、证据与验证、风险、方案变化、交付）归 `general.mdc`。
- JS/TS、Vue、CSS 和前端测试按文件类型加载。浏览器安全、质量与 CI、组件库发布、SSR 和中后台按场景分章收录在 Web 工程专题。JS/TS 与 CSS 规则按需引用安全章节。
- 约束类写规则，带输出模板的工作流写 Skill。能由 formatter、linter 或 hook 强制的，优先配工具，不写进规则。
- 只写和通用习惯不同的约定，以及模型反复犯的错；低频场景放专题规则，不堆进核心层。模型本来就会的常识、写给维护者的说明和章节导航表不写进规则。示例只给反直觉的规则配，不覆盖规则正文。
- 规则 `description` 写清适用任务和不适用的边界，不放链接；`globs` 用逗号分隔，不用花括号。Skill 的 `description` 用第三人称，同时写做什么和何时用。
- 跨模块链接写本地相对路径，不存在则读 `https://github.com/zhuud/rule/blob/master/<仓库内路径>`。依赖在文件开头声明一次。
- 由 lint 强制的条目在编号后标〔lint〕，正文压到一句；lint 配置注释标注对应编号，`check.py` 校验两边一致。
- 规则编号按语义前缀管理：`BASE`、`CODE`、`STATE`、`UI`、`QA`、`SAFE`、`TOOL`、`NAME` 等已有前缀保留；升级、整理或新增同类规则时可在原前缀内重新排列编号，并同步更新所有跨文件引用。新增模块可使用 `GO-*`、`VUE-*`、`ADMIN-*`、`MYSQL-*`、`PROTO-*`、`HTTP-*`、`TEST-*`，同时登记到 `general.mdc` 的模块索引。
- `MUST` 只用于能从代码、配置或输出客观判断的要求，其余用 `SHOULD`。用语定义见 `general.mdc`，各模块不重复定义。

## 校验与安装

仓库 CI 执行以下检查。安装测试使用临时用户目录。

```bash
python3 scripts/check.py
python3 -m unittest discover -s scripts
shellcheck scripts/install.sh
```

运行 `scripts/install.sh cursor`、`scripts/install.sh claude`、`scripts/install.sh codex` 或 `scripts/install.sh deepseek` 更新对应客户端。四端共用 `~/.agents/skills/`。仓库中存在 `mcps/mcp.json` 时，安装器也会更新该客户端的 MCP 配置。Codex 的 `~/.codex/rules/*.rules` 专用于命令审批。各端配置路径和合并方式见 [README](README.md#安装)。

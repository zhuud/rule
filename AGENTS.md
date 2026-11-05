# 规则仓库维护约定

本文只在修改本仓库时适用，不随规则安装。

## 结构

| 层 | 位置 | 加载方式 | 预算 |
|---|---|---|---|
| 入口 | `rules/general.mdc` | `alwaysApply: true`；Codex、Claude Code 经 `install.sh agents` 写入受管区块 | ≤ 120 行 |
| 风格 | `rules/style-*.mdc`、`rules/schema-*.mdc` | 核心层按语言 `globs` 加载；测试按测试文件 `globs` 加载；低频专题（外部 IO、组件库与 SSR、中后台）只写 `description`，按描述加载 | 核心层目标 ≤ 200 行，专题 ≤ 100 行，硬上限 500 |
| 流程 | `skills/<name>/SKILL.md`，细则放同目录 `reference.md` | Skill，按描述或名称调用 | `SKILL.md` ≤ 500 行 |
| 强制 | `lint/`、`hooks/` | lint 配置供项目使用；hook 编辑后格式化、结束前回报 lint 与类型错误 | — |
| 工具 | `scripts/` | `install.sh` 安装，`check.py` 校验 | — |

依赖方向：Skill 和风格规则依赖入口，入口只通过模块索引指向它们；风格规则之间只单向引用：专题与测试规则依赖所属语言的核心规则，核心规则只在开头列出它们。

## 编写

- 每条规则只有一个归属模块，其他模块用编号或章节名引用，不复制正文。跨模块共享的约定（规范用语、澄清、证据与验证、风险、方案变化、交付）归 `general.mdc`。
- 约束类写规则，带输出模板的工作流写 Skill。能由 formatter、linter 或 hook 强制的，优先配工具，不写进规则。
- 只写和通用习惯不同的约定，以及模型反复犯的错；低频场景放专题规则，不堆进核心层。模型本来就会的常识、写给维护者的说明和章节导航表不写进规则。示例只给反直觉的规则配，不覆盖规则正文。
- 规则 `description` 写清适用任务和不适用的边界，不放链接；`globs` 用逗号分隔，不用花括号。Skill 的 `description` 用第三人称，同时写做什么和何时用。
- 跨模块链接写本地相对路径，不存在则读 `https://github.com/zhuud/rule/blob/master/<仓库内路径>`。依赖在文件开头声明一次。
- 由 lint 强制的条目在编号后标〔lint〕，正文压到一句；lint 配置注释标注对应编号，`check.py` 校验两边一致。
- 规则编号是对外契约，不改号：同一前缀内按出现顺序递增；删除的编号作废不复用，允许不连续；新增编号接在该前缀当前最大号之后，放不进对应位置时另起小节。删除规则后同步修正所有引用。新增模块同步登记到 `general.mdc` 的模块索引。
- `MUST` 只用于能从代码、配置或输出客观判断的要求，其余用 `SHOULD`。用语定义见 `general.mdc`，各模块不重复定义。

## 校验与安装

```bash
python3 scripts/check.py                     # 编号、引用、链接、索引登记、〔lint〕一致、frontmatter、行数预算
scripts/install.sh rules <项目目录>          # 规则软链到 <项目目录>/.cursor/rules/
scripts/install.sh skills [Skill 目录]       # Skill 软链到 ~/.agents/skills/（Cursor 与 Codex 共用）
scripts/install.sh hooks                     # hook 软链到 ~/.cursor/hooks/，合并 ~/.cursor/hooks.json
scripts/install.sh agents <AGENTS.md 路径>   # 在 AGENTS.md 中写入或更新入口规则的受管区块
```

Claude Code：`scripts/install.sh agents ~/.claude/CLAUDE.md` 写入入口，`scripts/install.sh skills ~/.claude/skills` 安装 Skill；风格规则按入口的模块索引按需读取。

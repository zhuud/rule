---
name: gitlab
description: 以本人身份在公司自建 GitLab 搜索项目、克隆仓库、切换功能分支、推送分支并创建合并请求，所有操作经本 Skill 的脚本完成并输出 JSON。用户要求找仓库、拉代码、切分支、推代码、建 MR，或宿主按 task-flow 约定调用脚本时使用；Issue、流水线、项目设置和其他 Git 实例不在本 Skill。
---

# GitLab 仓库操作

使用当前 Skill 目录下的 `bin/gitlab`，下文命令中的 `gitlab` 指它。推送走本人的 SSH 身份，搜索与 MR 走 `glab` 登录态，两者由本人一次性配置，见[安装与排障](reference.md)。宿主按 [task-flow §3.5](../../dsh/task-flow/PLAN.md) 直接调用同一脚本：退出码 0 表示成功，stdout 一行 JSON，凭据不经参数。

首次使用或退出码为 2 时先执行 `gitlab status`，再按表选择命令。

| 用户意图 | 命令 | 行为 |
|---|---|---|
| 「找一下 xx 仓库」 | `gitlab search --query <词> [--membership] [--group <群组>]` | 列出路径、默认分支和最近活动时间；多个结果时列给用户选，不猜。 |
| 「拉下来」「切到 feature-123」 | `gitlab repo-resolve --app <名>`，再 `gitlab clone --repo <路径> [--branch <分支> [--base <分支/标签/完整SHA>]]` | 解析出唯一仓库后克隆到工作目录；远端已有该分支则检出跟踪，否则从 `--base`（缺省为默认分支）新建，输出 `base_sha`。 |
| 推送前核对 | `gitlab preview --repo <目录> --branch <分支>` | 先 `fetch` 默认分支，输出 `head`、相对 `origin/<默认分支>` 的 `commits`、`files` 与 `shortstat`。 |
| 「推上去」 | `gitlab push --repo <目录> --branch <分支> [--expect-sha <SHA>]` | 只推非默认分支；按完整 SHA 推送并用 `ls-remote` 读回，输出推送前后 SHA 和 MR 创建链接。 |
| 「建个 MR」 | `gitlab mr-create --repo <目录> --source <分支> --target <分支> [--title <标题>]` | 同源同目标的打开 MR 已存在时直接返回其链接，不重复创建。 |
| 「登录了吗？」 | `gitlab status` | 验证 glab 登录态、当前用户与工作目录，不发起登录。 |

## 流程

1. **搜索**：`search` 命中多个时，把 `path`、`default_branch`、`last_activity_at` 列给用户选；`repo-resolve` 退出 3 时把 `candidates` 原样列出。
2. **克隆**：目录已存在时脚本只核对 origin 并 `fetch`，不覆盖；origin 与解析结果不一致会退出 1，交用户决定。
3. **提交**：在功能分支上提交；工作树有未提交改动或未跟踪文件时脚本不切换分支（退出 5），先问用户怎么处理，不 stash、不 reset。
4. **推送**：推送前执行 `preview`，把 `commits`、`shortstat` 与 `files` 展示给用户，用其 `head` 作 `push --expect-sha`。退出 6 表示远端拒绝（非快进或受保护分支），停下汇报；需要 rebase 时先征得同意，不改写历史、不强推。
5. **MR**：推送后把输出里的 `mr_url` 交给用户；用户要建 MR 时再执行 `mr-create`。

## 确认规则

- 推默认分支、受保护分支必须本人看过 `preview` 输出并明确同意后，才加 `--allow-default-branch`；没有此参数脚本一律拒绝。
- 宿主已审批的推送把审批绑定的 40 位完整 SHA 传给 `--expect-sha`（缩写退出 1），HEAD 不一致时退出 7；推送后远端读回不一致退出 8。不得去掉该参数重试。
- `--idempotency-key` 由调用方生成并在重试时复用；重复推送返回 `up_to_date: true` 视为成功。

## 禁止

- 不回显令牌，不执行 `glab auth status --show-token`，不把令牌写进文件、命令参数或对话。令牌只由 `glab auth login` 存入系统钥匙串。
- 不绕过脚本直接 `git push` 到 `gitlab.sy.soyoung.com`；不用 `--force`、`+refspec`。
- 不克隆到工作目录（默认 `~/Code`，`GITLAB_WORKSPACE_ROOT` 可改）之外，不在规则仓库内部克隆。
- origin 的 host 不是 `GITLAB_HOST`（默认 `gitlab.sy.soyoung.com`）时停止，不替换远端继续推。

## 汇报

按[通用规则的交付格式](../../rules/general.mdc)报告：仓库 `path`、分支、`before`/`after` SHA、`mr_url`；失败时给出退出码与 stderr 的那一行原因，不贴整段 git 输出。

# 安装与排障

需要 macOS 或 Linux、Python 3.9+、git，以及官方 CLI `glab`（Homebrew：`brew install glab`）。SSH 推送用本人已有的 SSH key；搜索与 MR 需要 `glab` 登录态。两者都要求能访问公司内网或 VPN。

仓库的 `scripts/install.sh codex`、`claude` 或 `cursor` 会把本 Skill 软链到 `~/.agents/skills/gitlab`，安装后可直接运行 `"$HOME/.agents/skills/gitlab/bin/gitlab" status`。只安装此 Skill 时，在仓库根目录执行：

```sh
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/gitlab" "$HOME/.agents/skills/"
glab auth login --hostname gitlab.sy.soyoung.com --api-protocol https --git-protocol ssh --stdin < 存有令牌的文件
"$HOME/.agents/skills/gitlab/bin/gitlab" status
```

## 凭据

- 个人访问令牌在 GitLab「用户设置 → 访问令牌」创建：搜索与解析只需 `read_api`，`mr-create` 需要 `api`；Git 走 SSH，不需要 `write_repository`。建议 90 天过期，到期重新执行 `glab auth login`；撤销在同一页面完成，Agent 与宿主两条路径同时失效。
- `glab auth login` 在 macOS 上把令牌存入系统钥匙串，`glab auth status` 可验证。脚本不读取、不打印令牌；`GITLAB_TOKEN` 环境变量只在 CI 临时使用，glab 会优先采用它。
- 推送凭据是 SSH key（`ssh -T git@gitlab.sy.soyoung.com` 应回 `Welcome to GitLab, @<用户>`）。脚本以 `BatchMode` 运行 ssh，key 有口令而未加载 agent 时直接失败而不是挂起。

## 配置

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `GITLAB_HOST` | `gitlab.sy.soyoung.com` | 唯一允许的远端 host；不符即退出 1 |
| `GITLAB_WORKSPACE_ROOT` | `~/Code` | `clone` 的默认目录和 `--dest` 的允许范围 |
| `GITLAB_API_TIMEOUT` | 30 秒 | 单次 API 调用超时 |
| `GITLAB_GIT_TIMEOUT` | 600 秒 | clone、fetch、push 超时 |
| `GITLAB_TOKEN` | 空 | 仅 CI 用；本机走钥匙串 |

## 退出码

| 退出码 | 含义 | 处理 |
|---|---|---|
| 0 | 成功；stdout 一行 JSON | — |
| 1 | `FAIL`：参数错误（含未知子命令、缺必填参数、非 40 位 `--expect-sha`、`--base` 未配 `--branch`）、host 不符、origin 不一致、API 或 git 失败 | 读 stderr 那一行，不改参数硬试 |
| 2 | `AUTH`：未安装 glab、未登录、401/403 | `brew install glab`、`glab auth login`；检查令牌作用域 |
| 3 | `AMBIGUOUS`：`repo-resolve` 多个候选 | 把 `candidates` 列给用户选 |
| 4 | `NOT_FOUND`：仓库或 `--base` 基线不存在 | 确认仓库路径、基线或权限 |
| 5 | `REFUSED`：默认分支推送、工作树有改动或未跟踪文件不切分支、已有分支不包含 `--base` | 用户确认后加 `--allow-default-branch`；或先处理改动 |
| 6 | `REJECTED`：远端拒绝（非快进、受保护分支） | `fetch` 后征得同意再 rebase，不强推 |
| 7 | `VERSION_MISMATCH`：HEAD 与 `--expect-sha` 不一致 | 重新审批，不去掉参数重试 |
| 8 | `READBACK_MISMATCH`：推送后 `ls-remote` 读回失败或远端分支不是推送的 SHA；JSON 带 `remote_sha`、`head` | 停下汇报，不重推；先查远端是否被他人或钩子改动 |

失败时 stdout 仍是 JSON：`ok: false`，`code` 为上表名称，`message` 与 stderr 同一行。

## 宿主接入（task-flow §3.5）

- `repo-resolve --app <应用名>` 返回 `path`、`ssh_url`、`web_url`、`default_branch`；映射缺失时先调它，退出 3/4 时问用户。
- `preview --repo <目录> --branch <分支>` 返回 `head`、`default_branch`、`commit_count`、`commits`（`sha`、`subject`，至多 30 条）、`file_count`、`files`（`path`、`added`、`deleted`，至多 30 条）、`shortstat`；只 `fetch` 默认分支，不改工作树。
- `push --repo <目录> --branch <分支> --expect-sha <审批绑定的 40 位 SHA> --idempotency-key <键>` 返回 `before`、`after`（完整 SHA）、`up_to_date`、`mr_url`。用 `execFile` 直调、`shell: false`；stdout 不超过 2 KB，stderr 不超过一行。
- `mr-create --repo <目录或路径> --source <分支> --target <分支>` 返回 `url`、`iid`、`existing`；同源同目标的打开 MR 已存在时不重复创建。
- 推送以 `<完整SHA>:refs/heads/<分支>` 发送到 origin URL，发送后 `ls-remote` 读回目标分支，不一致退出 8；不发送 `+refspec`。宿主推送的其余开通条件见[工作区与逐仓交付](../../dsh/task-flow/PLAN.md#53-独立工作区验证与逐仓交付)。
- `clone --branch <分支> --base <基线>` 从显式基线新建分支（先按 `origin/<基线>`、再按标签、再按 SHA 解析），返回 `base_sha`；分支已存在时只校验基线是其祖先。脏树检查计入未跟踪文件。
- `clone --dest` 只接受工作目录之内的路径，对应 task-flow §4.5 的路径约束。

## 版本记录

2026-12-04 本机验证：GitLab 19.6.2 CE、glab 1.135.0、git 2.39.5、Python 3.9.6。`status`、`search`、`repo-resolve`、`clone` 对真实实例通过；`push`、`mr-create` 以本地 bare 仓库和伪造的 `glab` 回归，真实推送待沙箱项目验证。

离线回归：在本目录运行 `python3 -m unittest discover -s tests`。测试用临时 bare 仓库和伪造的 `glab`，并禁止 ssh，不需要网络或真实账号。

---
name: sy-sso
description: 使用 sy-sso status 检查新氧 SSO 登录状态，使用 sy-sso login 复用会话或在本人私有对话中展示飞书登录二维码。当用户要求登录公司 SSO、恢复登录或检查状态时使用；不负责业务系统授权或查询。
---

# 新氧 SSO 登录

| 用户意图 | 命令 | 行为 |
|---|---|---|
| 「登录了吗？」 | `sy-sso status` | 只验证当前会话，不发起扫码。 |
| 「帮我登录」 | `sy-sso login` | 先查状态；已登录就直接成功，仅当需要授权才开始扫码。不要再单独执行一次 status。 |

命令随 Skill 分发。若 PATH 中找不到，使用本 Skill 目录下的 `bin/sy-sso`（如 `"$HOME/.agents/skills/sy-sso/bin/sy-sso" status`）。依赖公司内网及本机已安装的 [sso-cli](https://gitlab.sy.soyoung.com/wangshuai1/sso-cli)，不需要业务系统名或 URL。安装及错误码见[检查与排障](reference.md)。

## 在当前私有对话扫码

1. 仅在本人发起的私有对话和本人控制的本机账号中运行 `sy-sso login`。使用能保留进程并读取中间 stderr 的工具，首次短暂等待。已有有效会话时命令直接结束，不要等待二维码。
2. 若本次进程 stderr 出现 `二维码图片：`，取该行的 PNG 绝对路径，立即在同一私有对话的进度回复正文嵌图：`![新氧 SSO 飞书扫码登录](<实际 PNG 绝对路径>)`。替换路径，不加代码块；提示本人用飞书扫码并确认。不要回显整段 stderr、上传图床或转发消息。
3. 展示后等待**同一进程**结束。仅在退出码 0 且 stdout JSON 为 `ok: true`、`code: AUTHENTICATED` 时报告登录成功。退出后临时图片会清理；超时、拒绝或取消不算成功，不循环发码。

若宿主不能私下展示本机图片，停止 Agent 侧的登录，请用户在自己终端运行 `sy-sso login`。需要复核时在同机同用户环境运行 `sy-sso status`，不索要二维码、授权链接或凭据。

登录成功即结束。结果只验证当前 CLI 的 SSO 身份，不代表某个下游系统已经授权，也不创建浏览器会话。不读取、导出或注入 Cookie、token 或会话文件。

---
name: sy-sso
description: 登录新氧 PM、SQLQuery 或 Wharf，检查现有登录态，并为对应业务 Skill 提供应用会话。用户要求登录或检查登录状态时使用，需授权时由本人飞书扫码。
---

# 新氧登录态

使用当前 Skill 目录下的 `bin/sy-sso`。验证已有会话和扫码都需要公司内网或 VPN。安装、接口、环境变量与排障见[安装及排障](reference.md)。

| 用户意图 | 命令 | 行为 |
|---|---|---|
| 「登录 PM / SQLQuery / Wharf」 | `sy-sso login --system <系统>` | 先查该系统已有登录态；有效就直接成功。PM 与 SQLQuery 共用安全网关会话：先登录其中一个，另一个不再扫码。仅当需要授权时才开始扫码；不要再单独执行一次 status。 |
| 「登录了吗？」 | `sy-sso status --system <系统>` | 只验证该系统的登录态，不发起授权，也不扫码。 |
| 「内部系统还能不能用？」 | 逐个 `sy-sso status --system <系统>` | 三个系统的登录态相互独立判断：PM 就绪不代表 Wharf 就绪。 |

`--system` 必填，只接受 `pm`、`sqlquery`、`wharf`。成功时 stdout 为一行 JSON：`{"ok": true, "code": "AUTHENTICATED", "system": "<系统>"}`，`status` 另带 `user`（经应用验证的账号）；退出 0。

## 在当前私有对话扫码

1. 仅在本人发起的私有对话和本人控制的本机账号中运行 `sy-sso login --system <系统>`。使用能保留进程并读取中间 stderr 的工具，首次短暂等待。已有有效会话时命令直接结束，不要等待二维码。
2. 若本次进程 stderr 出现 `二维码图片：`，技能已用系统默认看图程序在本机打开该 PNG（`SY_SSO_QR_OPEN=0` 可关闭）。立即在同一私有对话的进度回复正文提示本人「二维码已在本机打开，请用飞书扫码并确认」；宿主能渲染本机图片时同时嵌图 `![新氧扫码登录](<实际 PNG 绝对路径>)`（替换路径，不加代码块），不能确认本人看得到图片时直接给出绝对路径让本人 `open`。不要回显整段 stderr、上传图床或转发消息。
3. 展示后等待**同一进程**结束。仅在退出码 0 且 stdout JSON 为 `ok: true`、`code: AUTHENTICATED` 时报告登录成功。退出后临时图片会清理；超时、拒绝或取消不算成功，不循环发码。

若宿主不能私下展示本机图片，停止 Agent 侧的登录，请用户在自己终端运行同一命令。需要复核时在同机同用户环境运行 `sy-sso status --system <系统>`，不索要二维码、授权链接或凭据。

## 业务 Skill 如何使用

业务 Skill 不自己登录：每次命令通过 `from sy_sso import auth` 取 `auth.app_session("<系统>")`，得到带 `origin`、`user` 与 `get` / `post_json` / `post_multipart` / `websocket` / `identity_guard` / `redact` 的应用会话；遇 `AUTH_REQUIRED` 时提示本人运行 `sy-sso login --system <系统>`，不自动弹码。错误码、定位 sy-sso、输出脱敏等共用能力只从 `sy_sso.bridge` 取。接口细节见[登录接口](reference.md#登录接口)。

登录成功即结束。结果只表示该系统的登录态已验证，不代表下游业务权限；会话由本 Skill 保存在用户私有目录中，不要手工查看、导出或向其他客户端注入 Cookie、token 或会话文件。

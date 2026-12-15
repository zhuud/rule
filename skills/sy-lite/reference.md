# 安装与调用

## 安装与登录

macOS/Linux，Python 3.9+，公司内网或 VPN，只用标准库。**登录态由 `sy-sso` 提供**：把 `skills/sy-sso/` 与 `skills/sy-lite/` 一起装进 `~/.agents/skills/`（仓库安装器会同时处理）；`sy-lite` 默认找同级目录的 `sy-sso`，其他布局用 `SY_SSO_HOME` 指向 `sy-sso` 目录。入口是 `bin/sy-lite`，文档中的 `sy-lite <子命令>` 即该入口。

```sh
S="$HOME/.agents/skills/sy-lite"
"$S/bin/sy-lite" login      # 静默换取 Lite 应用会话；网关会话失效时提示本人运行 sy-sso login --system pm
"$S/bin/sy-lite" status
"$S/bin/sy-lite" get "/chengzhao/prototypes/pea-card/versions/v42/?phase=none"
"$S/bin/sy-lite" get "./app.js?v=cd7b998e3498" --base "/chengzhao/prototypes/pea-card/versions/v42/?phase=none" --output ./app.js
```

`SY_LITE_ORIGIN` 可把 Lite 源指向回环地址（离线测试用）；生产环境固定 `https://lite.sy.soyoung.com`，非 HTTPS 且非回环的值按 `CONFIG_ERROR` 拒绝。

## 鉴权方式（已用真实请求验证）

Lite 未登录时把请求 302 到**测试网关** `security-test.sy.soyoung.com` 的 `/api/g/sso/login/api/authorize`（`client_id=lite_sy_soyoung_com`、`response_type=code`、`redirect_uri=https://lite.sy.soyoung.com/_/auth/callback`）。实测结论：

| sy-sso 登录态 | 能否授权 Lite | 证据 |
|---|---|---|
| 安全网关会话 `gateway.json`（源 `https://security.soyoung.com`，PM 与 SQLQuery 共用） | 能，静默完成 | 带网关 `sy_sso_token` 请求 authorize → 302 到 `/api/g/sso/login/system`（不是扫码页）→ 302 到 Lite `/_/auth/callback?code=…&once_token=…` → Lite 下发本域 `sy_sso_token` + `secgate_token`（Path=/、HttpOnly、约 6 天）→ 原型页面 200 |
| 通用 SSO 会话 `sso.json`（Wharf 使用） | 不能 | `sso.sy.soyoung.com/authorize?client_id=lite_sy_soyoung_com` 返回 `{"code":200,"reason":"未知认证客户端"}` |

因此本 Skill 只用安全网关会话：令牌通过 `sy_sso.auth.app_session("pm")`（`AUTH_REQUIRED` 时再试 `"sqlquery"`）的公开 `cookies()` 取得，只取名为 `sy_sso_token` 的那一条；不导入 sy-sso 私有模块，也不修改 sy-sso。测试网关的 `/api/g/sso/login/success` 返回 `result:false`，不能用来判断登录态，本 Skill 以 authorize 的重定向形状判断：`/api/g/sso/login/system` 表示网关已登录，`/sso/login` 表示需要扫码。

Lite 应用会话保存在 `~/.local/state/sy-lite/session.json`（目录 0700、文件 0600，先写临时文件再原子替换）。本 Skill 不读写 `~/.local/state/sy-sso/` 里任何文件的内容；调用 `app_session("pm"|"sqlquery")` 时 sy-sso 可能按自身逻辑续期对应的应用会话，这是 sy-sso 的既有行为。

## 参数

### status

只读校验，不发起授权、不扫码。没有本地会话文件即 `AUTH_REQUIRED`；有则用 `/` 探测一次——Lite 把未登录的请求重定向到网关授权，所以「不重定向」即视为会话有效（Lite 根路径自身返回 404 属正常）；探测得到 403 报 `PERMISSION_DENIED`，5xx 报 `REQUEST_ERROR`。成功时 stdout 为一行 `{"ok":true,"code":"AUTHENTICATED","system":"lite","user":…,"origin":…}`。`user` 是授权时 sy-sso 验证的账号；Lite 页面不提供身份接口。

### login

先按 `status` 的探测规则复用已有会话（`refreshed:false`，403/5xx 同样报错而不是当作有效）；失效时用网关会话静默换取并保存（`refreshed:true`）。网关要求扫码或没有可用网关令牌时退出 2、`AUTH_REQUIRED`，`hint` 为 `sy-sso login --system pm`；本 Skill 不生成二维码，也不轮询扫码。

### get <target> [--base <页面>] [--output <文件>]

- `target`：Lite 路径（`/…`）、Lite 源上的完整 URL，或相对路径（`./app.js?v=…`、`styles.css`、`data.js`）。其他源的 URL、含片段、空格、反斜杠或非法百分号转义的地址一律 `INVALID_INPUT`。
- `--base`：相对路径所在的页面（路径或完整 URL）；相对路径必须带。
- `--output`：写文件并输出一行 JSON `{"ok":true,"code":"OK","status":200,"content_type":…,"bytes":…,"output":"<绝对路径>","path":"<Lite 路径>"}`；省略则把响应体原样写 stdout（文本按 UTF-8，不追加换行，也不脱敏——那是用户要的内容）。
- 会话缺失或失效时自动用网关会话静默换取一次再重试；仍失效则 `AUTH_REQUIRED`。
- 本源重定向最多跟随 3 跳；跨源重定向不跟随，报 `HTTP_ERROR` 并给出 `location_path`（不含查询串）。
- 非 200：`403` → `PERMISSION_DENIED`，其余 → `HTTP_ERROR`（带 `status`）；此时 stdout 为空，也不写文件。

## 错误输出

退出码见 [SKILL.md](SKILL.md#退出码)。失败时 stdout 为空，stderr 为一行 JSON `{"ok":false,"code":…,"message":…}`，附加字段只含状态码、路径等安全信息；写 stdout 前经 `sy_sso.bridge.output` 用本次见到的 Cookie 值、授权码、`once_token`、`state` 脱敏，错误消息不含 URL 与响应原文。

## 已知限制（补充）

SKILL.md 已列的限制不再重复，这里只补细节：

- 目录路径被 301 到的内部上游形如 `http://lite.sy.soyoung.com:18080/…`。
- `status` 以 `/` 探测；若 Lite 将来把根路径改成公开页面，探测会失去判别力（仍要求本地会话文件存在）。
- 响应超过 32 MiB 或超时按 `REQUEST_ERROR` 失败；`OUTPUT_LIMIT` 只针对超过 1 MiB 的 JSON 结果。
- 未在 sy-sso 中注册 `lite`：若需要 `sy-sso status --system lite` 或由 sy-sso 托管 Lite 会话，需要改 sy-sso（`sy_sso/auth.py` 的 `SYSTEMS` 与 `SYSTEMS_REGISTRY`、`sy_sso/store.py` 的 `APPLICATION`），本 Skill 不做此改动。
- 没有 `schema/` 目录：本 Skill 只有读操作，没有宿主 JSON Schema 契约。

## 测试

```sh
cd <仓库根> && python3 -B -S -m unittest discover -s skills/sy-lite/tests
```

回环假 Lite 与假安全网关覆盖：静默换取、扫码被拒（断言不调用 `fsqr`/`fsscan`）、网关令牌缺失、PM→SQLQuery 回退、坏回调、跨进程复用、过期会话重授权、输出脱敏与会话文件权限。测试不访问公司网络，输出里不出现凭据。

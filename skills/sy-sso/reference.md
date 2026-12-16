# 安装及排障

需要 macOS 或 Linux、Python 3.9+，以及能访问公司内网的 VPN。扫码、身份验证与会话保存由本包完成；二维码编码器随包分发。

## 安装

仓库的 `scripts/install.sh codex`、`claude` 或 `cursor` 安装流程会同时更新共享目录中的 Skill。业务 Skill 默认在同级目录找 `sy-sso`，其他布局用环境变量 `SY_SSO_HOME` 指向本目录。

如只安装此 Skill，在仓库根目录执行以下命令。已有同名目录或软链时先核对其来源。也可将完整的 `skills/sy-sso/` 目录复制到宿主的 Skill 目录，保留入口的执行权限。

```sh
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/sy-sso" "$HOME/.agents/skills/"
export PATH="$HOME/.agents/skills/sy-sso/bin:$PATH"
sy-sso status --system pm
```

## 命令

| 命令 | 作用 |
|---|---|
| `sy-sso login --system <pm\|sqlquery\|wharf>` | 建立并验证该系统的登录态；有效会话直接复用，需要授权时才扫码。 |
| `sy-sso status --system <pm\|sqlquery\|wharf>` | 只验证已保存的登录态，不发起授权，不扫码。 |
| `sy-sso --help` | 用法：`sy-sso login\|status --system pm\|sqlquery\|wharf`。 |

`--system` 必填；其他参数一律 `INVALID_INPUT`（退出 2）。输出约定：

- 成功：stdout 一行 JSON `{"ok": true, "code": "AUTHENTICATED", "system": "<系统>"}`，退出 0。
- 失败：stdout 为空，stderr 一行 JSON `{"ok": false, "code": "<CODE>", "message": "<中文说明>", "system": "<系统>"}`；参数错误时没有 `system`。消息不含凭据、URL、响应原文或参数值。
- 退出码：`AUTH_REQUIRED`、`INVALID_INPUT`、`CONFIG_ERROR`、`DEPENDENCY_MISSING` 为 2；`AUTH_TIMEOUT` 为 3；`UNSUPPORTED` 为 4；`CANCELED` 为 130；其余为 1。

## 登录接口

业务 Skill 只通过本接口使用登录态；业务包之间不互相 import。加载方式：`from sy_sso import auth`（用 `SY_SSO_HOME` 或同级目录定位本 Skill）。

```python
auth.SYSTEMS                       # ("pm", "sqlquery", "wharf")
auth.login(system, *, interactive=True) -> {"ok": True, "code": "AUTHENTICATED", "system": system}
                                    # 需要扫码时 stderr 输出 "二维码图片：<绝对路径>"，等待本人扫码；超时 AUTH_TIMEOUT
auth.status(system) -> {"ok": True, "code": "AUTHENTICATED", "system": system, "user": <已验证账号>}
                                    # 只检查，不扫码；每次都向应用验证，不信任进程内缓存；无会话或失效 -> Failure("AUTH_REQUIRED")
auth.app_session(system) -> AppSession
                                    # 每次业务命令调用；复用有效会话，必要时用协议会话静默续期；
                                    # 无有效会话且未登录 -> Failure("AUTH_REQUIRED")，不弹二维码

session = auth.app_session("pm")
session.origin                      # 应用 HTTPS 源
session.user                        # 经应用验证的当前业务账号
session.get(path, *, params=None, headers=None) -> bytes
session.post_json(path, body: dict, *, headers=None) -> bytes
session.post_multipart(path, fields: dict, files: list[tuple[str, str, bytes]]) -> bytes
session.websocket("/api/webshell/pod", *, params: dict, timeout: float) -> Socket   # 仅 wharf 终端
session.identity_guard(expected_user)   # 写前校验；不符 -> Failure("IDENTITY_MISMATCH")
session.cookie_values() -> list[str]    # 当前 Cookie 值，只用于脱敏，不得输出、记录或拼进异常
session.redact(value) -> 新对象          # 用自身 Cookie 值把 dict/list/str 中的出现替换为 "[redacted]"
```

- `status` 返回的 `user` 是经应用验证的账号（页面型系统 SQLQuery 取页面标题），业务包的 status 子命令直接使用，不再额外调用身份接口。

- `AppSession` 每次请求用独立连接，不跟随重定向：3xx、401 为 `AUTH_REQUIRED`，403 为 `PERMISSION_DENIED`（websocket 握手的 403 仍为 `AUTH_REQUIRED`）；超时 10 秒；响应上限 8 MiB；只接收注册表声明的应用 Cookie。
- `websocket()` 由标准库完成握手（同源、`Origin` 头、参数白名单 `cluster / namespace / pod / container / entrypoint`、不跟随重定向；响应头直接从原始 socket 读取，紧跟 101 的帧交给帧解析，不会丢失），帧收发依赖第三方库 `websocket-client`；未安装时 `Failure("DEPENDENCY_MISSING")`，退出 2。
- 错误类型是 `sy_sso.common.Failure(code)`；业务包把它映射为自身错误码，不透传消息。

### 系统注册表

| 系统 | 协议 | 应用源 | 入口 → 回调 | 应用 Cookie | 账号校验 |
|---|---|---|---|---|---|
| `pm` | 安全网关 | `https://pm.sy.soyoung.com` | `/pages/project/main/list/index` → `/_/auth/callback` | `sy_sso_token`、`secgate_token` | `POST /api/issue/const {"project":"PM"}` → `data.current_user.nick_name` |
| `sqlquery` | 安全网关 | `https://sqlquery.sy.soyoung.com` | `/sqlquery/` → `/_/auth/callback`，回调后经 `/login/` → 302 `/authenticate?token=` → 301 `/authenticate/`（token 不变，只跳一次）→ 302 落地页建立应用会话 | `sy_sso_token`、`secgate_token`、`sessionid`、`csrftoken`（后两枚须对 `/query/` 可用） | `GET /sqlquery/` 须为已登录 HTML；`user` 取页面标题 |
| `wharf` | 通用 SSO | `https://wharf.sy.soyoung.com` | `/dev/mp` → `/_/auth/callback` | `secgate_token`、`sy_infra_token` | `GET /api/user/profile` → `responseData.uid` |

协议依据固定为参考仓库提交 `c2b28b9`：安全网关 `internal/secgate/client.go`、`gateway.go`，编排 `internal/service/gateway.go`，PM `internal/pm/client.go`、`users.go`，SQLQuery `internal/sqlquery/client.go`，Wharf `internal/wharf/client.go`、`terminal.go`，通用 SSO `internal/sso/*.go` 与 `internal/service/legacy.go`，存储 `internal/store/store.go`。

`login` 优先验证本地保存的应用会话。`app_session` 在应用会话失效且协议会话仍有效时可以静默续期。PM 业务码 `302` 与登录中间件的 `-999` 仅在 `data` 为空时表示未登录，带 `data` 返回 `REQUEST_ERROR`。

### 模块结构

```text
sy_sso/
├── auth.py        # 对外接口：SYSTEMS、SYSTEMS_REGISTRY、login / status / app_session
├── session.py     # 加载、校验与保存应用会话，编排扫码与静默续期
├── gateway.py     # 安全网关传输与编排 _Http、_Gateway（begin / logged_in / generate_qr / poll / exchange / bootstrap）
├── legacy.py      # 通用 SSO 链 _Legacy、scan、identity（Wharf）
├── protocol.py    # 固定源的 SSO JSON 协议与 Cookie jar
├── appauth.py     # AppSession：应用 HTTP 会话、websocket 握手、identity_guard、redact
├── bridge.py      # 业务包共用：EXIT_CODES、load_sso、state_dir、encode、redact、FailureMapper、output
├── store.py       # 私有会话目录与 CAS 写入
├── qr.py          # 扫码期间的临时 PNG 与轮询等待
└── cli.py         # 命令分发与输出
```

业务包只依赖 `sy_sso.auth` 与 `sy_sso.bridge`，其余模块是私有实现。以下接口冻结，改名或改语义须同步所有业务 Skill。

## 业务 Skill 契约

适用于 sy-pm、sy-sqlquery、sy-wharf、sy-lite 等依赖本 Skill 的业务包。

### bridge

业务包之间需要共享的能力只经由 `sy_sso.bridge`，不各自复制。

```python
bridge.EXIT_CODES                    # INVALID_INPUT/AUTH_REQUIRED/CONFIG_ERROR/DEPENDENCY_MISSING 2，AUTH_TIMEOUT 3，
                                     # UNSUPPORTED/UNSUPPORTED_EVENT 4，CANCELED 130，PERMISSION_DENIED 及未列出的 1
bridge.load_sso() -> module          # 按同级目录或 SY_SSO_HOME 导入 sy_sso；找不到或缺 auth -> Failure("DEPENDENCY_MISSING")
bridge.state_dir(name) -> Path       # ~/.local/state/<name>，0700，拒绝符号链接、非本人和 group/other 可访问；失败 -> LOCAL_ERROR
bridge.encode(value) -> bytes        # 紧凑 JSON，ensure_ascii=False，allow_nan=False
bridge.redact(value, secrets)        # 递归把 secrets 中每个非空值替换为 "[redacted]"，返回新对象
bridge.FailureMapper(error_cls, messages)(fn, *args, **kwargs)
                                     # 把 Failure 转为 error_cls(code, messages.get(code, 默认中文))，不透传原消息
bridge.output(result, *, secrets=()) -> bytes   # redact 后 encode；cli 写 stdout 前统一调用
```

业务包的测试会把 `bridge.py` 复制到假目录，并配一个只定义 `Failure` 的 `common.py`，因此 `bridge.py` 只能从 `.common` 导入 `Failure`。

### 目录与输出

- 目录：`SKILL.md`、`reference.md`、`bin/<skill>`（只设 `sys.path` 并调用 `main()`）、`<包>/`（`cli.py` 分发与输出，`common.py` 错误与编码）、`tests/`，有机器可读输出契约时加 `schema/`。
- Python 3.9+，标准库优先；第三方依赖在该 Skill 的 `reference.md` 写明用途、固定版本和安装方式。
- 成功：stdout 一个 JSON 对象加换行，≤1 MiB，退出 0。失败：stdout 为空，stderr 一个 JSON `{"ok": false, "code", "message", ...}`，消息为中文，不含凭据、URL、响应原文和参数值；退出码按 `bridge.EXIT_CODES`。
- 写操作默认预览；`--execute --idempotency-key <K>` 才提交，返回 `outcome`（preview / succeeded / partial / rejected / unknown / unverified / not_attempted）、`verified` 和 `steps`。
- 测试：`python3 -m unittest discover -s skills/<skill>/tests`，只用回环假服务，覆盖首次扫码、跨进程复用、过期、权限不足、坏响应，写操作覆盖预览零副作用与读回；不访问真实内网域名，不出现凭据。

## 环境变量

以下变量只用于回环测试；既非 HTTPS 源也非 `http://127.0.0.1:<port>` 的值报 `LOCAL_ERROR`。

| 变量 | 作用 |
|---|---|
| `SY_SSO_HOME` | 业务 Skill 定位本 Skill 的目录。 |
| `SY_SSO_GATEWAY_ORIGIN` | 安全网关源（默认 `https://security.soyoung.com`）。 |
| `SY_SSO_ORIGIN` | 通用 SSO 源（默认 `https://sso.sy.soyoung.com`）。 |
| `SY_PM_ORIGIN`、`SY_SQLQUERY_ORIGIN`、`SY_WHARF_ORIGIN` | 覆盖对应系统的应用源。生产必须是无路径的 HTTPS 源；`http://127.0.0.1:<port>` 仅当该系统的协议源也是回环时允许。 |

## 二维码展示

`login` 需要扫码时把 PNG 写进临时目录、往 stderr 打 `二维码图片：<绝对路径>`，随后用系统默认看图程序在本机打开（macOS `open`、Linux `xdg-open`）；打开失败静默，不影响登录结果，`SY_SSO_QR_OPEN=0` 关闭自动打开。图片只在等待扫码期间存在，进程退出即清理。

## 第三方依赖

| 依赖 | 用途 | 版本 | 安装 |
|---|---|---|---|
| `websocket-client` | Wharf Pod 终端的 WebSocket 帧收发（握手由标准库完成） | `1.9.0` | `python3 -m pip install websocket-client==1.9.0`；不安装时其余功能不受影响 |

## 会话与失败处理

- 会话仅存于当前用户的 `~/.local/state/sy-sso/`（目录 0700、文件 0600）：`gateway.json` 是安全网关会话（PM 与 SQLQuery 共享），`sso.json` 是通用 SSO 会话（Wharf 使用），`app-<系统>.json` 是各系统的应用会话。旧版的 `session.json` 在首次读取后迁移到 `sso.json`，不再写回旧名；需要撤销时删除对应文件。
- `status` 和业务入口每次加载磁盘中的会话并向应用验证。验证返回的新账号或 Cookie 会用原子替换与 CAS 写入，有并发更新时返回 `SESSION_CONFLICT`。网关授权一经确认即写入 `gateway.json`，供后续应用复用。业务输出先用 `bridge` 脱敏，覆盖本次命令看到的轮换前后 Cookie。
- `AUTH_REQUIRED`（退出 2）：没有有效登录态。`status` 不发码；`login` 只启动一次扫码。`AUTH_TIMEOUT`（退出 3）或 `CANCELED`（退出 130）：本次未完成，不重播旧码。
- `REQUEST_ERROR`：网络、服务端拒绝或协议响应异常。核对 VPN 或服务状态，不把错误当成需要重新授权。`IDENTITY_MISMATCH`：服务端返回的身份与保存的不一致，停止并保留原会话。`PERMISSION_DENIED`（退出 1）：应用拒绝当前账号（HTTP 403 或 Wharf 业务码 403），不是登录失效，不重新扫码，也不换身份重试。
- `SESSION_CONFLICT`：同一目录已有命令在验证或登录，待其结束后再试。`LOCAL_ERROR`：检查本机目录所有者、权限、存储或临时图片能否创建，或环境变量取值；不要将会话文件发给他人排查。

## 离线回归

```sh
python3 -B -S -m unittest discover -s skills/sy-sso/tests
```

测试使用临时目录和 `127.0.0.1` 回环假服务（网关、通用 SSO、三个应用），只含合成数据，不需要公司网络或真实账号，也不需要安装 `websocket-client`。

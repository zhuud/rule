# SSO 检查与排障

## 找到 CLI

此 Skill 独立安装，不需要仓库的通用规则、Hook 或安装器。从仓库根目录运行以下命令（如果已有同名目录或软链，请先核对，不覆盖）：

```sh
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/sy-sso" "$HOME/.agents/skills/"
export PATH="$HOME/.agents/skills/sy-sso/bin:$PATH"
sy-sso --help
```

`sy-sso` 是随 Skill 分发的 Python 3 命令，依次从 PATH 和 `~/.local/bin/sso-cli` 查找公司 CLI。退出 127 表示缺少后者；按[上游安装说明](https://gitlab.sy.soyoung.com/wangshuai1/sso-cli)安装，不需要修改登录配置。上游预编译包适用于 Apple Silicon Mac。

## 错误怎么处理

| CLI 错误码 | 下一步 |
|---|---|
| `AUTH_REQUIRED`（退出 2） | 身份缺失、失效或不一致；只有用户要求登录时才发起扫码。 |
| `AUTH_TIMEOUT`（退出 3） / `CANCELED`（退出 130） | 本次登录未完成。用户再次请求时先查状态，再决定是否发新码。 |
| `REQUEST_ERROR` | 请求失败不等于未登录。检查内网或 VPN 与 SSO 服务可达性。 |
| `SESSION_CONFLICT` | 可能有其他登录在更新同一会话。待其结束后查状态，不覆盖或删除凭据。 |
| `LOCAL_ERROR` / `USAGE_ERROR` | 前者检查当前用户的本地权限；后者核对命令帮助。两者都不应触发扫码。 |

向用户报告登录状态或失败步骤和错误码即可，不附授权 URL、二维码日志或私有配置路径。

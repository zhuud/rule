# 安装与调用

## instance-create

按同应用同环境的在用实例自动选模板。Consumer、RPC、Web 是 Deployment 的启动方式，Cron 使用 CronJob；其他部署型服务可用 `deployment` 原样复制业务命令。只支持普通实例，不开多分区。

```sh
S="$HOME/.agents/skills/sy-wharf"
"$S/bin/sy-wharf" instance-create --business qzy --app prime-saas --env test --instance test-consumer-example --kind consumer --task exampleGroup --remark 示例消费者
"$S/bin/sy-wharf" instance-create --business qzy --app prime-saas --env test --instance test-rpc-example --kind rpc --remark 示例RPC
"$S/bin/sy-wharf" instance-create --business qzy --app prime-saas --env test --instance test-cron-example --kind cron --task exampleTask --schedule "*/5 * * * *" --remark 示例定时任务
```

默认只预览。Cron 必须弹窗询问超时，默认 3600 秒，未答不提交。首次省略 `--timeout-seconds` 时 `timeout_confirmation_required=true`、`eligible=false`。确认后显式加 `--timeout-seconds 3600` 或用户指定秒数，重新获取 plan_id。执行超时对应 `spec.jobTemplate.spec.activeDeadlineSeconds`；默认 `backoffLimit=0` 和 `restartPolicy=Never`，不改 `startingDeadlineSeconds`。

来源按同应用、同环境、实际负载和命令校验，优先标准实例名、目标名匹配程度和更新时间，最多核验 8 个候选；可用 `--cluster`、`--namespace` 或 `--source` 精确限定。仅标准单主容器。Cron 使用五段调度与 Forbid，Consumer 使用单个消费组名。保留 env、volumes、volumeMounts、镜像、资源和 initContainers 原文。模板不兼容则停止，不复制其他环境配置。

只在获明确授权且预览匹配后追加 `--execute --plan <plan_id> --idempotency-key <唯一操作键>`。实际提交前重新选模并比较配置摘要。执行命令只调用一次实例创建接口，读回核对环境、集群、命名空间、模板、备注及完整 YAML。`verified=true` 不代表已经部署；以实例审核、部署状态为准。结果不明时只读核查，禁止换键重提。

## 安装与登录

macOS/Linux，Python 3.9+，公司内网/VPN。**登录态由 `sy-sso` 提供**：把 `skills/sy-sso/` 与 `skills/sy-wharf/` 一起装进 `~/.agents/skills/`（仓库安装器会同时处理），`sy-wharf` 默认找同级目录的 `sy-sso`，其他布局用 `SY_SSO_HOME` 指向 `sy-sso` 目录。`sy-sso` 需同时带 `sy_sso/bridge.py`（退出码、状态目录、输出编码与脱敏、`FailureMapper` 的唯一来源）。

```sh
S="$HOME/.agents/skills/sy-wharf"
"$S/bin/sy-wharf" status          # 只验证，不扫码；AUTH_REQUIRED 时运行 sy-sso login --system wharf
"$S/bin/sy-wharf" login           # 复用 sy-sso 的通用 SSO 会话；没有时输出二维码，由本人飞书扫码
```

除 Pod 终端外只用标准库，查询、预览与执行均可用 `python3 -S` 运行。会话文件由 `sy-sso` 保存（`~/.local/state/sy-sso/`，0600）；本包只在 `~/.local/state/sy-wharf/` 保存写操作账本（0700）。脚本不读取、打印或搬运浏览器或其他 CLI 的 Cookie；输出写入 stdout 前把当前所有 Cookie 值替换为 `[redacted]`。只运行 `--help` 无需登录，但仍需要能找到 `sy-sso`。

## 认证与请求头

Wharf 走通用 SSO `/authorize`（`response_type=code`、`client_id=wharf_sy_soyoung_com`、`score=read`、`redirect_uri` 为 Wharf 回调、`state` 为入口页 `/dev/mp`）→ Wharf `/_/auth/callback` 下发 `secgate_token` → `/api/user/profile` 建立/保有 `sy_infra_token`。这一段全部由 `sy-sso` 完成。

- `sy_infra_token` 来自 Cookie。除 `/api/user/profile` 外的每个业务请求都以 `Authorization: <sy_infra_token 原值>` 发送，**无 `Bearer` 前缀**；profile 只带 Cookie。
- 新进程复用会话时 `sy-sso` 先用 profile 验证一次身份；`sy_infra_token` 过期而 `secgate_token` 有效时，服务器在这次 profile 中重签，不需要重新扫码。
- 只读路径（`locate`、`instance-pods`、预览的 `plan.user`）使用 `sy-sso` 已验证的账号；写路径在每次 POST 前重新请求 profile 复核身份。

## 第三方依赖

| 依赖 | 用途 | 版本与安装 |
|---|---|---|
| `websocket-client` | 仅 `pod-terminal`：经 `sy-sso` 的 `AppSession.websocket` 连接同源 `/api/webshell/pod` | 固定 `1.8.0`：`python3 -m pip install -r skills/sy-wharf/requirements.txt`；其余命令不依赖它 |

## 命令

每个子命令的完整参数见 `sy-wharf <子命令> --help`。

```sh
sy-wharf locate --repo /path/to/repo [--env prod]
sy-wharf locate --git-url 'git@gitlab.sy.soyoung.com:grp/repo.git'
sy-wharf locate --keyword go_product_detail
sy-wharf instance-pods --business qzy --app chain-clinic-cashback --instance rpc-prod [--full]
sy-wharf build-options --repo . --branch master
sy-wharf build-list --repo . [--page 1 --pagesize 20] [--status 3]                             # 0 待执行 2 运行 3 成功 4 失败 5 终止 6 跳过
sy-wharf build-create --repo . --branch master --pipeline 457 --remark '构建 master'            # 预览
sy-wharf build-status --repo . --build-id 180287 --wait --timeout 10m
sy-wharf build-log --repo . --build-id 180287 [--step build] [--tail-lines 200]
sy-wharf instance-targets --repo . --env test
sy-wharf deploy-issues --keyword SY-P-2026
sy-wharf image-deploy --repo . --env test --instance test-rpc --build-id 180287 --remark '部署构建版本'   # 预览
sy-wharf workorder-todo [--page 1 --pagesize 20] [--app <应用>] [--kind <类型>] [--keyword <ID或标题>]
sy-wharf workorder-detail --workorder 19792
sy-wharf workorder-approve --workorder 19792 --node 1 --decision approve --comment '同意'        # 预览
sy-wharf workorder-deploy --workorder 19792                                                     # 预览
sy-wharf pod-terminal --business qzy --app chain-clinic-cashback --instance rpc-prod --pod <pod> --container go-rpc
```

实际提交需同一组已核实的输入，另加 `--execute --plan <plan_id> --idempotency-key <键>`。键为 1..128 个 `[A-Za-z0-9_.:-]`，一键对应一个身份、命令与参数；账本中未完成的键会阻止同键重试（`RECONCILE_REQUIRED`），先用只读命令读回。

`--repo`、`--git-url`、`--business`+`--app` 三种来源：`--repo` 默认当前目录，只运行本地 `git remote get-url`；仓库匹配多个应用时用 `--business`/`--app` 消除歧义，服务端配置仍须与仓库一致。仓库地址比较完整主机与仓库路径，`user:pass@` 与默认端口不参与身份。

### 脚本化：一条命令完成构建或发布

```sh
# 读 build-options → 唯一可用流水线直接用 → 创建 → 可选等待到终态；不加 --execute 只输出预览。
sy-wharf build --repo . --branch master [--pipeline 457] [--remark 文本] [--wait --timeout 10m] --execute --idempotency-key <键>
# 流水线候选不唯一时退出 3（AMBIGUOUS），stderr 的 candidates 列出候选；用 --pipeline 显式指定。

# 封装 image-deploy 的预览与执行；执行后自动读 instance-targets，核对每个实例的当前版本。
sy-wharf ship --build-id 180287 --env test --instance test-rpc [--instance …] [--remark 文本] --execute --idempotency-key <键>
```

| 命令 | 输出 |
|---|---|
| `build` | `plan`（build-create 预览）、`pipeline`、`submission`（创建结果，含 `build_id`）、`final`（`--wait` 的终态：`build`、`steps`、`finished`、`succeeded`）。创建成功但等待以失败/超时结束时，`outcome=succeeded`、`final` 保留最后观测，退出码非零。 |
| `ship` | `plan`、`submission`、`instances[]`：每个实例的 `submitted`（部署记录读回结果）、`deployment_submitted`（记录状态 20）、`effective`（实例当前配置中目标容器的镜像已是部署镜像；读不到为 null）与 `current`。部分成功时仍输出已完成实例的核对结果。 |

`build` 的 `--remark` 省略时为「构建 <分支>」，`ship` 省略时为「部署构建 <构建 ID>」。两条命令都走同一账本：同键同参数返回回执，不重放。

### 构建日志与待审批工单

- `build-log` 读 `/api/dev/build/log/follow`。该接口对未结束构建持续推流，因此构建为 pending/running 时直接返回 `WHARF_BUILD_LOG_UNAVAILABLE`，不发起日志请求；已结束构建经 sy-sso 单次请求读取（约 10 秒、8 MiB 上限，超出报 `REQUEST_ERROR`，不重试）。
- 输出 `build`、`step`（`--step` 按 build-status 时间线的步骤名映射到 Pod 并截取该段）、`pods`、`log`（去 ANSI/控制字符与 NUL，单行最多 8192 字符）、`line_count`、`total_lines`、`truncated`、`received_bytes`、`redacted_lines`、`stream_error`（推流中途服务端追加的错误码）。`log` 最多 256 KiB，超出从前面按整行丢弃并置 `truncated=true`。
- 掩码：Cookie 值、URL 内账号密码、Bearer/Basic 凭据、`password/secret/token/api_key/cookie…=值`、`docker login -p`、私钥块、JWT 与常见云/Git 令牌。掩码基于模式，不保证覆盖全部敏感内容。
- `workorder-todo` 读 `/api/workorder/approval/listTodo`（不传 status，服务端只返回本人待审批记录）。每条含 `id`、`url`、`title`、`kind`、`business`、`app`、`creator`、`summary`、`process_status`（本人审批记录状态）、`read`、`current_node`（`node`、`node_name`、`targets`）、`created_at`。

### image-deploy 规则

- `--build-id` 与 `--image-id` 至少一个，可同时给出：同时给出时校验镜像属于该成功构建（多产物构建用它消歧）。
- 协议层不做环境白名单。预发（pre）与生产（prod）必须带至少一个仍过审的 `--pm-issue` 内部 ID，否则预览 `eligible=false`、原因 `pre_and_prod_require_an_approved_pm_issue`。**本 Skill 只授权部署到测试环境**，见 SKILL.md 的使用边界。
- 每个目标只替换一个托管且标签相符的业务容器；未变更的容器以原镜像字符串和 `image_id: null` 回传。

| 退出码 | 处理 |
|---|---|
| 0 | stdout 一个 JSON（含换行最多 1 MiB）；写命令仍要看 `outcome`/`verified`/`steps`。 |
| 2 | 参数、依赖、配置或认证问题；`AUTH_REQUIRED` 时运行 `sy-sso login --system wharf`。普通命令不自动登录。 |
| 3 | `build` 的流水线候选不唯一（`AMBIGUOUS`，带 `candidates`）；或扫码授权超时（`AUTH_TIMEOUT`）。 |
| 4 | 能力未支持（如无 TTY 的终端）。 |
| 1 | 其余失败，包括所有 `*_UNAVAILABLE`（计划不可用，`outcome=not_submitted`）、`*_REJECTED`、`*_UNCERTAIN`、`*_UNVERIFIED`、`WHARF_BUILD_FAILED`；读 stderr 的脱敏错误 JSON，权限不足不重登，未知写结果先读回。 |

## 宿主调用（task-flow）

由宿主以固定绝对路径、参数数组、`shell:false`、环境白名单和超时调用。不要用来源内容拼命令。写命令的输出契约见 `schema/*.schema.json`；`outcome=succeeded` 只表示创建或提交成功，构建完成以 `final.succeeded=true`（`build-status` 为 `succeeded=true`）为准，部署生效以 `instance-pods` 的实际快照为准。`--idempotency-key` 的回执不等于远端去重，宿主执行前仍需核对远端状态。

## 测试与排障

测试：`python3 -B -m unittest discover -s skills/sy-wharf/tests`。用例用回环假 Wharf（127.0.0.1）与伪造的 `sy_sso` 走完整链路，不访问真实 Wharf；端到端用例（`test_sso_login.py`）需要同级目录有真实的 `sy-sso`（缺 `sy_sso.auth` 时 skip），用回环假 SSO 完成一次扫码登录后复用会话，并断言业务请求携带 `Authorization: <sy_infra_token 原值>`。回环测试用 `SY_WHARF_ORIGIN` 把 Wharf 指向 `http://127.0.0.1:<port>`（仅回环地址允许非 HTTPS），`sy-sso` 用 `SY_SSO_ORIGIN` 指向假 SSO。缺少 `websocket-client` 时终端握手用例 skip。

| 现象 | 处理 |
|---|---|
| `DEPENDENCY_MISSING` | 找不到带 `bridge.py` 与 `auth.py` 的 `sy-sso`；检查同级目录或 `SY_SSO_HOME`。 |
| `CONFIG_ERROR` | `SY_WHARF_ORIGIN` 须为 HTTPS 源且与 sy-sso 提供的应用源一致。 |
| `INVALID_RESPONSE` | 页面或接口变更导致协议失效；停止，不以部分结果继续。 |
| `AMBIGUOUS` / `LIMIT_EXCEEDED` | 仓库或流水线匹配多个候选，或结果超限；先 `locate` 再用 `--business`/`--app`、`--pipeline` 或缩小关键词。 |
| `KEY_CONFLICT` / `RECONCILE_REQUIRED` | 同键不同意图被拒绝；或前次结果未知。先读回，不换键重做。 |

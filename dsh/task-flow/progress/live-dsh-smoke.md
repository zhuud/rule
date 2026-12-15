# Task Flow · 本机 DSH 冒烟

2026-12-05，DSH `0.2.2-rc.5`，Node `v24.21.0`，PostgreSQL `18.7`。独立 profile/Compose 项目 `tf-live-78862`。证据目录为 [evidence](/private/tmp/tf-live.gJUxY52I/evidence)。

## 验收结果

| 检查 | 实测 |
|---|---|
| 插件挂载 | Web 模板启动后，健康接口报 `@local/dsh-task-flow@0.0.1`、`db.ok:true`、`dispatcher.active:true`。另一个 PG 连接执行 `pg_try_advisory_lock(hashtextextended('task-flow:active-host',0))` 返回 `false`。缺 Origin 的健康请求返回 403。`host.profile:null` 是当前环境变量读取结果。有效配置使用独立 Web profile。见 [health.json](/private/tmp/tf-live.gJUxY52I/evidence/health.json) 和 [fixture.json](/private/tmp/tf-live.gJUxY52I/evidence/fixture.json)。 |
| Web 面板 | 本地启动链接换取 cookie 后，Web 首页返回 200。`/plugins/??@local/dsh-task-flow/client.js&rev=…` 返回 200（40,408 B）。从侧栏打开 **Task Flow**，五列看板在「待办」展示匿名验收卡，「待我处理（1）」可点。见 [board.png](/private/tmp/tf-live.gJUxY52I/evidence/board.png)。 |
| Inbox | 点「待我处理（1）」打开 Inbox。`GET /api/task-flow/v1/inbox` 返回 200，`kind:question`，`stage:discover`。界面显示「匿名夹具：需要补充哪个字段？」和答复表单，从条目链接可以进入详情。见 [inbox.png](/private/tmp/tf-live.gJUxY52I/evidence/inbox.png)。 |
| 流程与交付详情 | `GET /api/task-flow/v1/items/2ac12b3f-7e2f-463a-ae54-aff430fc2af3` 返回 200，`task-flow/work-item@1`、v4、`needs_input`、`discover`。详情显示「任务流 · 需求」「规格 v1 · proposed」「验证第 1 轮 · passed」，以及 `localCommit → fixture-repo · unknown · fixture-receipt-unknown` 和「核对结果／人工接管／推送」入口。见 [flow-delivery.png](/private/tmp/tf-live.gJUxY52I/evidence/flow-delivery.png)。 |
| 会话工具清单 | 第二个隔离 Web 宿主挂载同一个 task-flow 和临时观测插件，连接同一个 PG18，调度器设为关闭。`sessionController.create({cwd})` 创建真实 `standard` 会话，从 `agents.get(sessionId)` 取得 Agent，读取全局 schema（5 项）、该 Agent 的 schema（40 项）及用该 Agent 的默认模型选择执行 `tools.resolve` 后的 schema（31 项）。三份清单里均无 `task_flow_report`、`task_flow_ask`、`task_flow_request_delivery`。见 [session-tools.json](/private/tmp/tf-live.gJUxY52I/evidence/session-tools.json) 和 [session-tools-health.json](/private/tmp/tf-live.gJUxY52I/evidence/session-tools-health.json)。 |

匿名夹具直接写入独立数据库，交付回执和验证结果均为合成数据。浏览器只查看入口，报告中的模型可见性结论来自 schema 解析，模型调用、答复提交和真实交付未执行。本次详情显示 0 条执行记录。T03 的 PONG/PONG2 仍采用既有验收记录。[T03-RECORD.md](../T03-RECORD.md)

只执行 `dsh plugin --profile … add --offline link:…` 时，新 profile 以 base 模板初始化，日志记录 `pending (waiting for services: webServer, workspaceRegistry)`。先复制 Web 模板再加插件即可挂载。初次直连临时 Chrome 的 CDP 可以读取空白页，`Page.navigate` 返回 `WebSocketTimeoutException: timed out`。改用 DSH 浏览器工具访问同一隔离地址后取得以上三张截图。[base-only-host.log](/private/tmp/tf-live.gJUxY52I/evidence/base-only-host.log)

## 缺失接线

- `createModelTools` 生成三个描述符，当前仓内无调用点。挂载入口未注入 `tools`，而流程指引已要求模型调用这些名字。安装版 DSH 已提供 `tools.register(definition, options)`，支持 Agent 作用域和 `when`。模型准备阶段调用 `tools.resolve`，PTC 消费 `tools.schemas(exec.agent, exec.toolSet)`。因此接线位置是 task-flow 宿主侧的工具注册与会话执行上下文。[plugin.js:15](../src/api/plugin.js#L15) · [tools.js:118](../src/core/tools.js#L118) · [flow.js:21](../src/core/flow.js#L21)
- 最小改动是把三个描述符接入 task-flow Agent 的工具作用域，并在提交 prompt 前建立可信的请求与尝试关联。现有 `DshSessionExecutor.prompt` 只传 `sessionId/requestId/mode/content`，调用者在发送成功后记录 `requestId`。工具处理器需要从宿主对应的当前请求拿到 `{ itemId, executionId, stage, turn }`，保留账本对运行状态、阶段和回合的校验。复用会话时要按请求或回合约束关联。缺绑定保持拒绝，`403 attempt-binding-unavailable`，并将三个工具排除于普通会话及无有效绑定的步骤。[dsh-session.js:88](../src/executor/dsh-session.js#L88) · [runner.js:152](../src/executor/runner.js#L152) · [tools.js:10](../src/core/tools.js#L10)

安装版源码位于 `DeepSeek Harness.app/Contents/Resources/app.asar/dsh/node_modules/@deepseek-ai/`。对应入口为 `dsh-api-session-controller/lib/index.js:741,4017`（创建会话）、`dsh-tools/lib/index.js:427,433,542,579,589`（注册、解析、投影）、`dsh-agent-loop/lib/index.js:684`（准备当步工具集）、`dsh-tool-executor-ptc/lib/index.js:578`（向 PTC 暴露 schema）。

## 复现

在本仓库根目录使用 Bash，Docker Desktop 和上述 DSH 发行版。原运行的 Web、PG 端口是 60281、55442。复跑使用空闲端口，避开实际 GUI 的 56179 和实际 PG 的 55440。[P0-RECORD.md](../P0-RECORD.md#L16) · [PLAN.md](../PLAN.md#L218)

```bash
set -euo pipefail
plugin=$(cd dsh/task-flow && pwd -P)
evidence=/private/tmp/tf-live.gJUxY52I/evidence
smoke_root=$(mktemp -d /private/tmp/tf-live-replay.XXXXXXXX)
project="tf-live-replay-$$"
pgport=55442
webport=60281
for port in "$pgport" "$webport"; do
  [[ -z $(lsof -nP -sTCP:LISTEN -tiTCP:"$port" || true) ]]
done
smoke_password=$(openssl rand -hex 16)
mkdir -p "$smoke_root"/{ws,home,tmp,docker-config,probe-ws,probe-home}
smoke_path='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
dsh='/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'
compose='/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose'
compose_test() {
  env -i PATH="$smoke_path" DOCKER_HOST='unix:///Users/zhuud/.docker/run/docker.sock' \
    DOCKER_CONFIG="$smoke_root/docker-config" TASK_FLOW_PG_PORT="$pgport" \
    TASK_FLOW_PG_PASSWORD="$smoke_password" "$compose" -p "$project" \
    -f "$plugin/docker/compose.yml" "$@"
}
dsh_test() {
  local smoke_home="$1" workspace="$2" dispatcher="$3"
  shift 3
  cd "$workspace"
  exec env -i PATH="$smoke_path" HOME="$smoke_home" \
    USER="$(id -un)" LOGNAME="$(id -un)" TMPDIR="$smoke_root/tmp" \
    DSH_HOME="$smoke_home/dsh" TASK_FLOW_PG_HOST=127.0.0.1 \
    TASK_FLOW_PG_PORT="$pgport" TASK_FLOW_PG_PASSWORD="$smoke_password" \
    TASK_FLOW_DISPATCHER="$dispatcher" TASK_FLOW_WORKSPACE_ROOT="$workspace" \
    TASK_FLOW_LOG_DIR="$workspace/logs" "$dsh" "$@"
}
compose_test up -d --wait
launch=(dsh_test "$smoke_root/home" "$smoke_root/ws" 1)
"$dsh" --version
( "${launch[@]}" "$project" --from-default-profile web --dump-config ) > "$smoke_root/template.yml"
( "${launch[@]}" plugin --profile "$project" add --offline "link:$plugin" )
( "${launch[@]}" "$project" --dump-config ) > "$smoke_root/effective.yml"
( "${launch[@]}" "$project" --no-open --host 127.0.0.1 --port "$webport" ) > "$smoke_root/web.log" 2>&1 &
webpid=$!
origin="http://127.0.0.1:$webport"
health="$origin/api/task-flow/v1/health"
for attempt in {1..24}; do
  if curl -fs --max-time 2 -H "Origin: $origin" "$health" > "$smoke_root/health.json" &&
    python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(not (d["db"]["ok"] and d["dispatcher"]["active"]))' < "$smoke_root/health.json"
  then
    break
  fi
  sleep .5
done
python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["db"]["ok"] and d["dispatcher"]["active"]; print(json.dumps(d))' < "$smoke_root/health.json"
sed "s@__TF_WORKSPACE__@$smoke_root/ws@g" "$evidence/fixture-replay.sql" |
  compose_test exec -T postgres psql -Xq -v ON_ERROR_STOP=1 -U taskflow -d taskflow
for route in items inbox items/2ac12b3f-7e2f-463a-ae54-aff430fc2af3; do
  curl -fsS -H "Origin: $origin" "$origin/api/task-flow/v1/$route"
done
```

在隔离浏览器用 `web.log` 内的本地启动链接登录该宿主。关闭引导弹窗后依次点 **Task Flow → 待我处理（1）→ TF Live · 匿名验收卡**。截图选用同一 1280×800 视口。夹具 SQL 已在隔离 PG 内的空库复载，查询返回 `needs_input/discover`。[replay-check.txt](/private/tmp/tf-live.gJUxY52I/evidence/replay-check.txt)

同一 Bash 中启动只读观测宿主。它使用同一数据库和独立的 DSH home，`TASK_FLOW_DISPATCHER=0`，Web 端口由系统分配。[session-tools-probe.mjs](/private/tmp/tf-live.gJUxY52I/evidence/session-tools-probe.mjs)

```bash
mkdir "$smoke_root/probe"
cp "$evidence/session-tools-probe.mjs" "$smoke_root/probe/index.js"
cat > "$smoke_root/probe/package.json" <<'JSON'
{"name":"@local/tf-smoke-inspect","version":"0.0.1","private":true,"type":"module","exports":{".":"./index.js","./package.json":"./package.json"},"dsh":{"bundle":{"patch":"./cordis.patch.yml"}}}
JSON
cat > "$smoke_root/probe/cordis.patch.yml" <<'YAML'
- insert:
    - id: tf-smoke-inspect
      name: '@local/tf-smoke-inspect'
YAML
probe_launch=(dsh_test "$smoke_root/probe-home" "$smoke_root/probe-ws" 0)
probe_profile="$project-tools"
( "${probe_launch[@]}" "$probe_profile" --from-default-profile web --dump-config ) > "$smoke_root/probe-template.yml"
( "${probe_launch[@]}" plugin --profile "$probe_profile" add --offline "link:$plugin" "link:$smoke_root/probe" )
( "${probe_launch[@]}" "$probe_profile" --no-open --host 127.0.0.1 --port 0 ) > "$smoke_root/tools.log" 2>&1 &
probepid=$!
for attempt in {1..24}; do
  if grep -qE '^TF_SMOKE_(TOOLS|ERROR) ' "$smoke_root/tools.log"; then break; fi
  sleep .5
done
grep '^TF_SMOKE_TOOLS ' "$smoke_root/tools.log"
```

复跑结束后关闭测试标签页，确认 `webpid` 和 `probepid` 的命令行包含对应 profile 再终止进程。运行 `compose_test down -v --remove-orphans`，用 `com.docker.compose.project=$project` 标签确认容器、网络和卷均为零。确认临时目录解析到本次 `mktemp` 创建的目录后删除。

本次运行已验证浏览器工具标签页关闭、独立 Chrome 及两个 DSH PID 退出、相关监听端口归零、后台浏览器探针状态为 `killed`、Compose 项目容器／网络／卷均为零。临时 work 树已删除，运行证据中的启动 token 已脱敏。[process-cleanup.txt](/private/tmp/tf-live.gJUxY52I/evidence/process-cleanup.txt) · [docker-cleanup.txt](/private/tmp/tf-live.gJUxY52I/evidence/docker-cleanup.txt) · [state-cleanup.txt](/private/tmp/tf-live.gJUxY52I/evidence/state-cleanup.txt)


## 第二轮 · 真实 dispatcher 回合

使用 DSH `0.2.2-rc.5`、Node `v24.21.0` 和 PostgreSQL `18.7`。隔离 Web profile 挂载当前工作树及本地原生 `LlmAdapter` 夹具。夹具通过 DSH 模型流返回普通工具调用，实际调用路径为原生工具直连。用 `POST /api/task-flow/v1/action` 创建 requirement 卡片并触发 `run`，由 dispatcher 创建并提交会话。卡片从 `discover/draft` 进入 `analyze` 后执行，本轮的 attempt 与 turn 都是 `1`。

| 校验 | 结果 |
|---|---|
| 模型步骤 | 受管会话的三个步骤都收到三个 `task_flow_*` 描述符。发出 2 次工具调用，成功 2 次，模型调用拒绝 0 次。 |
| `task_flow_report` | 模型工具结果返回 `97c32b59-a090-40ac-8649-1ff93a3718f3`。PG 有 1 条 `progress`，文本为 `TF_MODEL_SMOKE_PASS`。详情的报告 ID、execution ID、stage 和 turn 与模型及账本对应。 |
| `task_flow_ask` | 模型工具结果返回 `401544b8-9c73-47a4-b8eb-e583580fbfc9`。PG 有 1 条 `open` question，内容为 `TF_MODEL_SMOKE_QUESTION`，详情与 inbox 返回同一个 ID。执行为 `succeeded`，卡片为 `analyze/needs_input`。 |
| 会话和宿主隔离 | 主宿主与 `TASK_FLOW_DISPATCHER=0` 宿主分别运行了无关会话的模型步骤。两个宿主的原始清单均有三个流程工具，模型步骤实际收到的流程工具均为 0。 |
| 直接调用拒绝 | 共 3 次。主宿主的无关会话及结束回合后携带原工具调用 ID 的受管会话各返回 `403 attempt-binding-unavailable`，停用 dispatcher 的宿主返回 `503 host-inactive`。完成两个无关会话探针后，PG 的卡片、执行、意图、报告、交互计数均为 0。结束回合后，拒绝前后的账本查询输出逐字节相同。 |
| 来源定时 | 未覆盖。前一次复跑在隔离环境创建了 PM 来源，匿名请求 `POST /sources/<id>/run` 返回 401。仓内来源运行入口是显式触发批次，导入事务写卡片与收据。dispatcher 的定时执行读取卡片 schedule。见 [来源批次入口](../src/sources/index.js#L182)、[导入事务](../src/sources/index.js#L101)和[定时执行](../src/core/plain.js#L261)。 |

最终回放的受管 execution 为 `d1e37b6e-5ff3-4eb6-a253-d68b29c8c558`，DSH session 为 `session-de72a839-becb-4f2d-9c3c-c8a9b072de5f`，PG 持久化的 prompt 请求 ID 为 `task-flow-94cd3c1d-a4a9-46e5-aace-2bbbd919872c`。两条模型工具结果均来自同一回合。

在已安装 DSH 和 Docker Compose、Docker 已有 `postgres:18` 镜像且本插件依赖已就绪的本机，从 `dsh/task-flow` 运行以下命令。脚本创建独立 home、profile、数据库和回环监听端口，并在退出时清理。

```bash
bash progress/live-dsh-model-smoke.sh
```

最终脚本退出码为 `0`。证据位于 `/private/tmp/tf-model-smoke.3iGeuq6e/evidence`。`active.jsonl` 和 `inactive.jsonl` 记录模型、admission 和拒绝结果。`ledger.json`、`ledger-after-rejection.json`、`card-detail.json` 和 `inbox.json` 提供持久化证据。`cleanup.txt` 确认两个 DSH PID 已退出，Compose 项目 `tf-model-3igeuq6e` 的容器、网络与卷均为 0，端口 `49817`、`49818`、`49819` 无监听，临时工作目录已删除。

## Lead · exact-request 独立复验

真实 DSH 事件中，带请求 ID 的 `user` 消息后还会注入 `runtime-context`、`skill-catalog`、`time-context`。共享回合解析器只忽略这三种上下文消息；额外用户输入、无法核对的请求或不完整回合均不作为当前执行的完成依据。

隔离 profile 重跑 `bash progress/live-dsh-model-smoke.sh`，退出 0。受管分析回合的 `report` 与 `ask` 各落账一次，进入 `needs_input`。无关/已结束回合各拒绝一次（403），停用调度的宿主拒绝一次（503）；拒绝前后账本逐字节一致。普通卡第一次运行成功，续跑复用原会话，在第二回合模型流启动后由人工入口取消；第一回合的文本和成功记录保留，第二回合以 `cancelled-by-user` 结算。隔离 PG18 测试另覆盖取消前被新回合替换、不能误取消新回合的情况。

证据：`/private/tmp/tf-model-smoke.6iMVmbVX/evidence/`（`active.jsonl`、`inactive.jsonl`、两份 `ledger*.json`、`plain-final.json`、`cleanup.txt`）。两宿主、容器、网络、卷及监听端口均已清理。模型使用本地夹具；未验证真实 PTC 子调用、已授权宿主导入、定时拉新或完整 P1b 人工链路，未执行外部写入。

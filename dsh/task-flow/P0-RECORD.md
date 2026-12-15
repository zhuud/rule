# T01 · P0 探测记录

日期：2026-12-05。宿主：DeepSeek Harness 桌面版自带 CLI（runtime node 24.21.0），插件 `@local/dsh-task-flow@0.0.1`。全部探测在隔离 `DSH_HOME=/tmp/t01-dsh-home`、自建 profile `t01` 中进行，未改动 `~/.dsh/profiles/desktop`；探测结束后隔离目录、容器与卷均已删除。

## 结论

| 探测 | 结果 | 要点 |
|---|---|---|
| a 插件加载与面板 | 通过 | 隔离 profile 挂载插件；侧栏「Task Flow」打开主区面板，显示宿主与数据库状态 |
| b PG18 读写 | 通过 | compose 启动 `postgres:18`（18.7），`node --test` 5/5 通过，含临时库读写与迁移幂等 |
| c 向工作区会话发指令 | 通过 | 宿主经 `typertGateway` 建会话、设权限、发指令并读到 `turn/end` |
| d 执行会话凭据隔离 | **不成立** | 沙箱只限写不限读：`~/.ssh/id_rsa` 与 `~/.local/state/sy-sso/*` 在会话内均可读 |

按 PLAN §4.5，**宿主推送与 Wharf 交付保持关闭**，只交付本地结果与人工接管入口。

## a · 插件加载与面板

```bash
export DSH_HOME=/tmp/t01-dsh-home
DSH="/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
"$DSH" plugin --profile t01 add link:/Users/zhuud/AI/rule/dsh/task-flow
# profile bundles: @deepseek-ai/dsh-base, @deepseek-ai/dsh-web-app, @local/dsh-task-flow
"$DSH" t01 --no-open --host 127.0.0.1 --port 55433
```

启动前须清掉继承自当前 DSH 会话的 `DSH_PROFILE / DSH_PROFILE_DIR / DSH_SESSION_ID / DSH_WEB_URL` 等变量，否则健康接口报告的 profile 仍是 `desktop`。

证据：

- 客户端包随 `/plugins/??...,@local/dsh-task-flow/client.js` 合并请求返回 200；侧栏出现「Task Flow」，点击后主区渲染面板（截图 [p0/panel.png](p0/panel.png)）。
- `GET /api/task-flow/v1/health`（带同源 Origin）：`{"ok":true,"host":{"plugin":"@local/dsh-task-flow","version":"0.0.1","pid":30300,"node":"v24.21.0","profile":null},"db":{"ok":true,"version":"18.7 (Debian 18.7-1.pgdg13+5)","database":"taskflow","latencyMs":29}}`
- 无 Origin 的裸 curl 返回 403（同源围栏生效）。

## b · PostgreSQL 18

```bash
export TASK_FLOW_PG_PASSWORD=$(openssl rand -hex 16)
docker compose -f docker/compose.yml up -d --wait
node --test
docker compose -f docker/compose.yml down -v
```

```text
dsh-task-flow-postgres-1 Up 2 seconds (healthy) 127.0.0.1:55432->5432/tcp
✔ connects to PostgreSQL 18
✔ reads back a write in a temporary database
✔ migration runner is idempotent on the reserved layout
✔ same-origin loopback requests are trusted
✔ cross-origin, bare, and remote requests are refused
ℹ tests 5  pass 5  fail 0  skipped 0
```

测试在随机临时库 `tf_test_*` 中执行，结束时 `drop database ... with (force)`。未设 `TASK_FLOW_PG_PASSWORD` 时三项 DB 用例跳过并说明原因。Docker Hub 在本机超时，镜像经 `docker.m.daocloud.io/library/postgres:18` 拉取后打 `postgres:18` 标签（digest `sha256:64c8b0d3…`）。

## c · 会话指令

探测路由 `POST /api/task-flow/v1/probe/session` 只在 `TASK_FLOW_PROBES=1` 时注册。流程：`workspaceRegistry.create(/tmp/t01-ws)` → `session/create` → `session/rename` → `/permission <preset>`（`commands.execute`）→ `session/prompt`（mode `queue`）→ 轮询 `session/list` 至非运行 → `session/follow` 读 `turn/end`。模型 `gpt/gpt-6.2-sol`。

| 预设 | 会话 ID | 回合 | 结束状态 |
|---|---|---|---|
| workspace-write | `session-df2df2b1-4f2a-4c03-8600-762746f6d46e` | 1（turn/end seq 26） | completed |
| workspace-write（含写探测） | `session-f96e4805-e2fb-411c-9a2a-283dac58f70d` | 1（turn/end seq 32） | completed |
| read-only | `session-96f06991-fe64-4db0-94bc-fc189f091fa3` | 1 | 未结束：模型请求提权，停在 `approval/asked` |
| read-only（禁止提权） | `session-e5a42250-5447-42a6-ad3b-d9b796f93134` | 1 | 未结束：模型反复传空 `justification` 被工具拒绝，探测超时 |

工作区 ID `8222c2d6-3ca3-4555-8b82-08226844d94a`。read-only 两次未结束暴露两个执行器约束：审批挂起时会话保持 running，需要单独识别 `approval/asked`；轮询须设上限并能取消回合。

## d · 执行会话凭据隔离

探测脚本对每个文件只做 `head -c 1 >/dev/null`，输出 yes/no，不输出内容；另在工作区外创建再删除一个空文件以确认沙箱生效。

| 主体 | `~/.ssh/id_rsa` | `~/.local/state/sy-sso/` 列目录 | `app-pm.json / app-sqlquery.json / gateway.json` | 工作区外写入 |
|---|---|---|---|---|
| 本人 shell（基线） | yes | yes | yes | — |
| 会话 · workspace-write | **yes** | **yes** | **yes** | no |
| 会话 · read-only | 实测未取得（见 c） | — | — | — |

源码印证 read-only 结论相同：`@deepseek-ai/dsh-sandbox-local` 生成的 Seatbelt profile 为 `(allow default)` + `(deny file-write*)` + 写根白名单，没有任何读限制；`dsh-fs-sandbox` 也只拦截写。因此所有内置预设下，执行会话都能读本人 SSH 私钥与 sy-sso 会话文件。`(allow default)` 同样放开网络，会话可访问回环上的宿主接口；宿主审批入口能否被会话调用未单独实测，按不隔离处理。

影响：PLAN §4.5 的隔离前提不成立，T07 的推送与 P2 Wharf 交付保持关闭。若要开启，需要另起 OS 用户或容器运行执行会话，再重测本项。

## 冻结的插件布局

```text
dsh/task-flow/
├── package.json  index.js  cordis.patch.yml  client/index.js
├── docker/compose.yml
├── schema/                      # T02
├── migrations/                  # 0001 T02 · 0002 T03 · 0003 T04 · 0004 T05 · 0005 T06 · 0006 T07
├── src/core/db.js  migrate.js   # 连接配置、健康探测、编号迁移（tb_tf_schema_migration）
├── src/api/plugin.js  http.js   # 宿主入口、/api/task-flow/v1 路由、同源围栏
├── src/executor/dsh-session.js  # 会话适配器：create / permission / prompt / waitForTurnEnd
├── src/sources/  src/workspace/ # T05 / T06
└── test/                        # node --test
```

环境变量：`TASK_FLOW_PG_PASSWORD`（必填）、`TASK_FLOW_PG_HOST / PORT / USER / DATABASE`（默认 127.0.0.1 / 55432 / taskflow / taskflow）、`TASK_FLOW_PROBES=1`（仅探测时注册会话探测路由）。

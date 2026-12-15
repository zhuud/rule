2026-12-05T06:55:58Z t07 start: PG tf-t07 up on 55439
2026-12-05T07:07:31Z t07: migrations/0006_delivery.sql, src/delivery/{index,repo,check,outbox}.js, flow.js host stages verify/deliver + default result, routes reconcile/takeover/push, client delivery section; test/delivery.test.js 3/3
2026-12-05T07:08:01Z t07 done: node --test 55/55; tf-t07 down -v; status ready (plugin.js wiring of delivery is out of boundary)

## 本地确认与人工核对

- 实施前快照只能排除既有异源路径，不能证明新增路径归属。即使配置为自动，当前宿主也要求本人逐仓确认非空变化集。确认前在相应工作目录用 `git diff <baseSha> <treeDigest>` 核对完整改动；只在所有改动均属本任务时批准。若含混入的改动，先保留并移出任务目录，再重新验证。审批绑定仓库、规格版本、完整 HEAD 与已验证树；无摘要旧审批或树变化均不会触发提交。
- 本地提交记录为 `unknown`：在活动宿主对 `POST /api/task-flow/v1/action` 提交 `{"action":"reconcile","itemId":"<工作项 UUID>"}`。宿主只在任务分支找交付尾注，不重发 Git 命令。仍未知时，先确认旧宿主和 Git 进程已停止，并核对该分支；只有能证明未生效时才添加 `"evidence":"<实际核对依据>"`。接口结算为 `failed` 后由本人从原任务重跑。
- 通知记录为 `unknown`：同一路由提交 `{"action":"reconcileNotification","messageId":"<发件箱 UUID>","outcome":"sent","evidence":"<实际送达依据>"}`；只有能证明未发送时才用 `not-sent`。接口只结算，不重发。用 `GET /api/task-flow/v1/items/<工作项 UUID>` 查看 `flow.delivery` 中的交付行与通知 ID。缺证据应留在 `unknown`。

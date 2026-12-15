# T03 验收记录

隔离 DSH 宿主（独立 `DSH_HOME`、profile `t03`）+ Compose PG18（项目 `tf-t03`），工作区 `/tmp/t03-ws`，权限「工作区可写」。离线用例 `node --test` 34/34 通过。验收代理在写本记录前中断，以下由协调者依据留存截图与接口输出整理，环境已清理。

| 项 | 结果 | 证据 |
|---|---|---|
| 单次到点执行一次 | 通过 | 卡片「T03 单次定时冒烟 B」定于 14:33:00，执行记录仅 #1：14:33:01 开始、14:33:29 结束，输出 PONG，11377 tokens。[截图](p0/t03-detail-after-refresh.png) |
| 刷新后可查历史与会话 | 通过 | 刷新后详情显示执行记录、会话 ID 与事件 `item.created → plain.configured → run.requested → run.started → run.settled` |
| 手动续跑进入同一会话 | 通过 | #2「续跑」14:34:46–14:34:55，会话 ID 与 #1 相同，输出 PONG2。[截图](p0/t03-continuation.png) |
| `items/:id` 经真实前缀路由 | 通过 | 宿主返回 `work-item@1`，`version: 7`、`runState: done`，与界面一致 |
| 看板与新建表单 | 通过 | [看板](p0/t03-board.png) · [新建](p0/t03-compose.png) |

cron、预算拦截、权限确认、审批等待/超时/取消、同键并发、重启接回由离线用例覆盖（`test/plain.test.js`）。

未覆盖：卡片「T03 单次定时冒烟」（手动、草稿）未执行，不影响以上结论。

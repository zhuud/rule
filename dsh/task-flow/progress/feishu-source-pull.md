# 飞书来源 · 面板手动拉取

日期：2026-12-07。宿主：DeepSeek Harness 桌面版（桌面宿主 pid 40755；隔离验证用同一份宿主代码）。插件 `@local/dsh-task-flow@0.0.1`，工作树 `dsh/task-flow`。

## 结论

- 正常流程是面板「来源 → 立即拉取」→ `POST /api/task-flow/v1/sources/<id>/run`。修复前该请求在宿主层返回 404（空响应体），插件处理函数未被触达。
- 根因：`src/sources/index.js` 把前缀路由注册为 `SOURCE_PREFIX + '/'`。带尾斜杠的 path 匹配不到任何子路径，与 `test/router.js` 的 `matchRoute` 规则一致；可用的 `/items` 前缀路由不带尾斜杠。匿名 POST 先被宿主认证拦成 401，把 404 盖住；路由测试又用了宽松的 `startsWith`，所以一直没暴露。
- 修复：前缀改为 `SOURCE_PREFIX`；`test/sources.test.js` 改用 `matchRoute`。隔离 PostgreSQL 18 上 `test/sources.test.js` 13/13 通过、零跳过；旧写法下该 URL 匹配不到路由。
- 面板新增「来源」入口（`client/index.js`，新增 79 行）：列表与状态、立即拉取、恢复、添加飞书来源。

## 验证

隔离宿主（web 60282、PG 55443、独立 DSH_HOME、真实 HOME 以复用 lark-cli 登录态）：

| 步骤 | 结果 |
|---|---|
| 空库打开面板 → 来源（0）→ 添加「飞书任务」 | `POST /sources` 201；空名称由前端拦截，非法名称服务端 400 并行内报错 |
| 立即拉取 | `POST /sources/<id>/run` 200；显示「看到 1 条，新建 1 张」；看板「待规划」出现卡片 |
| 再次拉取（独立验收） | 200；「看到 1 条，新建 0 张」；同一 externalId 仍只有一张卡 |
| `POST /sources/<id>/resume` | 409 `source-not-resumable`，路由命中 |
| 来源读回 | `state:idle`，`lastRunAt` 与 `lastSuccessAt` 更新 |
| 不回归点检 | 待我处理、新建、详情、已归档、设置均无报错 |

截图与读回见 [evidence/feishu-source-pull](evidence/feishu-source-pull/)。隔离宿主、容器、卷与临时目录在验收后已删除。

## 未覆盖

- 桌面宿主不热重载服务端代码：修复后桌面宿主仍返回 404，需重启桌面端才生效。
- 「恢复」按钮只在 `auth_required`/`failed` 状态出现，真实运行未触发；`ok:false` 与 409 busy 的界面分支同理，只经代码走查。
- 定时拉新未实现，按 PLAN §9 不开放。PM 来源未改动。

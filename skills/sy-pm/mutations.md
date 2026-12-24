# 显式写入：Bug 表单、流转与既有排期

仅在用户授权具体目标时提交。以下命令默认只读；执行时在**相同参数**上同时加 `--execute --idempotency-key KEY`。键对应一次意图，不因中断或未核验换键重跑。入口 `bin/sy-pm`。

## 创建

1. 运行 `sy-pm bug-create-fields`，按本次返回的 `fields` 填入本地 UTF-8 JSON 对象。键可用元数据 key 或精确名称，不要同时使用两者。不要猜必填信息；隐藏、只读、未知字段不允许赋值。
2. 普通文本/富文本直接传字符串。单选用选项文本；产品优先用所选业务 ID 对应的 `linkage` 选项，联动里没有该业务的选项表时退回字段自身的选项（与参考 `bug_create.go:258` 一致）。单人传 PM 账号，多人传账号数组（可用 `users` 查证）。关联需求用完整 `SY-P-…`、`SY-B-…` 或 `SY-T-…`。以下是写法示例，不是可复用的默认值：

    ```json
    {"主题":"测试环境的保存结果未更新","所属业务":"业务甲","所属产品":"产品乙","缺陷处理人":["tester.a"]}
    ```

3. `sy-pm bug-create --fields-file ./bug.json --attachment './证据 1.png'` 只校验，输出字段名、附件 basename 和大小，不输出字段内容或上传附件。可重复 `--attachment`；只接受本地普通文件，不读符号链接、管道或目录。最多 32 份，每件 **小于** 50 MiB，总计 ≤100 MiB；字段文件 ≤1 MiB。主题最多 100 个字符且不能含表情等 4 字节字符（服务端同样拒绝）。服务端逐个上传附件且不报告单个附件失败。附件随创建一次 multipart 提交，不将本地路径伪装成正文图片 URL。字段或附件本地校验失败时错误码 `PM_BUG_CREATE_INVALID`、`outcome:"preview"`、`validation_errors` 一条中文说明，未发出任何请求。
4. 提交后按应答中的 `key`、`id` 或 `issue_id` 读取 Bug 并核对身份、主题。`verified:true` 不代表逐个读回了附件。应答没有可核对的引用时，命令仍以退出 0 返回 `outcome:"succeeded"`、`verified:false`，因为没有 `ref` 的 Bug 已创建成功；此时提示用户到“我创建的”缺陷中人工核对，不以失败退出码报告它（参考 `bug_create.go:374-376`）。

## 状态

`sy-pm bug-actions --bug PM-82` 返回当前会话可见的 `confirm`（确认）、`resolve`（解决问题）、`defer`（遗留）、`not-a-bug`（不是问题）、`duplicate`（重复问题）。不支持的动作不列出。只用内部 `PM-数字` 或正整数 ID；业务编号、关联需求、标题或 URL 都不是目标引用。

`sy-pm bug-status --bug PM-82 --action defer --fields-file ./action.json` 预览当前流转；没有字段时省略 `--fields-file`。文件限 64 KiB，按动作自己的字段 key 填：输入为字符串、单选为 `{"value":"选项文本"}`、单人为 `{"name":"账号"}`，多选/多人为相同结构的数组。只能使用当前公布的可写字段，必填不能为空。流转字段只核对线格式与账号形状，选项值是否合法交给服务端判定（参考 `bug_status.go:205-220`），服务端新增的合法选项不会被本地阻止；创建表单则按元数据核对选项（参考 `bug_create.go:261-266`），两处差异来自参考实现本身。不支持的表单类型会停止提交。

`sy-pm bug-resolve --bug <ref> [--fields-file] [--execute --idempotency-key]` 封装“读动作 → 判断是否需先确认 → 预览/执行 → 读回”，`--bug` 额外接受 Bug 页面 URL（`SY-Bug-数字` 没有已证实的查询路径，不接受）；输出与 `bug-status --action resolve` 相同的 `outcome` 结构。不带 `--execute` 时零副作用。

`resolve` 已可用就直接执行；仅可确认时先确认、读回身份与目标状态，再按新公布的字段执行解决并再次读回。两个步骤**不构成事务**。预览中第二步 `fields_validated:false` 表示最终表单尚不可见；确认本身需要字段时先显式确认，不用解决动作的参数代填。

## 恢复

错误查看 `outcome`、`steps`、可用的 `ref` 及上次核实的 `status`，不依赖服务端报错正文。`not_attempted` 没有提交；`rejected` 是明确业务拒绝；`unknown` 是请求已尝试但无法判断结果；`unverified` 是已获成功应答但读回未核实；`partial` 表示已核实前一步，后续未完成。

不自动重放任何写步骤。用 `bug-actions` 或 `bug-detail` 重新核对引用、身份、状态；创建无引用时从「我创建的」结合标题、时间、关联需求和附件人工核对。`bugs --mine` 按处理人筛选，查不到不是创建失败的证明。写入应答的 -999/401/403 记为 `rejected` 并归入 `PM_BUG_*_REJECTED`；创建应答业务码 1000 可能发生在 Jira 已建单之后，记为 `unknown`（`PM_BUG_CREATE_UNCERTAIN`）；读回时遇到则归入 `*_UNVERIFIED`。登录失效（`AUTH_REQUIRED`，含 403）先由本人恢复登录，再只读核对。

## 进入排期

`schedule-enter --issue <需求>` 只预览，不创建排期。执行须带预览哈希和独立幂等键。命令从需求详情读取唯一的「进入排期」动作，只允许空表单、目标为「待排期」；不按状态文案猜测，不写死动作 ID。执行时复查计划，经本人身份校验后向 `/api/issue/update-status` 提交 project、issue_id、issue_key、transition_id。

流转可能改变工作流状态，即使前后同名。若首次读回与原需求身份、状态 ID 和开关完全一致，仅补查一次详情，不重发流转。以读回的 `current` 为准：需求身份、目标状态 ID 和可排期标志必须同时匹配。`unknown` 或 `unverified` 时保留键，先只读核对，不重放、不继续追加。

## 改删既有排期

`schedule-edit` / `schedule-del` 只按 `--issue` 与 `--id` 操作一条未删除的需求排期，默认预览，零副作用。预览与执行都实时读取 `/api/scheduling/temp-detail`（传 `id` 时只返回这一条）；`plan_hash` 覆盖整条当前记录、请求体与副作用说明，执行前重新生成，任一字段变化报 `PLAN_CHANGED` 且不写入。执行同样需要 `--execute <plan_hash> --idempotency-key KEY`，由本机账本防重放、发送前做身份核对，写后按 ID 读回：删除须读不到该条，修改须逐字段等于请求；不符记为 `unverified`（`RECONCILE_REQUIRED`），不自动重试。

| 命令 | 发送 | 不发送 |
|---|---|---|
| `schedule-edit` | `/api/scheduling/save`：`id`、`issue_id` 与实际变化的 `describe`、`user_name`、`start_time`、`end_time`、`workload` | `scheme_id`、`sub_task_id`、`status`：前两者会恢复本需求已删的里程碑，`status` 会触发需求流转与待办改写 |
| `schedule-del` | `/api/scheduling/del`：`issue_id`、`scheme_id`、`id` | `is_last`：会把所在里程碑一并从本需求删除 |

服务端副作用（pm-server `EloquentSchedulingRepository.php`、`SchedulingController.php`，预览的 `side_effects` 逐条列出）：

- **不可撤销**：修改原地覆盖、不留旧值；删除是软删除，PM 没有恢复接口。需要回退时只能用预览里的 `before` 重新追加或再改。
- **工作量重算与需求回写**：负责人、起止日或工时变化，以及任何删除，都会让服务端重读本需求全部未删除排期，并以调用者身份回写需求的计划开发开始/提测/联调/测试起止/上线日期、前端/后端/测试与总计划工作量、实际工作量、测开比、上线工作量和排期参与人。删除最后一条时参与人清空、工作量归零，日期保持原值。只改描述不回写。回写失败（如调用者在 Jira 无权编辑该需求）被服务端静默忽略，排期改动仍生效；回执 `requirement_sync` 只转述服务端回显的计划日期与总工时，不证明需求已更新，需要时用 `issue --full` 核对。
- **其他**：推送工作台待办同步队列；删除另写一条操作日志。
- **工时**：改起止日时必须同时给 `--workload`（0.5、1、1.5、2），否则服务端按节假日表自行重算，预览无法确定结果；服务端拒绝超过 2 天。

权限：服务端只校验登录态，以及该 ID 属于此需求且未删除，不按角色或负责人限制；所以本命令不以“服务端会拦”为前提，只在用户点名这一条并看过预览后执行。新负责人用 `get-exact-user` 精确查证，该接口不过滤离职账号，预览里核对 `diff`。`rejected` 表示服务端明确拒绝（如记录已被他人删除），`unknown` 表示请求已发出但结果未知，二者都先用新预览读回再决定，不换键重做。

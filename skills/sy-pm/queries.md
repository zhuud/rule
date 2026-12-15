# PM 查询：账号、排期、缺陷与详情

入口 `bin/sy-pm`，可从其他目录以绝对路径运行。每次只输出本次查询结果的 JSON，不自动登录，不修改 PM。

```sh
sy-pm users --text 小林
sy-pm users --exact lin,chen                            # 完整账号精确查，无 50 条上限
sy-pm schedule --user 小林 --week                      # 姓名唯一→账号→排期→精简摘要；--json 输出原始树
sy-pm user-gantt --mine --start 2026-08-03 --end 2026-08-09
sy-pm user-gantt --user lin,chen --start 2026-08-03 --end 2026-08-09 --page 2 --page-size 5
sy-pm bugs --user lin
sy-pm bugs --mine --issue SY-P-121
sy-pm bugs --issue PM-21
sy-pm bug-stats --issue SY-P-121                        # 只要数量时不翻 Bug 列表
sy-pm issue --ref SY-P-121                              # 业务编号 / PM-21 / 4032 / 页面 URL 都可
sy-pm issue-detail --issue PM-21                        # 只要内部 key 或数字 ID 时用底层命令
sy-pm bug-detail --bug 4032
```

**账号与范围**：`users --text` 按姓名或账号包含匹配在职人员，最多返回 50 条（满 50 条时用更完整的词重查）；`users --exact a,b` 按完整账号精确查，没有条数上限，但服务端不过滤离职状态，只返回与请求逐字相同的账号（大小写不同的不算）。两者都返回账号 `name` 和显示名 `display_name`，传给 `--user` 的是账号。`schedule --user` 与排期负责人写的是 ASCII 账号时先精确查，查不到才按姓名模糊搜索。排期与缺陷的 `--mine` 从 PM 当前会话确认本人，与 `--user` 互斥；缺陷结果顶层附 `user`（实际使用的处理人账号）和 `issue_code`（关联需求业务编号，传内部 key 时是解析结果），仅在非空时出现。缺陷不能无条件拉全员：至少传一个处理人或关联需求。只有标题或业务编号时，不猜内部 ID。

**排期**：起止均是包含当日的 `YYYY-MM-DD`，含两端最多 92 天（PM 甘特接口上限）。`schedule` 的 `--week` / `--month` 按上海时区的当天换算为周一至周日、当月 1 日至月末，`--range START END` 自定义；未指定时前后各取一个自然月，并在输出的 `start` / `end` 中告知实际起止。默认排除挂起需求、白名单人员，显式使用 `--include-paused` / `--include-exempt` 可纳入（仅 `user-gantt`）。`rows` 是人员(1) → 需求(2) → 排期任务(3) 的树，每行固定带 `start_time`、`end_time`、`saturation_rate`、`realWorkload`；按 `issue_key` 定位需求，不取节点自身的 `key`。需求与任务共享从需求详情核对的 `issue_code`；同页同一需求只查一次，补齐失败不返回部分结果。`days` 只含已返回的日期工时，不补周末、零工时或推算工期；同一需求的多个任务不是多条需求。

**schedule 的精简摘要**：`tasks` 每个排期任务一行，含 `date`（有工时的日期，多日则多行）、`issue_code`、`name`、`workload`；没有工时日期的任务不出现。姓名零匹配退出 1 `NOT_FOUND`，多个候选退出 3 `AMBIGUOUS` 并输出 `candidates`，不替用户选。

**缺陷**：`--user` 只收单账号，按缺陷处理人筛，不代表报告人、创建人或当前待处理人。可叠加 `--issue SY-P-…`、`SY-B-…`、`SY-T-…` 或 `PM-…`；内部 key 先解析需求业务编号。服务端是包含匹配，按完整关联编号（输入 key 时还核对关联 key）验真；不符时报错，而非计入精确统计。列表的 `assignee`、`todo_user`、`reporter` 分开，展示名不能当成账号认领。默认全部状态；仅在读完范围内各页并明确实际状态后，才可计算“未解决”数。

**需求缺陷统计**：`bug-stats --issue <SY-P/B/T|PM-key|数字ID|页面URL>` 一次返回 `{ok, issue_key, issue_id, issue_code, url, total, open, confirmed, resolved, closed, other}`。服务端按 Bug 的关联需求 key 统计：`open` 为状态 10600、`confirmed` 为 11401、`resolved` 为 5、`closed` 为 6/11902/11900，`other` 是其余状态（总数减各项）。统计 SQL 出错时服务端也返回全零，所以总数为 0 时会再查一页 Bug 列表核对，列表非空即报 `INVALID_RESPONSE`；需要逐条内容或其他状态口径时改用 `bugs --issue` 分页。

**分页**：排期按人员分页（默认 20），缺陷按缺陷分页（默认 50）。JSON 的 `pagination.current_page/per_page/total` 是服务端分页，`total` 不是当前页长度。仅取一页时写明范围；遇到重复页、提前空页或错误时不要称作完整列表。空排期不证明人员不存在；空列表也不证明权限外没有数据。

**详情和 PRD** `issue-detail` / `bug-detail` 接收 `PM-<正整数>` 或数字 ID。`issue --ref` 也可从页面 URL 提取 `issue_id`，或用 `SY-P/B/T-数字` 在最近 12 个日历月的本人排期和关联 Bug 列表里定位需求。单个排期窗口或 Bug 列表最多查 10 页，超限、分页变化或详情编号不符时改用内部 key、数字 ID 或页面链接。查缺陷用 Bug 列表行本身的 `id` / `key`，其中 `issue_key` 指关联需求。`description_html` 是详情正文，`prd_url` 是单独的文档入口。需要读 PRD 时按用户授权使用对应文档工具。 `issue --ref` 的业务编号解析读三路来源：本人排期、该需求的 Bug 列表、PM「全部需求」视图搜索（编号逐字相等才算命中），给出多个 key 时报歧义。

**可选字段**：详情中的人员、产品/业务、架构链接、评审结果、缺陷原因与生命周期时间在 PM 未返回时省略键，不输出 `null` 或空串占位；需求日期在 `dates` 内按有值输出，缺陷的 `confirmed_at` / `resolved_at` / `closed_at` 直接在顶层。

**字段来源**：核对离线契约快照 `c2b28b93967c` 的 `internal/pm/{gantt,bugs,detail,issue,bug_detail,users}.go` 和 `skills/soyoung-pm/references/{gantt,bugs,details}.md`。Python 查询直接使用 PM 的固定接口，无需快照或参考 CLI。详情人员仅保留账号和显示名；多人角色是数组。列表的处理人字符串不等于详情的处理人数组。更新时间只取 `updated`，不用创建时间替代。`dates` 分别保留有值的计划、基线和实际时间；空值不猜。

**错误**：PM 登录失效码 -999 及业务码 401、403 都归为 `AUTH_REQUIRED`（退出 2）：由本人恢复登录后继续只读核对，不循环扫码，也不把权限不足当作空结果。

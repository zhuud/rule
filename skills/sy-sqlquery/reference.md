# 安装、参数与排障

## 安装

macOS/Linux，Python 3.9+，公司内网或 VPN。**登录态由 `sy-sso` 提供**：把 `skills/sy-sso/` 与 `skills/sy-sqlquery/` 一起装进 `~/.agents/skills/`（仓库安装器会同时处理），本 Skill 默认找同级目录的 `sy-sso`，其他布局用 `SY_SSO_HOME` 指向 `sy-sso` 目录。业务包不互相 import，只通过 `sy_sso.auth.app_session("sqlquery")` 取会话；退出码、sy-sso 定位、`Failure` 映射与输出脱敏统一来自 `sy_sso.bridge`（契约见 [sy-sso reference](../sy-sso/reference.md#bridge)），本包不保留副本。SQLQuery 应用会话由 sy-sso 经引导链（`/login/` → `/authenticate?token=` → 落地）建立，客户端不自行处理；CSRF 头取自 AppSession Cookie 中的 `csrftoken`。写 stdout 前用会话 Cookie 值做文本级脱敏，任何情况下 Cookie 值不出现在 stdout/stderr。

**第三方依赖：`sqlglot==26.0.0`**（[requirements.txt](requirements.txt)），用途是解析完整 MySQL AST，证明语句只含单条 `SELECT/UNION` 或其 `EXPLAIN`；首词或正则无法覆盖子查询、UNION 分支、函数限定名和锁定读。安装：

```sh
python3 -m pip install --user -r skills/sy-sqlquery/requirements.txt   # 或装进宿主虚拟环境
```

缺少 sqlglot 时 `query` 与 `describe` 退出 2 并返回 `DEPENDENCY_MISSING`；其他子命令与 `--help` 不需要它。回环测试需先装 sqlglot，因此本包测试不用 `-S`；测试替换 `HOME` 后仍把 sqlglot 所在目录传给子进程，`--user` 安装同样可用：

```sh
python3 -B -m unittest discover -s skills/sy-sqlquery/tests
```

测试只启动 `127.0.0.1` 回环假服务并使用合成 SQL 与响应，不访问真实内网域名、不真实登录。

## 登录

```sh
"$HOME/.agents/skills/sy-sqlquery/bin/sy-sqlquery" login    # 转调 sy-sso login --system sqlquery
"$HOME/.agents/skills/sy-sqlquery/bin/sy-sqlquery" status
```

PM 与 SQLQuery 共用安全网关会话（`gateway.json`），应用会话分别保存；`login` 需要扫码时由 sy-sso 在 stderr 输出 `二维码图片：<绝对路径>`。普通命令只复用有效会话，不弹二维码。

## 参数

```sh
sy-sqlquery instances [--environment test|other]
sy-sqlquery find --like '<关键词>' [--instance '<精确实例名>'] [--test]
sy-sqlquery databases --instance '<精确实例名>'
sy-sqlquery tables --instance '<精确实例名>' --database '<库>'
sy-sqlquery describe --instance '<精确实例名>' --database '<库>' --table '<表>'
sy-sqlquery query --instance '<名>' --database '<库>' (--sql '<语句>' | --sql-file ./query.sql) [--limit 100]
```

| 项 | 说明 |
|---|---|
| `--instance` / `--database` / `--table` | 精确名称，非空、无首尾空白；实例须是当前会话可见的 MySQL 实例，不自动模糊匹配。 |
| `--environment` | `test`：只保留精确名为「测试」的实例；`other`（默认，含未说明环境）：排除「测试」。`data` 始终是全部可见实例，`candidates` 是筛选结果。 |
| `find --like` | 1..128 字符的关键词，按字面子串（不区分大小写）分别匹配库名与表名；`%`、`_` 不作通配符。`--test` 只保留「测试」实例，默认排除；`--instance` 指定后不再按环境筛选。库名命中时返回该库全部表；某实例无库名命中时，库数不超过 6 才逐库匹配表名，否则记入 `skipped`（`reason: NO_DATABASE_NAME_HIT`），用 `--instance` 指定后完整扫描。平台拒绝浏览的实例或库同样记入 `skipped`（`reason: SQLQUERY_REJECTED`），不让整次查找失败。`scanned` 是实际请求的实例、库、表数量。只输出候选，不自动选。 |
| `--sql` / `--sql-file` | 二选一。文件必须是普通文件、UTF-8、无 NUL、非空且最多 64 KiB；文件错误不回显路径或正文。 |
| `--limit` | 1..1000，默认 100。是返回行数上限，不是扫描量上限；脚本不自动给 SQL 加 LIMIT。 |
| 超时 | 单次请求超时由 sy-sso 决定（AppSession 固定上限），本包不提供 `--timeout`，避免只校验格式、实际不生效的参数。 |

成功时 stdout 输出一个 JSON 对象（含换行最多 1 MiB），退出 0。失败从 stderr 返回错误码与中文说明。`describe` 固定查询 `information_schema.columns`，用 UTF-8 十六进制字面量对 `table_schema` 与 `table_name` 做精确等值匹配，SQL 经同一只读校验。`--database` 同时是平台查询页的默认库。

| 退出码 | code | 处理 |
|---|---|---|
| 2 | `AUTH_REQUIRED` | 没有有效会话；提示本人运行 `sy-sso login --system sqlquery`，不自动登录。 |
| 2 | `INVALID_INPUT` | 参数、SQL 文件或 `--limit` 不合法；查 `<子命令> --help`。 |
| 2 | `SQL_REJECTED` | SQL 未通过只读校验。按 message 的类别修正，不回退到原始提交。 |
| 2 | `DATABASE_MISMATCH` | SQL 显式库名与 `--database` 不一致；`databases` 字段列出冲突库名。 |
| 2 | `DEPENDENCY_MISSING` | 缺 sqlglot 或找不到 sy-sso；按上文安装。 |
| 2 | `CONFIG_ERROR` | 应用会话来源不受信任（只接受正式 HTTPS 源或回环测试源）。 |
| 1 | `INSTANCE_NOT_FOUND` | 实例不可见或按环境筛选后无候选；列出可见实例后询问，不换实例兜底。`find` 零匹配不是错误：`matches` 为空数组。 |
| 1 | `SQLQUERY_REJECTED` | 平台返回非零业务状态（权限、脱敏、语法或审核拒绝）；不回显平台消息。 |
| 1 | `INVALID_RESPONSE` | 响应形状不符合契约；整批失败，不返回部分结果。 |
| 1 | `REQUEST_ERROR` / `LOCAL_ERROR` / `OUTPUT_LIMIT` | 传输失败、本地目录或结果超过 1 MiB；不自动重试昂贵查询。 |

## 只读校验

1. 词法层（标准库）：UTF-8、无 NUL、不超过 64 KiB；拒绝 `/*!…*/`、`/*M!…*/` 可执行注释；`--` 后必须紧跟 ASCII 空白，拒绝 `//`；字符串、反引号标识符和合法块注释内的相同字符不受影响；只允许一个尾随分号，分号后只能是空白或注释。
2. AST 层（sqlglot，MySQL 方言，严格报错）：去掉 `EXPLAIN` 前缀后根节点必须是 `SELECT` 或 `UNION`（`EXPLAIN ANALYZE/FORMAT/PARTITIONS` 因此被拒绝）；任意层级的 `SELECT` 不得含 `FOR UPDATE`、`LOCK IN SHARE MODE`、`INTO`、`WITH`、`OVER`/命名窗口、优化器提示、`LATERAL`、`PIVOT`、`TABLESAMPLE`、`CONNECT BY`、`QUALIFY`、`SELECT * EXCEPT/REPLACE`，且必须有返回列；拒绝 `@` 变量、`@@` 系统变量、`:=` 赋值、`?`、`:x`、序列推进、`SHOW/DESC/DESCRIBE`、DML/DDL、`CALL/SET/USE/DO/VALUES`、事务语句、`JSON_TABLE`、`UNNEST`/`GENERATE_SERIES`、`VALUES` 派生表、`EXCEPT/INTERSECT`、三段以上限定名（`a.b.c` 表、`db.t.col` 以外的列）、非标识符表名；拒绝带库名前缀的函数（如 `db.func()`）和有副作用或资源消耗不可控的函数（`SLEEP`、`BENCHMARK`、`GET_LOCK`、`RELEASE_LOCK`、`RELEASE_ALL_LOCKS`、`IS_FREE_LOCK`、`LOAD_FILE`、`SYS_EXEC`、`SYS_EVAL`、`MASTER_POS_WAIT`、`WAIT_FOR_EXECUTED_GTID_SET`、`NEXTVAL`、`JSON_TABLE` 等）。函数名按解析后的真实名称比对，反引号写法（``sleep`(1)`）与大小写变体同样命中黑名单。
3. 显式库名：从 AST 的 `db.table`、`db.table.column` 限定中提取，与 `--database` 不一致即拒绝。

AST 校验是客户端约束，不是数据库安全沙箱：无法证明任意未限定函数都无副作用，也不判断查询成本或服务器 SQL mode。数据库只读账号、平台权限和服务端审核仍是最终边界。

与参考实现（sqlparser）的已知差异：参考解析器不支持的合法 MySQL 语法（`SUBSTRING(... FROM ...)`、`TRIM(BOTH ... FROM ...)`、`POSITION(... IN ...)`、`EXTRACT`、`GROUP BY ... WITH ROLLUP`、`ANY/ALL/SOME`、`XOR`、`MEMBER OF` 等）本包照常放行——它们是无副作用的纯函数/纯语法，参考的拒绝来自解析器能力而非策略；反过来本包更严格：`@var` 读取、优化器提示 `/*+ */`、`SQL_NO_CACHE` 等修饰符、`NEXTVAL()`/`IS_FREE_LOCK()` 等函数参考放行而本包拒绝。sqlglot 不接受中缀 `a MOD b`（用 `a % b` 等价写法）。

## 排障

- `DEPENDENCY_MISSING`：先确认 `skills/sy-sso/sy_sso/auth.py` 存在，再确认 `python3 -c "import sqlglot"` 成功。
- 实例列表为空：检查是否在内网或 VPN，以及账号是否有 `can_read` 标签的实例；不等于实例不存在。
- 查询失败但 `status` 为 0 以外的值：平台审核或权限拒绝，按平台页面核对，不换 SQL 变体反复探测。
- 本地回归：`python3 -B -m unittest discover -s skills/sy-sqlquery/tests`。

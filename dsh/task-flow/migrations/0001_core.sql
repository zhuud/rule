-- T02 · 任务账本核心：工作项、执行尝试、副作用意图、审计事件

create table tb_tf_work_item (
  id bigint generated always as identity primary key,
  uid uuid not null,
  title text not null,
  type text not null,
  run_state text not null default 'draft',
  stage text not null default 'intake',
  source_kind text not null default 'manual',
  source_external_id text,
  task_number text,
  document jsonb not null,
  version integer not null default 1,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_work_item_uid unique (uid),
  constraint chk_tf_work_item_run_state check (run_state in ('draft', 'queued', 'running', 'needs_input', 'awaiting_approval', 'blocked', 'stopping', 'paused', 'done', 'failed', 'cancelled')),
  constraint chk_tf_work_item_version check (version >= 1)
);
create index idx_tf_work_item_run_state on tb_tf_work_item (run_state, id);
create index idx_tf_work_item_source on tb_tf_work_item (source_kind, source_external_id);

comment on table tb_tf_work_item is '工作项';
comment on column tb_tf_work_item.id is '自增主键，仅库内关联';
comment on column tb_tf_work_item.uid is '对外标识（work-item@1 的 id）';
comment on column tb_tf_work_item.title is '标题';
comment on column tb_tf_work_item.type is '类型：requirement/bug/task';
comment on column tb_tf_work_item.run_state is '运行状态';
comment on column tb_tf_work_item.stage is '阶段';
comment on column tb_tf_work_item.source_kind is '来源类型：pm/lark/manual';
comment on column tb_tf_work_item.source_external_id is '来源外部编号，用于去重';
comment on column tb_tf_work_item.task_number is '业务编号，用于目录与分支名';
comment on column tb_tf_work_item.document is 'work-item@1 文档中除本地列以外的部分';
comment on column tb_tf_work_item.version is '乐观锁版本';
comment on column tb_tf_work_item.created_at is '创建时间';
comment on column tb_tf_work_item.updated_at is '更新时间';

create table tb_tf_execution (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  attempt_no integer not null,
  stage text not null,
  status text not null default 'pending',
  session_id text,
  turn integer,
  report jsonb,
  started_at timestamptz,
  ended_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_execution_uid unique (uid),
  constraint uniq_tf_execution_attempt unique (work_item_id, attempt_no),
  constraint chk_tf_execution_status check (status in ('pending', 'running', 'stopping', 'succeeded', 'failed', 'cancelled', 'superseded'))
);
create unique index uniq_tf_execution_active on tb_tf_execution (work_item_id) where status in ('pending', 'running', 'stopping');

comment on table tb_tf_execution is '执行尝试';
comment on column tb_tf_execution.id is '自增主键';
comment on column tb_tf_execution.uid is '对外尝试标识';
comment on column tb_tf_execution.work_item_id is '所属工作项';
comment on column tb_tf_execution.attempt_no is '工作项内尝试序号，从 1 开始';
comment on column tb_tf_execution.stage is '发起时的阶段';
comment on column tb_tf_execution.status is '尝试状态；每个工作项最多一个活动尝试';
comment on column tb_tf_execution.session_id is 'DSH 会话 ID';
comment on column tb_tf_execution.turn is '会话回合序号';
comment on column tb_tf_execution.report is '尝试上报的结构化报告';
comment on column tb_tf_execution.started_at is '开始时间';
comment on column tb_tf_execution.ended_at is '结束时间';
comment on column tb_tf_execution.created_at is '创建时间';
comment on column tb_tf_execution.updated_at is '更新时间';

create table tb_tf_intent (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  execution_id bigint references tb_tf_execution (id),
  parent_id bigint references tb_tf_intent (id),
  kind text not null,
  idempotency_key text,
  request_hash text not null,
  payload jsonb not null default '{}'::jsonb,
  status text not null default 'pending',
  result jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_intent_uid unique (uid),
  constraint uniq_tf_intent_idempotency_key unique (idempotency_key),
  constraint chk_tf_intent_status check (status in ('pending', 'sent', 'confirmed', 'unknown', 'failed', 'cancelled'))
);
create unique index uniq_tf_intent_execution_kind on tb_tf_intent (execution_id, kind) where execution_id is not null;
create index idx_tf_intent_unsettled on tb_tf_intent (status, id) where status in ('pending', 'sent', 'unknown');
create index idx_tf_intent_work_item on tb_tf_intent (work_item_id, id);

comment on table tb_tf_intent is '副作用意图：先落库再执行，重启后按状态核对';
comment on column tb_tf_intent.id is '自增主键';
comment on column tb_tf_intent.uid is '对外意图 ID';
comment on column tb_tf_intent.work_item_id is '所属工作项';
comment on column tb_tf_intent.execution_id is '关联执行尝试';
comment on column tb_tf_intent.parent_id is '派生自的上级意图（如 run 派生的会话创建与发送）';
comment on column tb_tf_intent.kind is '动作：run/session.create/session.send 等';
comment on column tb_tf_intent.idempotency_key is '调用方 Idempotency-Key，派生意图为空';
comment on column tb_tf_intent.request_hash is '规范化请求参数的 sha256，同键不同参数据此拒绝';
comment on column tb_tf_intent.payload is '执行所需参数';
comment on column tb_tf_intent.status is '状态：pending/sent/confirmed/unknown/failed/cancelled';
comment on column tb_tf_intent.result is '回执或读回结果';
comment on column tb_tf_intent.created_at is '创建时间';
comment on column tb_tf_intent.updated_at is '更新时间';

create table tb_tf_event (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  kind text not null,
  actor text not null default 'local',
  item_version integer not null,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  constraint uniq_tf_event_uid unique (uid)
);
create index idx_tf_event_work_item on tb_tf_event (work_item_id, id);

comment on table tb_tf_event is '追加审计事件';
comment on column tb_tf_event.id is '自增主键，兼作事件序号';
comment on column tb_tf_event.uid is '对外事件 ID';
comment on column tb_tf_event.work_item_id is '所属工作项';
comment on column tb_tf_event.kind is '事件类型：item.created/item.edited/run.requested 等';
comment on column tb_tf_event.actor is '审计主体，本机为 local';
comment on column tb_tf_event.item_version is '事件发生后的工作项版本';
comment on column tb_tf_event.payload is '事件内容';
comment on column tb_tf_event.created_at is '发生时间';

-- T07 · 验证、变更集、逐仓交付意图与通知发件箱

alter table tb_tf_flow add column host_stage text;
comment on column tb_tf_flow.host_stage is '待宿主执行的阶段（verify/deliver），执行完成或受阻后置空';

create table tb_tf_attribution (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  repo text not null,
  foreign_files jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  constraint uniq_tf_attribution_repo unique (work_item_id, repo)
);

comment on table tb_tf_attribution is '改动归属基线：首次进入实施时各仓已有的未提交/未跟踪文件，交付时不计入本任务';
comment on column tb_tf_attribution.id is '自增主键';
comment on column tb_tf_attribution.work_item_id is '所属工作项';
comment on column tb_tf_attribution.repo is '仓库目录名';
comment on column tb_tf_attribution.foreign_files is '路径到内容摘要（删除为 null）的映射';
comment on column tb_tf_attribution.created_at is '记录时间';

create table tb_tf_verify_run (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  spec_version integer not null,
  round integer not null,
  status text not null default 'running',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_verify_run_uid unique (uid),
  constraint uniq_tf_verify_run_round unique (work_item_id, spec_version, round),
  constraint chk_tf_verify_run_status check (status in ('running', 'passed', 'failed'))
);

comment on table tb_tf_verify_run is '验证轮次，按规格版本计数，用于返工上限';
comment on column tb_tf_verify_run.id is '自增主键';
comment on column tb_tf_verify_run.uid is '对外标识';
comment on column tb_tf_verify_run.work_item_id is '所属工作项';
comment on column tb_tf_verify_run.spec_version is '验证时的规格版本';
comment on column tb_tf_verify_run.round is '本规格版本内的轮次，从 1 开始';
comment on column tb_tf_verify_run.status is '状态：running/passed/failed';
comment on column tb_tf_verify_run.created_at is '创建时间';
comment on column tb_tf_verify_run.updated_at is '更新时间';

create table tb_tf_verification (
  id bigint generated always as identity primary key,
  run_id bigint not null references tb_tf_verify_run (id),
  work_item_id bigint not null references tb_tf_work_item (id),
  repo text not null,
  command text not null,
  exit_code integer,
  timed_out boolean not null default false,
  head_sha text,
  tree_digest text,
  log_path text,
  log_bytes bigint,
  log_sha256 text,
  output_tail text not null default '',
  started_at timestamptz not null,
  ended_at timestamptz not null
);
create index idx_tf_verification_run on tb_tf_verification (run_id, id);

comment on table tb_tf_verification is '逐仓检查命令记录';
comment on column tb_tf_verification.id is '自增主键';
comment on column tb_tf_verification.run_id is '所属验证轮次';
comment on column tb_tf_verification.work_item_id is '所属工作项';
comment on column tb_tf_verification.repo is '仓库目录名';
comment on column tb_tf_verification.command is '实际执行的检查命令';
comment on column tb_tf_verification.exit_code is '退出码，未启动或被杀为空';
comment on column tb_tf_verification.timed_out is '是否超时被杀';
comment on column tb_tf_verification.head_sha is '验证时 HEAD 完整 SHA';
comment on column tb_tf_verification.tree_digest is '验证时归属本任务的工作树摘要（git tree SHA）';
comment on column tb_tf_verification.log_path is '完整输出日志路径';
comment on column tb_tf_verification.log_bytes is '日志字节数';
comment on column tb_tf_verification.log_sha256 is '日志 sha256';
comment on column tb_tf_verification.output_tail is '输出末尾（最多 2KB）';
comment on column tb_tf_verification.started_at is '开始时间';
comment on column tb_tf_verification.ended_at is '结束时间';

create table tb_tf_change_set (
  id bigint generated always as identity primary key,
  run_id bigint not null references tb_tf_verify_run (id),
  work_item_id bigint not null references tb_tf_work_item (id),
  repo text not null,
  base_sha text,
  head_sha text not null,
  tree_digest text not null,
  files jsonb not null default '[]'::jsonb,
  excluded jsonb not null default '[]'::jsonb,
  created_at timestamptz not null default now(),
  constraint uniq_tf_change_set_repo unique (run_id, repo)
);

comment on table tb_tf_change_set is '逐仓变更集（相对基线），随验证轮次留存';
comment on column tb_tf_change_set.id is '自增主键';
comment on column tb_tf_change_set.run_id is '所属验证轮次';
comment on column tb_tf_change_set.work_item_id is '所属工作项';
comment on column tb_tf_change_set.repo is '仓库目录名';
comment on column tb_tf_change_set.base_sha is '基线完整 SHA';
comment on column tb_tf_change_set.head_sha is '验证时 HEAD';
comment on column tb_tf_change_set.tree_digest is '归属本任务的工作树摘要';
comment on column tb_tf_change_set.files is '文件统计：路径、增删行数、状态';
comment on column tb_tf_change_set.excluded is '未归属本任务而排除的文件及原因';
comment on column tb_tf_change_set.created_at is '创建时间';

create table tb_tf_delivery (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  action text not null,
  target text not null,
  version integer not null,
  status text not null default 'pending',
  attempts integer not null default 0,
  receipt jsonb,
  error jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_delivery_uid unique (uid),
  constraint uniq_tf_delivery_target unique (work_item_id, action, target, version),
  constraint chk_tf_delivery_status check (status in ('pending', 'succeeded', 'failed', 'unknown', 'skipped'))
);

comment on table tb_tf_delivery is '逐仓/目标交付，执行前写入兼作副作用意图';
comment on column tb_tf_delivery.id is '自增主键';
comment on column tb_tf_delivery.uid is '对外标识，写入提交尾注用于核对';
comment on column tb_tf_delivery.work_item_id is '所属工作项';
comment on column tb_tf_delivery.action is '动作：localCommit 等';
comment on column tb_tf_delivery.target is '目标：仓库目录名';
comment on column tb_tf_delivery.version is '规格版本';
comment on column tb_tf_delivery.status is '状态：pending（已发出未结算）/succeeded/failed/unknown（待核对）/skipped';
comment on column tb_tf_delivery.attempts is '已执行次数';
comment on column tb_tf_delivery.receipt is '回执：提交 SHA、分支、文件、跳过原因';
comment on column tb_tf_delivery.error is '失败或未知原因';
comment on column tb_tf_delivery.created_at is '创建时间';
comment on column tb_tf_delivery.updated_at is '更新时间';

create table tb_tf_outbox (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  dedupe_key text not null,
  channel text not null default 'feishu',
  sender text not null,
  receiver text,
  body text not null,
  status text not null default 'pending',
  attempts integer not null default 0,
  last_error text,
  sent_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_outbox_uid unique (uid),
  constraint uniq_tf_outbox_dedupe unique (dedupe_key),
  constraint chk_tf_outbox_status check (status in ('pending', 'sent', 'failed', 'skipped'))
);
create index idx_tf_outbox_pending on tb_tf_outbox (status, id) where status = 'pending';

comment on table tb_tf_outbox is '通知发件箱：飞书文本，固定发送身份、接收方与消息 UUID';
comment on column tb_tf_outbox.id is '自增主键';
comment on column tb_tf_outbox.uid is '消息 UUID，作为发送幂等键';
comment on column tb_tf_outbox.work_item_id is '所属工作项';
comment on column tb_tf_outbox.dedupe_key is '去重键：工作项+用途+规格版本';
comment on column tb_tf_outbox.channel is '渠道：feishu';
comment on column tb_tf_outbox.sender is '发送身份';
comment on column tb_tf_outbox.receiver is '接收方 open_id 或 chat_id，未配置为空';
comment on column tb_tf_outbox.body is '文本内容';
comment on column tb_tf_outbox.status is '状态：pending/sent/failed/skipped';
comment on column tb_tf_outbox.attempts is '已尝试次数';
comment on column tb_tf_outbox.last_error is '最近一次失败原因';
comment on column tb_tf_outbox.sent_at is '发送成功时间';
comment on column tb_tf_outbox.created_at is '创建时间';
comment on column tb_tf_outbox.updated_at is '更新时间';

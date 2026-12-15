-- T05 · 来源实例与首次发现收据

create table tb_tf_source (
  id bigint generated always as identity primary key,
  uid uuid not null,
  kind text not null,
  name text not null,
  config jsonb not null default '{}'::jsonb,
  cursor jsonb,
  state text not null default 'idle',
  state_detail jsonb,
  lease_token uuid,
  lease_until timestamptz,
  last_run_at timestamptz,
  last_success_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_source_uid unique (uid),
  constraint uniq_tf_source_kind_name unique (kind, name),
  constraint chk_tf_source_kind check (kind in ('pm', 'lark')),
  constraint chk_tf_source_state check (state in ('idle', 'running', 'auth_required', 'failed'))
);

comment on table tb_tf_source is '来源实例：按账号与范围配置，同时只领取一批';
comment on column tb_tf_source.id is '自增主键';
comment on column tb_tf_source.uid is '对外来源实例 ID';
comment on column tb_tf_source.kind is '来源类型：pm/lark';
comment on column tb_tf_source.name is '实例名，同类型内唯一';
comment on column tb_tf_source.config is '实例配置（排期窗口、全量对账间隔等），不进入命令行以外的路径或授权判断';
comment on column tb_tf_source.cursor is '最近一次整批成功后的游标';
comment on column tb_tf_source.state is '状态：idle/running/auth_required（等待本人登录）/failed';
comment on column tb_tf_source.state_detail is '最近一次失败的错误码与说明';
comment on column tb_tf_source.lease_token is '当前批次领取令牌';
comment on column tb_tf_source.lease_until is '领取到期时间，过期视为宿主中断可重新领取';
comment on column tb_tf_source.last_run_at is '最近一次领取时间';
comment on column tb_tf_source.last_success_at is '最近一次整批提交时间';
comment on column tb_tf_source.created_at is '创建时间';
comment on column tb_tf_source.updated_at is '更新时间';

create table tb_tf_source_receipt (
  id bigint generated always as identity primary key,
  source_id bigint not null references tb_tf_source (id),
  external_id text not null,
  work_item_id bigint references tb_tf_work_item (id) on delete set null,
  content_hash text,
  first_seen_at timestamptz not null default now(),
  constraint uniq_tf_source_receipt_external unique (source_id, external_id)
);
create index idx_tf_source_receipt_work_item on tb_tf_source_receipt (work_item_id);

comment on table tb_tf_source_receipt is '首次发现收据：存在即不再建卡，删卡后保留';
comment on column tb_tf_source_receipt.id is '自增主键';
comment on column tb_tf_source_receipt.source_id is '来源实例';
comment on column tb_tf_source_receipt.external_id is '来源外部编号（PM-数字 / 飞书任务 GUID）';
comment on column tb_tf_source_receipt.work_item_id is '首次发现时创建的工作项，删卡后为空';
comment on column tb_tf_source_receipt.content_hash is '首次发现时的内容摘要';
comment on column tb_tf_source_receipt.first_seen_at is '首次发现时间';

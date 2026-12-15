-- T03 · 普通卡：执行设置、排程、全局设置；执行尝试补触发、用量与等待原因

create table tb_tf_plain_config (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  workspace_path text,
  agent_preset text,
  permission text,
  permission_confirmed text,
  model text,
  reasoning_effort text,
  reuse_session boolean not null default true,
  session_id text,
  attachments jsonb not null default '[]'::jsonb,
  turn_timeout_sec integer not null default 1800,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_plain_config_item unique (work_item_id),
  constraint chk_tf_plain_config_timeout check (turn_timeout_sec between 30 and 86400)
);

comment on table tb_tf_plain_config is '普通卡执行设置';
comment on column tb_tf_plain_config.id is '自增主键';
comment on column tb_tf_plain_config.work_item_id is '所属工作项';
comment on column tb_tf_plain_config.workspace_path is '执行工作区绝对路径';
comment on column tb_tf_plain_config.agent_preset is 'DSH Agent 预设，空为跟随工作区';
comment on column tb_tf_plain_config.permission is 'DSH 权限预设，空为会话默认';
comment on column tb_tf_plain_config.permission_confirmed is '本人已确认的高于基线的权限值；与 permission 不同即未确认';
comment on column tb_tf_plain_config.model is '模型 provider/model，空为跟随预设';
comment on column tb_tf_plain_config.reasoning_effort is '思考档位，空为模型默认';
comment on column tb_tf_plain_config.reuse_session is '是否在同一会话续跑';
comment on column tb_tf_plain_config.session_id is '最近一次执行的 DSH 会话 ID';
comment on column tb_tf_plain_config.attachments is 'DSH 附件存储返回的引用列表';
comment on column tb_tf_plain_config.turn_timeout_sec is '单回合超时秒数，超时取消回合';
comment on column tb_tf_plain_config.created_at is '创建时间';
comment on column tb_tf_plain_config.updated_at is '更新时间';

create table tb_tf_schedule (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  kind text not null,
  run_at timestamptz,
  cron text,
  timezone text not null default 'Asia/Shanghai',
  max_runs integer,
  fired_count integer not null default 0,
  next_run_at timestamptz,
  last_fired_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_schedule_item unique (work_item_id),
  constraint chk_tf_schedule_kind check (kind in ('once', 'cron')),
  constraint chk_tf_schedule_max_runs check (max_runs is null or max_runs >= 1)
);
create index idx_tf_schedule_due on tb_tf_schedule (next_run_at) where next_run_at is not null;

comment on table tb_tf_schedule is '普通卡排程';
comment on column tb_tf_schedule.id is '自增主键';
comment on column tb_tf_schedule.work_item_id is '所属工作项';
comment on column tb_tf_schedule.kind is '类型：once/cron';
comment on column tb_tf_schedule.run_at is '单次运行的绝对时间';
comment on column tb_tf_schedule.cron is '五段 cron 表达式，按 timezone 解释';
comment on column tb_tf_schedule.timezone is 'IANA 时区';
comment on column tb_tf_schedule.max_runs is '次数上限，空为不限';
comment on column tb_tf_schedule.fired_count is '已触发次数（含因预算或错过而跳过之外的实际运行）';
comment on column tb_tf_schedule.next_run_at is '下次到点时间，空为已结束';
comment on column tb_tf_schedule.last_fired_at is '最近一次触发的到点时间';
comment on column tb_tf_schedule.created_at is '创建时间';
comment on column tb_tf_schedule.updated_at is '更新时间';

create table tb_tf_setting (
  id bigint generated always as identity primary key,
  name text not null,
  value jsonb not null,
  updated_at timestamptz not null default now(),
  constraint uniq_tf_setting_name unique (name)
);

comment on table tb_tf_setting is '全局设置（时区、每日 token 预算、并发上限、权限基线、暂停）';
comment on column tb_tf_setting.id is '自增主键';
comment on column tb_tf_setting.name is '设置名';
comment on column tb_tf_setting.value is '设置值';
comment on column tb_tf_setting.updated_at is '更新时间';

alter table tb_tf_execution add column trigger_kind text not null default 'manual';
alter table tb_tf_execution add column due_at timestamptz;
alter table tb_tf_execution add column tokens bigint not null default 0;
alter table tb_tf_execution add column waiting text;
alter table tb_tf_execution add constraint chk_tf_execution_trigger check (trigger_kind in ('manual', 'schedule', 'continue'));
create unique index uniq_tf_execution_due on tb_tf_execution (work_item_id, due_at) where due_at is not null;
create index idx_tf_execution_started on tb_tf_execution (started_at) where started_at is not null;

comment on column tb_tf_execution.trigger_kind is '触发方式：manual/schedule/continue';
comment on column tb_tf_execution.due_at is '排程触发的到点时间，同一到点只建一次尝试';
comment on column tb_tf_execution.tokens is '本尝试消耗的 token 总数，用于每日预算';
comment on column tb_tf_execution.waiting is '运行中等待的原因，如 approval';

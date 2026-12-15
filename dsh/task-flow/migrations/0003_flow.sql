-- T04 · 类型策略、结构化规格与拆解、人工介入、模型上报

create table tb_tf_type_policy (
  id bigint generated always as identity primary key,
  policy_type text not null,
  config jsonb not null default '{}'::jsonb,
  version integer not null default 1,
  updated_at timestamptz not null default now(),
  constraint uniq_tf_type_policy_type unique (policy_type),
  constraint chk_tf_type_policy_type check (policy_type in ('plain', 'requirement', 'bug', 'troubleshoot', 'general'))
);

comment on table tb_tf_type_policy is '类型级策略覆盖（未登记的键取代码默认值）';
comment on column tb_tf_type_policy.id is '自增主键';
comment on column tb_tf_type_policy.policy_type is '类型：plain/requirement/bug/troubleshoot/general';
comment on column tb_tf_type_policy.config is '策略覆盖：planApproval 与各交付动作的 off/approval/auto';
comment on column tb_tf_type_policy.version is '配置版本，每次修改加一';
comment on column tb_tf_type_policy.updated_at is '更新时间';

create table tb_tf_flow (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  policy_type text not null,
  policy jsonb not null default '{}'::jsonb,
  spec_version integer not null default 0,
  approved_spec_version integer,
  block_reason text,
  start_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_flow_item unique (work_item_id),
  constraint chk_tf_flow_policy_type check (policy_type in ('requirement', 'bug', 'troubleshoot', 'general'))
);
create index idx_tf_flow_start on tb_tf_flow (start_at) where start_at is not null;

comment on table tb_tf_flow is '流程卡：类型、任务级策略覆盖与当前规格版本';
comment on column tb_tf_flow.id is '自增主键';
comment on column tb_tf_flow.work_item_id is '所属工作项';
comment on column tb_tf_flow.policy_type is '流程类型：requirement/bug/troubleshoot/general';
comment on column tb_tf_flow.policy is '任务级策略覆盖，优先于类型配置';
comment on column tb_tf_flow.spec_version is '当前规格版本，0 为尚无规格';
comment on column tb_tf_flow.approved_spec_version is '最近获批的规格版本';
comment on column tb_tf_flow.block_reason is '受阻或待处理原因';
comment on column tb_tf_flow.start_at is '计划开始时间，到点后自动启动首个阶段；启动后置空';
comment on column tb_tf_flow.created_at is '创建时间';
comment on column tb_tf_flow.updated_at is '更新时间';

create table tb_tf_spec (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  version integer not null,
  status text not null default 'proposed',
  one_liner text not null,
  overview text not null default '',
  author text not null,
  execution_id bigint references tb_tf_execution (id),
  review_comment text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_spec_version unique (work_item_id, version),
  constraint chk_tf_spec_status check (status in ('proposed', 'approved', 'rejected', 'superseded')),
  constraint chk_tf_spec_author check (author in ('model', 'local'))
);

comment on table tb_tf_spec is '规格版本，按 (工作项, 版本) 留存';
comment on column tb_tf_spec.id is '自增主键';
comment on column tb_tf_spec.work_item_id is '所属工作项';
comment on column tb_tf_spec.version is '规格版本，从 1 开始';
comment on column tb_tf_spec.status is '状态：proposed/approved/rejected/superseded';
comment on column tb_tf_spec.one_liner is '一句话结论';
comment on column tb_tf_spec.overview is '概述';
comment on column tb_tf_spec.author is '作者：model/local';
comment on column tb_tf_spec.execution_id is '上报该版本的执行尝试，本人编辑为空';
comment on column tb_tf_spec.review_comment is '审批意见';
comment on column tb_tf_spec.created_at is '创建时间';
comment on column tb_tf_spec.updated_at is '更新时间';

create table tb_tf_breakdown (
  id bigint generated always as identity primary key,
  work_item_id bigint not null references tb_tf_work_item (id),
  spec_version integer not null,
  item_key text not null,
  item_order integer not null,
  depends_on jsonb not null default '[]'::jsonb,
  repo text,
  content text not null,
  acceptance text,
  status text not null default 'todo',
  constraint uniq_tf_breakdown_key unique (work_item_id, spec_version, item_key)
);

comment on table tb_tf_breakdown is '拆解项，随规格版本留存';
comment on column tb_tf_breakdown.id is '自增主键';
comment on column tb_tf_breakdown.work_item_id is '所属工作项';
comment on column tb_tf_breakdown.spec_version is '所属规格版本';
comment on column tb_tf_breakdown.item_key is '版本内稳定编号';
comment on column tb_tf_breakdown.item_order is '顺序';
comment on column tb_tf_breakdown.depends_on is '依赖的拆解项编号';
comment on column tb_tf_breakdown.repo is '仓库';
comment on column tb_tf_breakdown.content is '内容';
comment on column tb_tf_breakdown.acceptance is '验收标准';
comment on column tb_tf_breakdown.status is '状态';

create table tb_tf_interaction (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  execution_id bigint references tb_tf_execution (id),
  replaces_id bigint references tb_tf_interaction (id),
  kind text not null,
  status text not null default 'open',
  resume_stage text not null,
  question text not null,
  options jsonb not null default '[]'::jsonb,
  action text,
  target text,
  spec_version integer,
  sha text,
  config_version integer,
  answer jsonb,
  expires_at timestamptz,
  decided_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_interaction_uid unique (uid),
  constraint chk_tf_interaction_kind check (kind in ('question', 'decision', 'approval')),
  constraint chk_tf_interaction_status check (status in ('open', 'answered', 'approved', 'rejected', 'expired', 'superseded', 'revoked')),
  constraint chk_tf_interaction_approval check (kind <> 'approval' or (action is not null and target is not null and expires_at is not null))
);
create unique index uniq_tf_interaction_open_approval on tb_tf_interaction (work_item_id, action, target) where kind = 'approval' and status = 'open';
create index idx_tf_interaction_open on tb_tf_interaction (status, created_at) where status = 'open';
create index idx_tf_interaction_work_item on tb_tf_interaction (work_item_id, id);

comment on table tb_tf_interaction is '人工介入：问题、选择与审批';
comment on column tb_tf_interaction.id is '自增主键';
comment on column tb_tf_interaction.uid is '对外标识';
comment on column tb_tf_interaction.work_item_id is '所属工作项';
comment on column tb_tf_interaction.execution_id is '发起请求的执行尝试，宿主生成为空';
comment on column tb_tf_interaction.replaces_id is '因过期或版本变化而被本条取代的旧请求';
comment on column tb_tf_interaction.kind is '类型：question/decision/approval';
comment on column tb_tf_interaction.status is '状态：open/answered/approved/rejected/expired/superseded/revoked';
comment on column tb_tf_interaction.resume_stage is '决定后恢复的阶段';
comment on column tb_tf_interaction.question is '问题或审批说明';
comment on column tb_tf_interaction.options is 'decision 的候选项（id、标签、依据）';
comment on column tb_tf_interaction.action is '审批动作：plan/localCommit/push 等';
comment on column tb_tf_interaction.target is '审批目标：spec 或仓库/分支';
comment on column tb_tf_interaction.spec_version is '审批绑定的规格版本';
comment on column tb_tf_interaction.sha is '审批绑定的完整提交 SHA 或镜像摘要';
comment on column tb_tf_interaction.config_version is '请求生成时的类型配置版本';
comment on column tb_tf_interaction.answer is '决定内容';
comment on column tb_tf_interaction.expires_at is '有效期：待批时为请求过期时间，获批后为授权过期时间';
comment on column tb_tf_interaction.decided_at is '决定时间';
comment on column tb_tf_interaction.created_at is '创建时间';
comment on column tb_tf_interaction.updated_at is '更新时间';

create table tb_tf_report (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  execution_id bigint not null references tb_tf_execution (id),
  spec_version integer not null,
  stage text not null,
  turn integer not null,
  kind text not null,
  payload jsonb not null,
  created_at timestamptz not null default now(),
  constraint uniq_tf_report_uid unique (uid),
  constraint chk_tf_report_kind check (kind in ('spec', 'progress', 'result'))
);
create index idx_tf_report_work_item on tb_tf_report (work_item_id, id);

comment on table tb_tf_report is '模型上报，绑定工作项、尝试、阶段与回合';
comment on column tb_tf_report.id is '自增主键';
comment on column tb_tf_report.uid is '对外标识';
comment on column tb_tf_report.work_item_id is '所属工作项';
comment on column tb_tf_report.execution_id is '上报的执行尝试';
comment on column tb_tf_report.spec_version is '上报时的规格版本';
comment on column tb_tf_report.stage is '上报时的阶段';
comment on column tb_tf_report.turn is '上报时的会话回合';
comment on column tb_tf_report.kind is '类型：spec/progress/result';
comment on column tb_tf_report.payload is '上报内容';
comment on column tb_tf_report.created_at is '上报时间';

alter table tb_tf_execution drop constraint chk_tf_execution_trigger;
alter table tb_tf_execution add constraint chk_tf_execution_trigger check (trigger_kind in ('manual', 'schedule', 'continue', 'stage', 'resume'));
comment on column tb_tf_execution.trigger_kind is '触发方式：manual/schedule/continue/stage（阶段推进）/resume（人工决定后恢复）';

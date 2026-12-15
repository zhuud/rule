-- T06 · 独立工作区：任务级目录与 DSH 绑定、逐仓检出

create table tb_tf_workspace (
  id bigint generated always as identity primary key,
  uid uuid not null,
  work_item_id bigint not null references tb_tf_work_item (id),
  task_number text not null,
  branch text not null,
  real_path text not null,
  state text not null default 'preparing',
  state_detail jsonb,
  dsh_workspace_id text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_workspace_uid unique (uid),
  constraint uniq_tf_workspace_item unique (work_item_id),
  constraint uniq_tf_workspace_real_path unique (real_path),
  constraint chk_tf_workspace_state check (state in ('preparing', 'ready', 'needs_input', 'blocked', 'failed'))
);

comment on table tb_tf_workspace is '独立工作区：单一任务所有，目录为 <根>/@project/<业务编号>';
comment on column tb_tf_workspace.id is '自增主键';
comment on column tb_tf_workspace.uid is '对外工作区 ID';
comment on column tb_tf_workspace.work_item_id is '所属工作项';
comment on column tb_tf_workspace.task_number is '业务编号（需求编号或缺陷编号）';
comment on column tb_tf_workspace.branch is '本任务分支：feature-<需求编号> / fix-<缺陷编号>';
comment on column tb_tf_workspace.real_path is '解析符号链接后的任务目录绝对路径';
comment on column tb_tf_workspace.state is '状态：preparing/ready/needs_input（待补充）/blocked/failed';
comment on column tb_tf_workspace.state_detail is '最近一次准备的待补充原因或错误';
comment on column tb_tf_workspace.dsh_workspace_id is 'DSH 工作区 ID，绑定前为空';
comment on column tb_tf_workspace.created_at is '创建时间';
comment on column tb_tf_workspace.updated_at is '更新时间';

create table tb_tf_workspace_repo (
  id bigint generated always as identity primary key,
  workspace_id bigint not null references tb_tf_workspace (id),
  repo text not null,
  project_id bigint,
  project_path text not null,
  real_path text not null,
  baseline text not null,
  base_sha text,
  branch text not null,
  head_sha text,
  evidence jsonb,
  state text not null default 'pending',
  state_detail jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uniq_tf_workspace_repo_name unique (workspace_id, repo),
  constraint uniq_tf_workspace_repo_real_path unique (real_path),
  constraint chk_tf_workspace_repo_state check (state in ('pending', 'ready', 'needs_input', 'failed'))
);
create index idx_tf_workspace_repo_project on tb_tf_workspace_repo (project_path);

comment on table tb_tf_workspace_repo is '工作区逐仓检出';
comment on column tb_tf_workspace_repo.id is '自增主键';
comment on column tb_tf_workspace_repo.workspace_id is '所属工作区';
comment on column tb_tf_workspace_repo.repo is '仓库目录名（项目路径末段）';
comment on column tb_tf_workspace_repo.project_id is 'GitLab 项目 ID，经 repo-resolve 核验';
comment on column tb_tf_workspace_repo.project_path is 'GitLab 项目路径';
comment on column tb_tf_workspace_repo.real_path is '解析符号链接后的检出目录绝对路径';
comment on column tb_tf_workspace_repo.baseline is '显式基线（origin 分支或标签），默认 master';
comment on column tb_tf_workspace_repo.base_sha is '建分支时基线的完整 SHA';
comment on column tb_tf_workspace_repo.branch is '检出分支';
comment on column tb_tf_workspace_repo.head_sha is '准备完成时的 HEAD';
comment on column tb_tf_workspace_repo.evidence is '发现依据（分析目录、命中的分支或提交）或受信映射来源';
comment on column tb_tf_workspace_repo.state is '状态：pending/ready/needs_input/failed';
comment on column tb_tf_workspace_repo.state_detail is '待补充原因或错误';
comment on column tb_tf_workspace_repo.created_at is '创建时间';
comment on column tb_tf_workspace_repo.updated_at is '更新时间';

alter table tb_tf_work_item add column archived_at timestamptz;
create index idx_tf_work_item_archived on tb_tf_work_item (archived_at, id);
alter table tb_tf_workspace drop constraint chk_tf_workspace_state;
alter table tb_tf_workspace add constraint chk_tf_workspace_state check (state in ('preparing', 'ready', 'needs_input', 'blocked', 'failed', 'removed'));

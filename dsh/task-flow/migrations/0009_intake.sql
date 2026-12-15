-- 来源卡片分诊：流程类型 intake（只有 triage 一步），阶段产出 triage

alter table tb_tf_flow drop constraint chk_tf_flow_policy_type;
alter table tb_tf_flow add constraint chk_tf_flow_policy_type check (policy_type in ('requirement', 'bug', 'troubleshoot', 'general', 'intake'));
comment on column tb_tf_flow.policy_type is '流程类型：requirement/bug/troubleshoot/general/intake（来源卡片分诊，确认后转为其他类型）';

alter table tb_tf_report drop constraint chk_tf_report_kind;
alter table tb_tf_report add constraint chk_tf_report_kind check (kind in ('spec', 'progress', 'result', 'triage'));
comment on column tb_tf_report.kind is '类型：spec/progress/result/triage（分诊结论）';

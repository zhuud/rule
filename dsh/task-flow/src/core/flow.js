import { randomUUID } from 'node:crypto';
import {
  ACTIVE_RUN_STATES, assertIdempotencyKey, assertUid, createItemTx, insertEvent, ITEM_COLUMNS, LedgerError, lockItem, lockItemAnyVersion,
  requestRunTx, toWorkItem, transaction,
} from './ledger.js';
import { getSettings, loadPlainRow, normalizePlain, writePlain } from './plain.js';
import { dirtyFiles } from '../delivery/repo.js';

export const FLOW_TYPES = ['requirement', 'bug', 'troubleshoot', 'general'];
export const DELIVERY_ACTIONS = ['localCommit', 'push', 'mr', 'build', 'testDeploy', 'partition'];
export const ACTION_MODES = ['off', 'approval', 'auto'];
// §4.5：执行会话不隔离，推送与 Wharf 交付保持关闭；MR/分区属 P2
export const CAPABILITIES = { localCommit: true, push: false, mr: false, build: false, testDeploy: false, partition: false };
export const APPROVAL_TTL_MS = 24 * 3600 * 1000;
const OPEN_INPUT = new Set(['needs_input', 'awaiting_approval']);

export const STAGES = {
  run: { kind: 'model' },
  discover: { kind: 'host', optional: true },
  prepare: { kind: 'host' },
  analyze: { kind: 'model', produces: 'spec', guide: '分析需求，用 task_flow_report(kind=spec) 上报规格与拆解；缺事实时用 task_flow_ask 提问，不要猜测。' },
  diagnose: { kind: 'model', produces: 'spec', guide: '复现并定位根因，用 task_flow_report(kind=spec) 上报修复方案；缺事实时用 task_flow_ask 提问。' },
  implement: { kind: 'model', guide: '按已批准的规格实施，用 task_flow_report(kind=progress) 记录进度；需要交付动作时用 task_flow_request_delivery。' },
  fix: { kind: 'model', guide: '按修复方案修改，用 task_flow_report(kind=progress) 记录进度。' },
  investigate: { kind: 'model', produces: 'result', guide: '只读取证，不改代码；用 task_flow_report(kind=result) 上报诊断报告（现象、证据、根因、建议）。' },
  verify: { kind: 'host' },
  deliver: { kind: 'host' },
  result: { kind: 'terminal' },
  report: { kind: 'terminal' },
  triage: {
    kind: 'model',
    produces: 'triage',
    guide: '分诊，不动手处理。描述里的「来源上下文」是自动取回的飞书原消息、群聊前后文与话题；不够时可用 lark-cli（--as user，只读）补读原消息、话题、文档或图片。'
      + '把它整理成一个完整的问题，用 task_flow_report(kind=triage) 上报：oneLiner 为一句话问题；overview 写清提出人与时间、现象（含截图要点）、已知信息与他人已排查的结论（注明出处，未核实的标注）、期望结果、需要我决定或回复的事项；'
      + 'suggestedType 从 bug/requirement/troubleshoot/general 中选一个，reason 说明依据。只有上下文里确实查不到、又会改变处理方式的事实，才用 task_flow_ask 提问。',
  },
};

export const INTAKE_TYPE = 'intake';
const TYPE_NAMES = { requirement: '需求', bug: '缺陷', troubleshoot: '排查', general: '通用' };

const deliveryDefaults = (mode) => Object.fromEntries(DELIVERY_ACTIONS.map((action) => [action, mode]));
export const TYPE_POLICIES = {
  plain: { itemType: 'task', steps: ['run'], start: 'form', planApproval: false, actions: deliveryDefaults('off') },
  requirement: { itemType: 'requirement', steps: ['discover', 'prepare', 'analyze', 'implement', 'verify', 'deliver', 'result'], start: 'scheduled', planApproval: true, actions: { ...deliveryDefaults('approval'), localCommit: 'auto' } },
  bug: { itemType: 'bug', steps: ['discover', 'prepare', 'diagnose', 'fix', 'verify', 'deliver', 'result'], start: 'immediate', planApproval: false, actions: { ...deliveryDefaults('approval'), localCommit: 'auto' } },
  troubleshoot: { itemType: 'task', steps: ['investigate', 'report'], start: 'immediate', planApproval: false, actions: deliveryDefaults('off') },
  general: { itemType: 'task', steps: ['analyze', 'implement', 'result'], start: 'scheduled', planApproval: true, actions: { ...deliveryDefaults('off'), localCommit: 'auto' } },
  // 来源拉入的卡片先分诊：整理成完整问题，本人在「待我处理」确认类型后转入对应流程
  intake: { itemType: 'task', steps: ['triage'], start: 'immediate', planApproval: false, actions: deliveryDefaults('off') },
};

export function validatePolicyPatch(patch) {
  if (patch === undefined || patch === null) return {};
  if (typeof patch !== 'object' || Array.isArray(patch)) throw new LedgerError(400, 'policy-invalid');
  const unknown = Object.keys(patch).filter((key) => key !== 'planApproval' && key !== 'actions');
  if (unknown.length > 0) throw new LedgerError(400, 'policy-field-unknown', { fields: unknown });
  if ('planApproval' in patch && typeof patch.planApproval !== 'boolean') throw new LedgerError(400, 'policy-invalid', { field: 'planApproval' });
  if ('actions' in patch) {
    const actions = patch.actions;
    if (!actions || typeof actions !== 'object' || Array.isArray(actions)) throw new LedgerError(400, 'policy-invalid', { field: 'actions' });
    for (const [action, mode] of Object.entries(actions)) {
      if (!DELIVERY_ACTIONS.includes(action) || !ACTION_MODES.includes(mode)) throw new LedgerError(400, 'policy-invalid', { field: 'actions.' + action });
    }
  }
  return patch;
}

const mergePolicy = (base, patch = {}) => ({ planApproval: patch.planApproval ?? base.planApproval, actions: { ...base.actions, ...(patch.actions ?? {}) } });

export function effectivePolicy(type, typeConfig = {}, override = {}) {
  const merged = mergePolicy(mergePolicy(TYPE_POLICIES[type], typeConfig), override);
  const actions = Object.fromEntries(DELIVERY_ACTIONS.map((action) => [action, CAPABILITIES[action] ? merged.actions[action] : 'off']));
  return { planApproval: merged.planApproval, actions };
}

async function loadTypeConfig(db, type) {
  const { rows: [row] } = await db.query('select config, version from tb_tf_type_policy where policy_type = $1', [type]);
  return { config: row?.config ?? {}, version: row?.version ?? 0 };
}

async function policyFor(db, flow) {
  const { config, version } = await loadTypeConfig(db, flow.policy_type);
  return { ...effectivePolicy(flow.policy_type, config, flow.policy), configVersion: version };
}

export async function getTypePolicies(db) {
  const result = {};
  for (const type of Object.keys(TYPE_POLICIES)) {
    if (type === INTAKE_TYPE) continue;
    const { config, version } = await loadTypeConfig(db, type);
    const def = TYPE_POLICIES[type];
    result[type] = { steps: def.steps, start: def.start, configVersion: version, ...effectivePolicy(type, config) };
  }
  return { types: result, capabilities: CAPABILITIES };
}

async function lockFlow(client, workItemId) {
  const { rows: [flow] } = await client.query('select * from tb_tf_flow where work_item_id = $1 for update', [workItemId]);
  return flow;
}

async function itemUidOf(client, workItemId) {
  const { rows: [row] } = await client.query('select uid from tb_tf_work_item where id = $1', [workItemId]);
  return row.uid;
}

async function setItemState(client, workItemId, { runState, stage }, eventKind, payload) {
  const { rows: [row] } = await client.query(
    'update tb_tf_work_item set run_state = coalesce($2, run_state), stage = coalesce($3, stage), version = version + 1, updated_at = now() where id = $1 returning ' + ITEM_COLUMNS,
    [workItemId, runState ?? null, stage ?? null],
  );
  if (eventKind) await insertEvent(client, workItemId, eventKind, row.version, payload ?? {});
  return row;
}

async function setBlock(client, flow, reason) {
  await client.query('update tb_tf_flow set block_reason = $2, updated_at = now() where id = $1', [flow.id, reason]);
}

function stagePrompt(row, policyType, stage, context = []) {
  const lines = ['[task-flow] 类型 ' + policyType + ' · 阶段 ' + stage + ' · 工作项 ' + row.uid, '标题：' + row.title];
  if (row.document.description) lines.push('描述：' + row.document.description);
  if (row.document.prompt) lines.push('要求：' + row.document.prompt);
  if (STAGES[stage]?.guide) lines.push(STAGES[stage].guide);
  if (STAGES[stage]?.kind === 'model') lines.push('沿用已登录、已授权的 Skill，不为已有权限重复提问。需人工补充时只用 task_flow_ask 写入「待我处理」；不要改用会话内 ask_user_question。仍需审批的动作遵从任务策略。');
  if (context.length > 0) lines.push('人工答复：', ...context.map((entry) => '- ' + entry));
  return lines.join('\n');
}

async function decisionContext(client, workItemId, executionId) {
  const { rows } = await client.query(
    "select kind, question, answer, options from tb_tf_interaction where work_item_id = $1 and execution_id is not distinct from $2 and status in ('answered', 'approved', 'rejected') order by id",
    [workItemId, executionId],
  );
  return rows.map((row) => {
    if (row.kind === 'approval') return row.question + ' → ' + (row.answer?.decision === 'approve' ? '批准' : '退回') + (row.answer?.comment ? '：' + row.answer.comment : '');
    if (row.kind === 'decision') return row.question + ' → ' + (row.options.find((option) => option.id === row.answer?.optionId)?.label ?? row.answer?.optionId);
    return row.question + ' → ' + row.answer?.text;
  });
}

async function startModelStage(client, row, flow, stage, idempotencyKey, context) {
  const config = await loadPlainRow(client, row.id);
  return requestRunTx(client, {
    idempotencyKey,
    itemId: row.uid,
    trigger: idempotencyKey.startsWith('resume:') ? 'resume' : 'stage',
    prompt: stagePrompt(row, flow.policy_type, stage, context),
    reuseSessionId: config?.reuse_session ? config.session_id : null,
  });
}

const SETTLED_DELIVERY = new Set(['succeeded', 'skipped']);

// 默认结果：只在选中交付全部成功或有依据跳过时生成
async function defaultResult(client, row, flow) {
  const version = flow.approved_spec_version ?? flow.spec_version;
  const { rows: deliveries } = await client.query('select * from tb_tf_delivery where work_item_id = $1 and version = $2 order by id', [row.id, version]);
  if (deliveries.length === 0 || deliveries.some((d) => !SETTLED_DELIVERY.has(d.status))) return null;
  const { rows: [spec] } = await client.query('select one_liner, overview from tb_tf_spec where work_item_id = $1 and version = $2', [row.id, version]);
  const { rows: [run] } = await client.query("select id, uid, round from tb_tf_verify_run where work_item_id = $1 and spec_version = $2 and status = 'passed' order by round desc limit 1", [row.id, version]);
  const { rows: checks } = run ? await client.query('select repo, command, exit_code, log_path, log_bytes, log_sha256 from tb_tf_verification where run_id = $1 order by id', [run.id]) : { rows: [] };
  const committed = deliveries.filter((d) => d.status === 'succeeded');
  const lines = deliveries.map((d) => d.target + '：' + (d.status === 'succeeded' ? '本地提交 ' + String(d.receipt?.commit ?? '').slice(0, 12) : '跳过（' + (d.receipt?.reason ?? '') + '）'));
  return {
    outputSpec: { id: 'task-flow/default', version: 1 },
    outputProfile: 'default',
    oneLiner: spec?.one_liner ?? row.title,
    overview: [spec?.overview, '验证第 ' + (run?.round ?? 0) + ' 轮通过；' + lines.join('；'), '推送未开启（执行会话未隔离），按人工接管命令自行推送。'].filter(Boolean).join('\n'),
    data: {
      specVersion: version,
      verification: { round: run?.round ?? null, checks: checks.map((c) => ({ repo: c.repo, command: c.command, exitCode: c.exit_code, log: { path: c.log_path, bytes: Number(c.log_bytes), sha256: c.log_sha256 } })) },
      deliveries: deliveries.map((d) => ({ id: d.uid, action: d.action, target: d.target, status: d.status, receipt: d.receipt })),
      takeover: committed.map((d) => d.receipt?.takeover).filter(Boolean),
      capabilities: { push: false, reason: 'execution-session-not-isolated' },
    },
  };
}

async function completeFlow(client, row, flow) {
  let result;
  if (TYPE_POLICIES[flow.policy_type].steps.includes('deliver')) {
    result = await defaultResult(client, row, flow);
    if (!result) return { blocked: 'delivery-incomplete', item: toWorkItem(await blockStage(client, row, flow, 'delivery-incomplete')) };
  } else {
    const { rows: [report] } = await client.query("select payload from tb_tf_report where work_item_id = $1 and kind = 'result' order by id desc limit 1", [row.id]);
    const { rows: [spec] } = await client.query('select one_liner from tb_tf_spec where work_item_id = $1 and version = $2', [row.id, flow.approved_spec_version ?? flow.spec_version]);
    result = report?.payload ?? { outputSpec: { id: 'task-flow/default', version: 1 }, oneLiner: spec?.one_liner ?? row.title };
  }
  await client.query("update tb_tf_work_item set document = document || jsonb_build_object('result', $2::jsonb) where id = $1", [row.id, JSON.stringify(result)]);
  await setBlock(client, flow, null);
  return { completed: true, item: toWorkItem(await setItemState(client, row.id, { runState: 'done' }, 'flow.completed', { stage: row.stage })) };
}

const EDIT_STAGES = new Set(['implement', 'fix']);
export const HOST_STAGES = new Set(['verify', 'deliver']);

// 首次进入实施前记录各仓已有的未提交/未跟踪文件，交付时不归属本任务
async function captureAttributionTx(client, workItemId) {
  const { rows } = await client.query(
    "select r.repo, r.real_path from tb_tf_workspace_repo r join tb_tf_workspace w on w.id = r.workspace_id where w.work_item_id = $1 and r.state = 'ready'"
      + ' and not exists (select 1 from tb_tf_attribution a where a.work_item_id = w.work_item_id and a.repo = r.repo) order by r.repo',
    [workItemId],
  );
  for (const repo of rows) {
    const files = await dirtyFiles({}, repo.real_path).catch(() => null);
    if (files) await client.query('insert into tb_tf_attribution (work_item_id, repo, foreign_files) values ($1, $2, $3) on conflict do nothing', [workItemId, repo.repo, JSON.stringify(files)]);
  }
}

// 进入阶段：宿主阶段在 T06/T07 接入前按规则跳过或挂起；模型阶段生成执行意图
async function enterStage(client, row, flow, stage, idempotencyKey, context = []) {
  const steps = TYPE_POLICIES[flow.policy_type].steps;
  let current = stage;
  for (;;) {
    const def = STAGES[current];
    row = await setItemState(client, row.id, { runState: 'draft', stage: current }, current === row.stage ? null : 'stage.entered', { stage: current });
    if (def.kind === 'model') {
      await setBlock(client, flow, null);
      if (EDIT_STAGES.has(current)) await captureAttributionTx(client, row.id);
      return startModelStage(client, row, flow, current, idempotencyKey, context);
    }
    if (def.kind === 'terminal') return completeFlow(client, row, flow);
    if (HOST_STAGES.has(current)) {
      await client.query('update tb_tf_flow set host_stage = $2, block_reason = null, updated_at = now() where id = $1', [flow.id, current]);
      flow.host_stage = current;
      return { hostStage: current, item: toWorkItem(row) };
    }
    const config = await loadPlainRow(client, row.id);
    const skip = def.optional ? 'optional-stage' : current === 'prepare' && config?.workspace_path ? 'workspace-bound' : null;
    if (!skip) {
      const reason = current === 'prepare' ? 'workspace-required' : 'stage-unavailable';
      await setBlock(client, flow, reason);
      return { blocked: reason, item: toWorkItem(await setItemState(client, row.id, { runState: 'blocked' }, 'flow.blocked', { stage: current, reason })) };
    }
    await insertEvent(client, row.id, 'stage.skipped', row.version, { stage: current, reason: skip });
    current = steps[steps.indexOf(current) + 1];
  }
}

const nextStage = (flow, stage) => {
  const steps = TYPE_POLICIES[flow.policy_type].steps;
  return steps[steps.indexOf(stage) + 1];
};

async function insertInteraction(client, row, fields) {
  const uid = randomUUID();
  const { rows: [created] } = await client.query(
    'insert into tb_tf_interaction (uid, work_item_id, execution_id, replaces_id, kind, resume_stage, question, options, action, target, spec_version, sha, config_version, expires_at)'
      + ' values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) returning *',
    [uid, row.id, fields.executionId ?? null, fields.replacesId ?? null, fields.kind, fields.resumeStage, fields.question, JSON.stringify(fields.options ?? []),
      fields.action ?? null, fields.target ?? null, fields.specVersion ?? null, fields.sha ?? null, fields.configVersion ?? null, fields.expiresAt ?? null],
  );
  await insertEvent(client, row.id, 'interaction.requested', row.version, {
    interactionId: uid, kind: fields.kind, action: fields.action ?? null, target: fields.target ?? null, specVersion: fields.specVersion ?? null, replaces: fields.replaces ?? null,
  });
  return created;
}

export async function createInteractionTx(client, row, fields) {
  return insertInteraction(client, row, fields);
}

export async function createApprovalTx(client, row, flow, { action, target, specVersion, sha, resumeStage, executionId, question, replaces }, now) {
  const policy = await policyFor(client, flow);
  return insertInteraction(client, row, {
    kind: 'approval', action, target, specVersion, sha, resumeStage, executionId, configVersion: policy.configVersion, replacesId: replaces?.id, replaces: replaces?.uid,
    question: question ?? (action === 'plan' ? '批准规格 v' + specVersion + ' 后开始实施' : '批准 ' + action + ' → ' + target),
    expiresAt: new Date(now.getTime() + APPROVAL_TTL_MS),
  });
}

async function closeInteraction(client, row, interaction, status, reason) {
  await client.query('update tb_tf_interaction set status = $2, updated_at = now() where id = $1', [interaction.id, status]);
  await insertEvent(client, row.id, 'interaction.' + status, row.version, { interactionId: interaction.uid, reason });
}

export async function openInteractions(client, workItemId) {
  const { rows } = await client.query("select * from tb_tf_interaction where work_item_id = $1 and status = 'open' order by id", [workItemId]);
  return rows;
}

const waitingState = (open) => (open.some((i) => i.kind !== 'approval') ? 'needs_input' : 'awaiting_approval');

export async function stillApprovable(client, flow, interaction) {
  if (interaction.kind !== 'approval') return { ok: true };
  if (interaction.spec_version !== null && interaction.spec_version !== flow.spec_version) return { ok: false, status: 'superseded', reason: 'spec-version-changed' };
  const policy = await policyFor(client, flow);
  if (interaction.action === 'plan') return policy.planApproval ? { ok: true } : { ok: false, status: 'superseded', reason: 'plan-approval-disabled' };
  if (policy.actions[interaction.action] === 'off') return { ok: false, status: 'revoked', reason: 'authorization-revoked' };
  return { ok: true };
}

async function regenerate(client, row, flow, old, now) {
  return createApprovalTx(client, row, flow, {
    action: old.action, target: old.target, specVersion: old.spec_version, sha: old.sha, resumeStage: old.resume_stage, executionId: old.execution_id,
    question: old.question, replaces: old,
  }, now);
}

// 旧请求失效后，没有其他待决请求时把卡片转为受阻
async function afterInvalidation(client, row, flow, reason) {
  const open = await openInteractions(client, row.id);
  if (open.length > 0) return setItemState(client, row.id, { runState: waitingState(open) });
  if (!OPEN_INPUT.has(row.run_state)) return row;
  await setBlock(client, flow, reason);
  return setItemState(client, row.id, { runState: 'blocked' }, 'flow.blocked', { stage: row.stage, reason });
}

async function expireOne(client, interactionId, now) {
  const { rows: [interaction] } = await client.query("select * from tb_tf_interaction where id = $1 and status = 'open' for update", [interactionId]);
  if (!interaction || !interaction.expires_at || interaction.expires_at > now) return null;
  const row = await lockItemAnyVersion(client, await itemUidOf(client, interaction.work_item_id));
  const flow = await lockFlow(client, row.id);
  await closeInteraction(client, row, interaction, 'expired', 'expired');
  const check = await stillApprovable(client, flow, interaction);
  let replacement = null;
  if (check.ok) replacement = await regenerate(client, row, flow, interaction, now);
  else await afterInvalidation(client, row, flow, check.reason);
  return { interactionId: interaction.uid, replacementId: replacement?.uid ?? null, itemId: row.uid };
}

export async function expireInteractions(pool, now = new Date()) {
  const { rows } = await pool.query("select id from tb_tf_interaction where status = 'open' and expires_at <= $1 order by id limit 100", [now]);
  const results = [];
  for (const { id } of rows) {
    const result = await transaction(pool, (client) => expireOne(client, id, now));
    if (result) results.push(result);
  }
  return results;
}

export async function fireDueFlows(pool, now = new Date()) {
  const { rows } = await pool.query("select f.work_item_id from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id where f.start_at <= $1 and w.run_state = 'draft' and w.archived_at is null order by f.start_at limit 50", [now]);
  const results = [];
  for (const { work_item_id: workItemId } of rows) {
    const outcome = await transaction(pool, async (client) => {
      const row = await lockItemAnyVersion(client, await itemUidOf(client, workItemId));
      const flow = await lockFlow(client, workItemId);
      if (!flow?.start_at || flow.start_at > now || row.run_state !== 'draft') return null;
      await client.query('update tb_tf_flow set start_at = null, updated_at = now() where id = $1', [flow.id]);
      const started = await enterStage(client, row, flow, row.stage, 'start:' + row.uid);
      return { itemId: row.uid, executionId: started.executionId ?? null, blocked: started.blocked ?? null };
    });
    if (outcome) results.push(outcome);
  }
  return results;
}

export async function isFlowItem(db, workItemId) {
  const { rows } = await db.query('select 1 from tb_tf_flow where work_item_id = $1', [workItemId]);
  return rows.length > 0;
}

// 会话结束后核对本阶段产出（plain.settleTx 在同一事务内调用）
export async function settleFlowTx(client, { executionId, executionUid, workItemId, status }) {
  const row = await lockItemAnyVersion(client, await itemUidOf(client, workItemId));
  const flow = await lockFlow(client, workItemId);
  if (status !== 'succeeded') {
    await setBlock(client, flow, 'execution-' + status);
    return setItemState(client, row.id, { runState: status === 'cancelled' ? 'cancelled' : 'failed' });
  }
  const open = await openInteractions(client, row.id);
  if (open.length > 0) return setItemState(client, row.id, { runState: waitingState(open) });
  const def = STAGES[row.stage];
  if (def.produces === 'spec') {
    const { rows: [spec] } = await client.query('select version from tb_tf_spec where execution_id = $1 order by version desc limit 1', [executionId]);
    if (!spec) return blockStage(client, row, flow, 'stage-output-missing');
    const policy = await policyFor(client, flow);
    if (policy.planApproval) {
      await createApprovalTx(client, row, flow, { action: 'plan', target: 'spec', specVersion: spec.version, resumeStage: row.stage, executionId }, new Date());
      return setItemState(client, row.id, { runState: 'awaiting_approval' });
    }
    await approveSpec(client, row, flow, spec.version, null);
  }
  if (def.produces === 'result') {
    const { rows: [report] } = await client.query("select 1 from tb_tf_report where execution_id = $1 and kind = 'result'", [executionId]);
    if (!report) return blockStage(client, row, flow, 'stage-output-missing');
  }
  if (def.produces === 'triage') return parkTriageTx(client, row, flow, executionId);
  return enterStage(client, row, flow, nextStage(flow, row.stage), 'stage:' + executionUid);
}

// 分诊结果写回卡片（标题 + 完整问题，保留来源上下文），并在「待我处理」生成类型确认
async function parkTriageTx(client, row, flow, executionId) {
  const { rows: [report] } = await client.query("select payload from tb_tf_report where execution_id = $1 and kind = 'triage' order by id desc limit 1", [executionId]);
  if (!report) return blockStage(client, row, flow, 'stage-output-missing');
  const { oneLiner, overview, suggestedType, reason } = report.payload;
  const previous = row.document.description ?? '';
  const at = previous.indexOf('## 来源上下文');
  const context = at >= 0 ? previous.slice(at) : previous;
  const description = overview + (context ? '\n\n---\n' + context : '');
  await client.query("update tb_tf_work_item set title = $2, document = document || jsonb_build_object('description', $3::text) where id = $1", [row.id, oneLiner, description]);
  for (const stale of await openInteractions(client, row.id)) {
    if (stale.action === 'triage') await closeInteraction(client, row, stale, 'superseded', 'triage-rerun');
  }
  const types = [suggestedType, ...FLOW_TYPES.filter((t) => t !== suggestedType)];
  const options = [
    ...types.map((type) => ({ id: type, label: '按' + TYPE_NAMES[type] + '处理' + (type === suggestedType ? '（建议）' : ''), ...(type === suggestedType && reason ? { basis: reason } : {}) })),
    { id: 'archive', label: '不处理，归档' },
  ];
  await insertInteraction(client, row, { kind: 'decision', action: 'triage', target: 'type', resumeStage: 'triage', executionId, question: '确认分诊：' + oneLiner + '\n\n' + overview, options });
  return setItemState(client, row.id, { runState: 'needs_input' }, 'triage.reported', { suggestedType });
}

// 本人确认分诊：转为所选流程并立即从第一步开始，或归档
async function decideTriageTx(client, row, flow, optionId, resumeKey) {
  for (const other of await openInteractions(client, row.id)) await closeInteraction(client, row, other, 'superseded', 'triage-decided');
  if (optionId === 'archive') {
    await client.query('update tb_tf_work_item set archived_at = now() where id = $1', [row.id]);
    return { item: toWorkItem(await setItemState(client, row.id, { runState: 'cancelled' }, 'item.archived', { reason: 'triage' })) };
  }
  const def = TYPE_POLICIES[optionId];
  await client.query('update tb_tf_flow set policy_type = $2, block_reason = null, updated_at = now() where id = $1', [flow.id, optionId]);
  flow.policy_type = optionId;
  // 分诊会话只在分析目录里只读；要准备独立工作区的类型清掉它，其余沿用并恢复默认权限
  await client.query('update tb_tf_plain_config set session_id = null, reuse_session = true, permission = null, workspace_path = case when $2 then null else workspace_path end where work_item_id = $1', [row.id, def.steps.includes('prepare')]);
  await client.query('update tb_tf_work_item set type = $2 where id = $1', [row.id, def.itemType]);
  row = await setItemState(client, row.id, { stage: def.steps[0] }, 'flow.configured', { type: optionId, start: 'now', from: INTAKE_TYPE });
  return enterStage(client, row, flow, def.steps[0], resumeKey);
}

// 来源新卡进入分诊（由来源批次在同一事务调用）
export async function startIntakeTx(client, itemUid, plain) {
  let row = await lockItemAnyVersion(client, itemUid);
  if (await lockFlow(client, row.id)) throw new LedgerError(409, 'flow-exists');
  const { rows: [flow] } = await client.query('insert into tb_tf_flow (work_item_id, policy_type, policy) values ($1, $2, $3) returning *', [row.id, INTAKE_TYPE, '{}']);
  await writePlain(client, row.id, plain);
  row = await setItemState(client, row.id, { stage: 'triage' }, 'flow.configured', { type: INTAKE_TYPE, start: 'now' });
  return enterStage(client, row, flow, 'triage', 'start:' + row.uid);
}

async function blockStage(client, row, flow, reason) {
  await setBlock(client, flow, reason);
  return setItemState(client, row.id, { runState: 'blocked' }, 'flow.blocked', { stage: row.stage, reason });
}

async function approveSpec(client, row, flow, version, comment) {
  await client.query("update tb_tf_spec set status = 'approved', review_comment = $3, updated_at = now() where work_item_id = $1 and version = $2", [row.id, version, comment]);
  await client.query('update tb_tf_flow set approved_spec_version = $2, updated_at = now() where id = $1', [flow.id, version]);
  flow.approved_spec_version = version;
  await insertEvent(client, row.id, 'spec.approved', row.version, { specVersion: version });
}

function validateSpec(spec) {
  const bad = (field) => { throw new LedgerError(400, 'spec-invalid', { field }); };
  if (!spec || typeof spec !== 'object' || Array.isArray(spec)) bad('spec');
  if (typeof spec.oneLiner !== 'string' || spec.oneLiner.trim() === '' || spec.oneLiner.length > 500) bad('oneLiner');
  if (spec.overview !== undefined && typeof spec.overview !== 'string') bad('overview');
  const breakdown = spec.breakdown ?? [];
  if (!Array.isArray(breakdown) || breakdown.length > 200) bad('breakdown');
  const ids = new Set();
  for (const [index, entry] of breakdown.entries()) {
    if (!entry || typeof entry.id !== 'string' || !/^[\w.-]{1,40}$/.test(entry.id) || ids.has(entry.id)) bad('breakdown[' + index + '].id');
    if (typeof entry.content !== 'string' || entry.content.trim() === '') bad('breakdown[' + index + '].content');
    if (entry.order !== undefined && !Number.isInteger(entry.order)) bad('breakdown[' + index + '].order');
    for (const key of ['repo', 'acceptance', 'status']) if (entry[key] !== undefined && typeof entry[key] !== 'string') bad('breakdown[' + index + '].' + key);
    if (entry.dependsOn !== undefined && (!Array.isArray(entry.dependsOn) || entry.dependsOn.some((dep) => typeof dep !== 'string'))) bad('breakdown[' + index + '].dependsOn');
    ids.add(entry.id);
  }
  const deps = new Map(breakdown.map((entry) => [entry.id, entry.dependsOn ?? []]));
  for (const [id, list] of deps) for (const dep of list) if (!deps.has(dep) || dep === id) bad('breakdown.' + id + '.dependsOn');
  const state = new Map();
  const visit = (id) => {
    if (state.get(id) === 'done') return;
    if (state.get(id) === 'visiting') bad('breakdown.cycle');
    state.set(id, 'visiting');
    for (const dep of deps.get(id)) visit(dep);
    state.set(id, 'done');
  };
  for (const id of deps.keys()) visit(id);
  return { oneLiner: spec.oneLiner.trim(), overview: spec.overview ?? '', breakdown };
}

// 写入新规格版本；旧版本待批规格与绑定旧版本的待决审批一并作废
export async function insertSpecTx(client, row, flow, spec, { author, executionId }) {
  const valid = validateSpec(spec);
  const version = flow.spec_version + 1;
  await client.query("update tb_tf_spec set status = 'superseded', updated_at = now() where work_item_id = $1 and status = 'proposed'", [row.id]);
  await client.query('insert into tb_tf_spec (work_item_id, version, one_liner, overview, author, execution_id) values ($1, $2, $3, $4, $5, $6)', [row.id, version, valid.oneLiner, valid.overview, author, executionId ?? null]);
  for (const [index, entry] of valid.breakdown.entries()) {
    await client.query(
      'insert into tb_tf_breakdown (work_item_id, spec_version, item_key, item_order, depends_on, repo, content, acceptance, status) values ($1, $2, $3, $4, $5, $6, $7, $8, $9)',
      [row.id, version, entry.id, entry.order ?? index + 1, JSON.stringify(entry.dependsOn ?? []), entry.repo ?? null, entry.content, entry.acceptance ?? null, entry.status ?? 'todo'],
    );
  }
  await client.query('update tb_tf_flow set spec_version = $2, updated_at = now() where id = $1', [flow.id, version]);
  flow.spec_version = version;
  const updated = await setItemState(client, row.id, {}, 'spec.reported', { specVersion: version, author });
  for (const stale of await openInteractions(client, row.id)) {
    if (stale.kind === 'approval' && stale.spec_version !== null && stale.spec_version < version) await closeInteraction(client, updated, stale, 'superseded', 'spec-version-changed');
  }
  return { version, row: updated };
}

export async function createFlowItem(pool, { item, flow: flowInput, plain: plainInput }, now = new Date()) {
  if (!flowInput || typeof flowInput !== 'object' || !FLOW_TYPES.includes(flowInput.type)) throw new LedgerError(400, 'flow-type-invalid', { allowed: FLOW_TYPES });
  const unknown = Object.keys(flowInput).filter((key) => !['type', 'policy'].includes(key));
  if (unknown.length > 0) throw new LedgerError(400, 'flow-field-unknown', { fields: unknown });
  const override = validatePolicyPatch(flowInput.policy);
  if (plainInput && 'schedule' in plainInput) throw new LedgerError(400, 'flow-schedule-not-supported', { hint: 'use meta.plannedStartAt' });
  const def = TYPE_POLICIES[flowInput.type];
  const settings = await getSettings(pool);
  const plain = normalizePlain(plainInput, settings, now);
  return transaction(pool, async (client) => {
    const created = await createItemTx(client, { ...item, type: def.itemType, source: item?.source ?? { kind: 'manual' }, meta: item?.meta ?? {}, description: item?.description ?? '' });
    let row = await lockItemAnyVersion(client, created.id);
    const plannedStart = row.document.meta?.plannedStartAt ? new Date(row.document.meta.plannedStartAt) : null;
    const startNow = def.start === 'immediate' || (plannedStart !== null && plannedStart <= now);
    const startAt = !startNow && plannedStart ? plannedStart : null;
    const { rows: [flow] } = await client.query(
      'insert into tb_tf_flow (work_item_id, policy_type, policy, start_at) values ($1, $2, $3, $4) returning *',
      [row.id, flowInput.type, JSON.stringify(override), startAt],
    );
    await writePlain(client, row.id, plain);
    row = await setItemState(client, row.id, { stage: def.steps[0] }, 'flow.configured', { type: flowInput.type, start: startNow ? 'now' : startAt ? startAt.toISOString() : 'manual' });
    const started = startNow ? await enterStage(client, row, flow, def.steps[0], 'start:' + row.uid) : null;
    const { rows: [final] } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where id = $1', [row.id]);
    return { item: toWorkItem(final), executionId: started?.executionId ?? null, blocked: started?.blocked ?? null };
  });
}

// 给还没有任务流的卡片设定类型；只允许在卡片尚未产生会话、也没有非失败执行时进行
export async function configureFlowItem(pool, { itemId, expectedVersion, flow: flowInput }, now = new Date()) {
  if (!flowInput || typeof flowInput !== 'object' || !FLOW_TYPES.includes(flowInput.type)) throw new LedgerError(400, 'flow-type-invalid', { allowed: FLOW_TYPES });
  const unknown = Object.keys(flowInput).filter((key) => !['type', 'policy'].includes(key));
  if (unknown.length > 0) throw new LedgerError(400, 'flow-field-unknown', { fields: unknown });
  const override = validatePolicyPatch(flowInput.policy);
  const def = TYPE_POLICIES[flowInput.type];
  const settings = await getSettings(pool);
  return transaction(pool, async (client) => {
    let row = await lockItem(client, itemId, expectedVersion);
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'item-locked-by-execution', { runState: row.run_state });
    if (await lockFlow(client, row.id)) throw new LedgerError(409, 'flow-exists');
    const { rows: [used] } = await client.query(
      "select 1 from tb_tf_execution where work_item_id = $1 and (session_id is not null or status <> 'failed') limit 1", [row.id]);
    if (used) throw new LedgerError(409, 'flow-conversion-not-allowed', { reason: 'the card already has a session or an execution that did not fail' });
    if (!(await loadPlainRow(client, row.id))) await writePlain(client, row.id, normalizePlain(undefined, settings, now));
    await client.query('delete from tb_tf_schedule where work_item_id = $1', [row.id]);
    const plannedStart = row.document.meta?.plannedStartAt ? new Date(row.document.meta.plannedStartAt) : null;
    const startNow = def.start === 'immediate' || (plannedStart !== null && plannedStart <= now);
    const startAt = !startNow && plannedStart ? plannedStart : null;
    const { rows: [flow] } = await client.query(
      'insert into tb_tf_flow (work_item_id, policy_type, policy, start_at) values ($1, $2, $3, $4) returning *',
      [row.id, flowInput.type, JSON.stringify(override), startAt],
    );
    await client.query('update tb_tf_work_item set type = $2 where id = $1', [row.id, def.itemType]);
    row = await setItemState(client, row.id, { runState: 'draft', stage: def.steps[0] }, 'flow.configured', { type: flowInput.type, start: startNow ? 'now' : startAt ? startAt.toISOString() : 'manual' });
    const started = startNow ? await enterStage(client, row, flow, def.steps[0], 'start:' + row.uid) : null;
    const { rows: [final] } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where id = $1', [row.id]);
    return { item: toWorkItem(final), executionId: started?.executionId ?? null, blocked: started?.blocked ?? null };
  });
}

export async function requestStage(pool, { idempotencyKey, itemId, expectedVersion }) {
  assertIdempotencyKey(idempotencyKey);
  return transaction(pool, async (client) => {
    await client.query('select pg_advisory_xact_lock(hashtextextended($1, 0))', [idempotencyKey]);
    const { rows: [replay] } = await client.query(
      'select i.uid, e.uid as execution_uid, w.uid as item_uid, i.status from tb_tf_intent i join tb_tf_work_item w on w.id = i.work_item_id left join tb_tf_execution e on e.id = i.execution_id where i.idempotency_key = $1',
      [idempotencyKey],
    );
    if (replay) {
      if (replay.item_uid !== itemId) throw new LedgerError(409, 'idempotency-key-reused', { intentId: replay.uid });
      return { intentId: replay.uid, executionId: replay.execution_uid, itemId, status: replay.status, replayed: true };
    }
    const row = await lockItem(client, itemId, expectedVersion);
    const flow = await lockFlow(client, row.id);
    if (!flow) throw new LedgerError(409, 'not-a-flow-item');
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'execution-active', { runState: row.run_state });
    if (OPEN_INPUT.has(row.run_state)) throw new LedgerError(409, 'interaction-open', { runState: row.run_state });
    if (row.run_state === 'done') throw new LedgerError(409, 'flow-complete');
    await client.query('update tb_tf_flow set start_at = null, updated_at = now() where id = $1', [flow.id]);
    const started = await enterStage(client, row, flow, row.stage, idempotencyKey);
    return started.completed || started.blocked || started.hostStage ? { ...started, replayed: false } : started;
  });
}

async function lockInteractionItem(client, interactionUid, expectedVersion) {
  if (typeof interactionUid !== 'string' || !/^[0-9a-f-]{36}$/i.test(interactionUid)) throw new LedgerError(404, 'interaction-not-found');
  const { rows: [ref] } = await client.query('select w.uid from tb_tf_interaction i join tb_tf_work_item w on w.id = i.work_item_id where i.uid = $1', [interactionUid]);
  if (!ref) throw new LedgerError(404, 'interaction-not-found');
  const row = await lockItem(client, ref.uid, expectedVersion);
  const { rows: [interaction] } = await client.query('select * from tb_tf_interaction where uid = $1 for update', [interactionUid]);
  return { row, interaction, flow: await lockFlow(client, row.id) };
}

function parseDecision(interaction, input) {
  const comment = typeof input.comment === 'string' && input.comment.trim() !== '' ? input.comment.trim().slice(0, 4000) : undefined;
  if (interaction.kind === 'question') {
    if (typeof input.text !== 'string' || input.text.trim() === '') throw new LedgerError(400, 'answer-required');
    return { status: 'answered', answer: { text: input.text.trim() } };
  }
  if (interaction.kind === 'decision') {
    if (!interaction.options.some((option) => option.id === input.optionId)) throw new LedgerError(400, 'option-invalid');
    return { status: 'answered', answer: { optionId: input.optionId, ...(comment ? { comment } : {}) } };
  }
  if (!['approve', 'reject'].includes(input.decision)) throw new LedgerError(400, 'decision-invalid');
  return { status: input.decision === 'approve' ? 'approved' : 'rejected', answer: { decision: input.decision, ...(comment ? { comment } : {}) } };
}

// 首个有效决定、恢复意图与审计事件同一事务提交；过期或版本变化的请求作废并重新生成
export async function decideInteraction(pool, { interactionId, expectedVersion, ...input }, now = new Date()) {
  return transaction(pool, async (client) => {
    let { row, interaction, flow } = await lockInteractionItem(client, interactionId, expectedVersion);
    if (interaction.status !== 'open') throw new LedgerError(409, 'interaction-closed', { status: interaction.status });
    const decision = parseDecision(interaction, input);
    if (interaction.expires_at && interaction.expires_at <= now) {
      const expired = await expireOne(client, interaction.id, now);
      return { rejected: 'interaction-expired', replacementId: expired?.replacementId ?? null };
    }
    const check = await stillApprovable(client, flow, interaction);
    if (!check.ok) {
      await closeInteraction(client, row, interaction, check.status, check.reason);
      await afterInvalidation(client, row, flow, check.reason);
      return { rejected: check.reason, replacementId: null };
    }
    const expiresAt = decision.status === 'approved' ? new Date(now.getTime() + APPROVAL_TTL_MS) : interaction.expires_at;
    await client.query('update tb_tf_interaction set status = $2, answer = $3, decided_at = $4, expires_at = $5, updated_at = now() where id = $1', [interaction.id, decision.status, JSON.stringify(decision.answer), now, expiresAt]);
    row = await setItemState(client, row.id, {}, 'interaction.decided', { interactionId: interaction.uid, kind: interaction.kind, status: decision.status, action: interaction.action, specVersion: interaction.spec_version });
    const resumeKey = 'resume:' + interaction.uid;
    const context = await decisionContext(client, row.id, interaction.execution_id);
    const open = await openInteractions(client, row.id);
    let outcome = null;
    if (interaction.kind === 'decision' && interaction.action === 'triage') {
      outcome = await decideTriageTx(client, row, flow, decision.answer.optionId, resumeKey);
    } else if (interaction.kind === 'approval' && interaction.action === 'plan') {
      if (decision.status === 'approved') {
        await approveSpec(client, row, flow, interaction.spec_version, decision.answer.comment ?? null);
        if (open.length === 0) outcome = await enterStage(client, row, flow, nextStage(flow, interaction.resume_stage), resumeKey, context);
      } else {
        await client.query("update tb_tf_spec set status = 'rejected', review_comment = $3, updated_at = now() where work_item_id = $1 and version = $2", [row.id, interaction.spec_version, decision.answer.comment ?? null]);
        await insertEvent(client, row.id, 'spec.rejected', row.version, { specVersion: interaction.spec_version });
        for (const other of open) await closeInteraction(client, row, other, 'superseded', 'plan-rejected');
        outcome = await enterStage(client, row, flow, interaction.resume_stage, resumeKey, context);
      }
    } else if (interaction.kind === 'approval' && decision.status === 'rejected') {
      await setBlock(client, flow, 'delivery-rejected');
      outcome = { item: toWorkItem(await setItemState(client, row.id, { runState: 'blocked' }, 'flow.blocked', { stage: row.stage, reason: 'delivery-rejected' })) };
    } else if (open.length === 0) {
      outcome = await enterStage(client, row, flow, interaction.resume_stage, resumeKey, context);
    }
    if (outcome === null) await setItemState(client, row.id, { runState: waitingState(open) });
    const { rows: [final] } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where id = $1', [row.id]);
    return { interactionId: interaction.uid, status: decision.status, executionId: outcome?.executionId ?? null, item: toWorkItem(final) };
  });
}

export async function editSpec(pool, { itemId, expectedVersion, spec }, now = new Date()) {
  return transaction(pool, async (client) => {
    let row = await lockItem(client, itemId, expectedVersion);
    const flow = await lockFlow(client, row.id);
    if (!flow) throw new LedgerError(409, 'not-a-flow-item');
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'stop-execution-first', { runState: row.run_state });
    const specStage = TYPE_POLICIES[flow.policy_type].steps.find((stage) => STAGES[stage].produces === 'spec');
    if (!specStage) throw new LedgerError(409, 'type-has-no-spec');
    const { version } = await insertSpecTx(client, row, flow, spec, { author: 'local' });
    row = await setItemState(client, row.id, { stage: specStage }, 'stage.entered', { stage: specStage, reason: 'spec-edited' });
    for (const stale of await openInteractions(client, row.id)) if (stale.kind === 'approval') await closeInteraction(client, row, stale, 'superseded', 'spec-version-changed');
    const policy = await policyFor(client, flow);
    if (policy.planApproval) {
      await createApprovalTx(client, row, flow, { action: 'plan', target: 'spec', specVersion: version, resumeStage: specStage }, now);
      row = await setItemState(client, row.id, { runState: 'awaiting_approval' });
    } else {
      await approveSpec(client, row, flow, version, null);
      row = await setItemState(client, row.id, { runState: 'draft', stage: nextStage(flow, specStage) });
    }
    return { item: toWorkItem(row), specVersion: version };
  });
}

// 副作用前重查授权：配置撤权使卡片受阻
export async function authorizeAction(pool, args, now = new Date()) {
  return transaction(pool, async (client) => {
    const { row, flow } = await lockFlowItemTx(client, args.itemId);
    return authorizeActionTx(client, row, flow, args, now);
  });
}

export async function authorizeActionTx(client, row, flow, { action, target, sha, verifyOwnership = false }, now) {
  if (!DELIVERY_ACTIONS.includes(action)) throw new LedgerError(400, 'action-invalid');
  if (!flow) throw new LedgerError(409, 'not-a-flow-item');
  const policy = await policyFor(client, flow);
  const configured = policy.actions[action];
  const mode = configured === 'auto' && verifyOwnership ? 'approval' : configured;
  if (mode === 'auto') return { authorized: true, mode };
  if (mode === 'off') {
    await setBlock(client, flow, 'authorization-revoked');
    await setItemState(client, row.id, { runState: 'blocked' }, 'authorization.denied', { action, target, reason: 'authorization-revoked' });
    return { authorized: false, reason: 'authorization-revoked' };
  }
  const { rows: [approval] } = await client.query(
    "select uid, spec_version, sha, expires_at from tb_tf_interaction where work_item_id = $1 and kind = 'approval' and action = $2 and target = $3 and status = 'approved' and (not $4::boolean or resume_stage = 'deliver') order by id desc limit 1",
    [row.id, action, target, verifyOwnership],
  );
  const reason = !approval ? 'approval-required'
    : approval.expires_at <= now ? 'approval-expired'
      : approval.spec_version !== null && approval.spec_version !== flow.spec_version ? 'spec-version-changed'
        : action === 'localCommit' && (!sha || approval.sha === null) ? 'sha-required'
          : approval.sha !== null && approval.sha !== (sha ?? null) ? 'sha-mismatch' : null;
  if (reason) {
    await insertEvent(client, row.id, 'authorization.denied', row.version, { action, target, reason });
    return { authorized: false, reason };
  }
  return { authorized: true, mode, approvalId: approval.uid };
}

export async function updateTypePolicy(pool, { type, patch }) {
  if (!Object.hasOwn(TYPE_POLICIES, type)) throw new LedgerError(400, 'flow-type-invalid');
  validatePolicyPatch(patch);
  return transaction(pool, async (client) => {
    await client.query('select pg_advisory_xact_lock(hashtextextended($1, 0))', ['task-flow:policy:' + type]);
    const { config } = await loadTypeConfig(client, type);
    const next = { ...config, ...(patch.planApproval === undefined ? {} : { planApproval: patch.planApproval }), actions: { ...(config.actions ?? {}), ...(patch.actions ?? {}) } };
    await client.query(
      'insert into tb_tf_type_policy (policy_type, config) values ($1, $2)'
        + ' on conflict (policy_type) do update set config = excluded.config, version = tb_tf_type_policy.version + 1, updated_at = now()',
      [type, JSON.stringify(next)],
    );
    const { rows: open } = await client.query(
      "select i.id, i.work_item_id from tb_tf_interaction i join tb_tf_flow f on f.work_item_id = i.work_item_id where f.policy_type = $1 and i.kind = 'approval' and i.status = 'open' order by i.id",
      [type],
    );
    const revoked = [];
    for (const { id, work_item_id: workItemId } of open) {
      const row = await lockItemAnyVersion(client, await itemUidOf(client, workItemId));
      const flow = await lockFlow(client, row.id);
      const { rows: [interaction] } = await client.query('select * from tb_tf_interaction where id = $1 for update', [id]);
      const check = await stillApprovable(client, flow, interaction);
      if (check.ok) continue;
      await closeInteraction(client, row, interaction, check.status, check.reason);
      await afterInvalidation(client, row, flow, check.reason);
      revoked.push(interaction.uid);
    }
    return { ...(await getTypePolicies(client)).types[type], revoked };
  });
}

function interactionView(row) {
  return {
    id: row.uid, kind: row.kind, status: row.status, question: row.question, options: row.options, resumeStage: row.resume_stage,
    ...(row.action ? { action: row.action, target: row.target } : {}),
    specVersion: row.spec_version, sha: row.sha, answer: row.answer, expiresAt: row.expires_at?.toISOString() ?? null,
    decidedAt: row.decided_at?.toISOString() ?? null, createdAt: row.created_at.toISOString(),
  };
}

export async function getFlowDetail(db, itemUid) {
  assertUid(itemUid);
  const { rows: [flow] } = await db.query('select f.* from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id where w.uid = $1', [itemUid]);
  if (!flow) return null;
  const id = flow.work_item_id;
  const { rows: specs } = await db.query('select * from tb_tf_spec where work_item_id = $1 order by version desc', [id]);
  const { rows: breakdown } = await db.query('select * from tb_tf_breakdown where work_item_id = $1 order by spec_version, item_order, id', [id]);
  const { rows: interactions } = await db.query('select * from tb_tf_interaction where work_item_id = $1 order by id desc limit 100', [id]);
  const { rows: reports } = await db.query('select r.*, e.uid as execution_uid from tb_tf_report r join tb_tf_execution e on e.id = r.execution_id where r.work_item_id = $1 order by r.id desc limit 100', [id]);
  const policy = await policyFor(db, flow);
  return {
    type: flow.policy_type,
    steps: TYPE_POLICIES[flow.policy_type].steps,
    policy: { planApproval: policy.planApproval, actions: policy.actions, configVersion: policy.configVersion, override: flow.policy },
    specVersion: flow.spec_version,
    approvedSpecVersion: flow.approved_spec_version,
    blockReason: flow.block_reason,
    startAt: flow.start_at?.toISOString() ?? null,
    specs: specs.map((spec) => ({
      version: spec.version, status: spec.status, oneLiner: spec.one_liner, overview: spec.overview, author: spec.author, reviewComment: spec.review_comment,
      breakdown: breakdown.filter((entry) => entry.spec_version === spec.version).map((entry) => ({
        id: entry.item_key, order: entry.item_order, dependsOn: entry.depends_on, content: entry.content,
        ...(entry.repo ? { repo: entry.repo } : {}), ...(entry.acceptance ? { acceptance: entry.acceptance } : {}), status: entry.status,
      })),
    })),
    interactions: interactions.map(interactionView),
    reports: reports.map((r) => ({ id: r.uid, executionId: r.execution_uid, kind: r.kind, stage: r.stage, turn: r.turn, specVersion: r.spec_version, payload: r.payload, at: r.created_at.toISOString() })),
    hostStage: flow.host_stage,
    delivery: await deliveryDetail(db, id),
  };
}

async function deliveryDetail(db, id) {
  const { rows: runs } = await db.query('select * from tb_tf_verify_run where work_item_id = $1 order by id desc limit 20', [id]);
  const runIds = runs.map((r) => r.id);
  const { rows: checks } = runIds.length ? await db.query('select * from tb_tf_verification where run_id = any($1) order by id', [runIds]) : { rows: [] };
  const { rows: changes } = runIds.length ? await db.query('select * from tb_tf_change_set where run_id = any($1) order by id', [runIds]) : { rows: [] };
  const { rows: deliveries } = await db.query('select * from tb_tf_delivery where work_item_id = $1 order by id', [id]);
  const { rows: outbox } = await db.query('select * from tb_tf_outbox where work_item_id = $1 order by id', [id]);
  return {
    runs: runs.map((run) => ({
      id: run.uid, specVersion: run.spec_version, round: run.round, status: run.status, at: run.created_at.toISOString(),
      checks: checks.filter((c) => c.run_id === run.id).map((c) => ({
        repo: c.repo, command: c.command, exitCode: c.exit_code, timedOut: c.timed_out, head: c.head_sha, treeDigest: c.tree_digest,
        log: c.log_path ? { path: c.log_path, bytes: Number(c.log_bytes), sha256: c.log_sha256 } : null, tail: c.output_tail, at: c.ended_at.toISOString(),
      })),
      changes: changes.filter((c) => c.run_id === run.id).map((c) => ({ repo: c.repo, baseSha: c.base_sha, head: c.head_sha, treeDigest: c.tree_digest, files: c.files, excluded: c.excluded })),
    })),
    deliveries: deliveries.map((d) => ({ id: d.uid, action: d.action, target: d.target, version: d.version, status: d.status, attempts: d.attempts, receipt: d.receipt, error: d.error, updatedAt: d.updated_at.toISOString() })),
    notifications: outbox.map((o) => ({ id: o.uid, channel: o.channel, sender: o.sender, receiver: o.receiver, status: o.status, attempts: o.attempts, error: o.last_error, sentAt: o.sent_at?.toISOString() ?? null })),
  };
}

// work-item@1 的 spec 与 interactions 投影
export function projectFlow(item, flow) {
  if (!flow) return item;
  const current = flow.specs.find((spec) => spec.version === flow.specVersion);
  const projected = { ...item, interactions: flow.interactions.map((i) => ({ id: i.id, kind: i.kind, status: i.status, question: i.question, specVersion: i.specVersion })) };
  if (current) projected.spec = { version: current.version, oneLiner: current.oneLiner, overview: current.overview, breakdown: current.breakdown };
  const run = flow.delivery?.runs[0];
  if (run) {
    projected.progress = {
      ...(item.progress ?? {}),
      changes: run.changes.map((c) => ({
        repo: c.repo, ...(c.baseSha ? { baseline: c.baseSha } : {}), commit: c.head, treeDigest: c.treeDigest, files: { count: c.files.length, list: c.files, excluded: c.excluded },
        artifacts: run.checks.filter((k) => k.repo === c.repo && k.log).map((k) => ({ path: k.log.path, bytes: k.log.bytes, digest: 'sha256:' + k.log.sha256 })),
      })),
      verification: run.checks.map((k) => ({ repo: k.repo, command: k.command, ...(k.exitCode === null ? {} : { exitCode: k.exitCode }), at: k.at })),
    };
  }
  if (flow.delivery?.deliveries.length) projected.deliveries = flow.delivery.deliveries.map((d) => ({ id: d.id, action: d.action, target: d.target, status: d.status }));
  return projected;
}

export async function listInbox(db, { limit } = {}) {
  const size = limit === undefined || limit === null || limit === '' ? 50 : Number(limit);
  if (!Number.isInteger(size) || size < 1 || size > 100) throw new LedgerError(400, 'invalid-limit', { max: 100 });
  const select = 'select i.*, w.uid as item_uid, w.title, w.version as item_version, w.run_state, w.stage from tb_tf_interaction i join tb_tf_work_item w on w.id = i.work_item_id';
  const { rows: open } = await db.query(select + " where i.status = 'open' and w.archived_at is null order by i.created_at, i.id limit $1", [size]);
  const { rows: history } = await db.query(select + " where i.status <> 'open' and w.archived_at is null order by i.updated_at desc, i.id desc limit $1", [size]);
  const view = (row) => ({ ...interactionView(row), item: { id: row.item_uid, title: row.title, version: row.item_version, runState: row.run_state, stage: row.stage } });
  return { open: open.map(view), history: history.map(view) };
}

const PARKABLE = new Set(['draft', 'queued', 'needs_input', 'blocked']);

// 待补充统一入口（供 T06 等模块在自身事务内调用）：只从 draft/queued/needs_input/blocked 转入；
// queued 的待领取尝试一并取消；流程卡生成 question 交互，作答后恢复到 resumeStage
export async function parkForInputTx(client, itemUid, { reason, detail = {}, resumeStage, question, event = 'item.needs_input' } = {}) {
  if (typeof reason !== 'string' || reason === '') throw new LedgerError(400, 'park-reason-required');
  const row = await lockItemAnyVersion(client, itemUid);
  if (!PARKABLE.has(row.run_state)) {
    await insertEvent(client, row.id, event, row.version, { reason, detail, parked: false, runState: row.run_state });
    return { parked: false, version: row.version, interactionId: null };
  }
  if (row.run_state === 'queued') {
    const { rows: pending } = await client.query("update tb_tf_execution set status = 'cancelled', report = $2, ended_at = now(), updated_at = now() where work_item_id = $1 and status = 'pending' returning id", [row.id, { reason: 'parked-for-input' }]);
    for (const { id } of pending) await client.query("update tb_tf_intent set status = 'cancelled', updated_at = now() where execution_id = $1 and status = 'pending'", [id]);
  }
  const flow = await lockFlow(client, row.id);
  let interaction = null;
  if (flow) {
    const stage = resumeStage ?? row.stage;
    if (!STAGES[stage] || !TYPE_POLICIES[flow.policy_type].steps.includes(stage)) throw new LedgerError(400, 'resume-stage-invalid', { stage });
    await setBlock(client, flow, reason);
    interaction = await insertInteraction(client, row, { kind: 'question', resumeStage: stage, question: question ?? reason + (Object.keys(detail).length ? '：' + JSON.stringify(detail) : '') });
  }
  const updated = await setItemState(client, row.id, { runState: 'needs_input' }, event, { reason, detail, parked: true, interactionId: interaction?.uid ?? null });
  return { parked: true, version: updated.version, interactionId: interaction?.uid ?? null };
}

// ---- T07 宿主阶段（verify/deliver）供 src/delivery 在自身事务内调用 ----

export async function lockFlowItemTx(client, itemUid) {
  const row = await lockItemAnyVersion(client, itemUid);
  const flow = await lockFlow(client, row.id);
  return { row, flow };
}

export { policyFor as flowPolicy };

export const stageBefore = (flow, stage) => {
  const steps = TYPE_POLICIES[flow.policy_type].steps;
  return steps[steps.indexOf(stage) - 1];
};

export async function advanceHostStageTx(client, itemUid, { to, key, context = [] }) {
  const { row, flow } = await lockFlowItemTx(client, itemUid);
  await client.query('update tb_tf_flow set host_stage = null, updated_at = now() where id = $1', [flow.id]);
  flow.host_stage = null;
  return enterStage(client, row, flow, to ?? nextStage(flow, row.stage), key, context);
}

export async function blockHostStageTx(client, itemUid, reason, detail = {}) {
  const { row, flow } = await lockFlowItemTx(client, itemUid);
  await client.query('update tb_tf_flow set host_stage = null, block_reason = $2, updated_at = now() where id = $1', [flow.id, reason]);
  const updated = await setItemState(client, row.id, { runState: 'blocked' }, 'flow.blocked', { stage: row.stage, reason, ...detail });
  return { blocked: reason, item: toWorkItem(updated) };
}

// 交付审批绑定动作、目标、规格版本与校验摘要。
export async function parkDeliveryApprovalTx(client, { row, flow }, { action, targets }, now) {
  const open = await openInteractions(client, row.id);
  for (const { target, sha, question } of targets) {
    const prior = open.find((i) => i.kind === 'approval' && i.action === action && i.target === target);
    if (prior && prior.sha === sha && prior.spec_version === flow.spec_version && prior.resume_stage === 'deliver') continue;
    if (prior) await closeInteraction(client, row, prior, 'superseded', 'approval-target-changed');
    await createApprovalTx(client, row, flow, { action, target, sha, question, specVersion: flow.spec_version, resumeStage: 'deliver', replaces: prior }, now);
  }
  await client.query('update tb_tf_flow set host_stage = null, updated_at = now() where id = $1', [flow.id]);
  return { item: toWorkItem(await setItemState(client, row.id, { runState: 'awaiting_approval' })) };
}

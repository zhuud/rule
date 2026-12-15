import { randomUUID } from 'node:crypto';
import { assertUid, insertEvent, LedgerError, lockItemAnyVersion, transaction } from './ledger.js';
import {
  createApprovalTx, createInteractionTx, DELIVERY_ACTIONS, effectivePolicy, FLOW_TYPES, insertSpecTx, openInteractions, STAGES,
} from './flow.js';

const TARGET = /^[\w.@:/-]{1,200}$/;
const SHA = /^([0-9a-f]{40}|[0-9a-f]{64}|sha256:[0-9a-f]{64})$/;

export async function findPromptBinding(db, sessionId, requestId = null) {
  if (typeof sessionId !== 'string' || !sessionId) return undefined;
  const { rows } = await db.query(
    `select w.uid as "itemId", e.uid as "executionId", e.stage, e.turn
     from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id
     join tb_tf_flow f on f.work_item_id = w.id
     join tb_tf_intent i on i.execution_id = e.id and i.kind = 'session.send'
     where e.session_id = $1 and e.status = 'running' and e.stage = w.stage
       and i.status in ('sent', 'confirmed') and i.result->>'requestId' is not null
       and ($2::text is null or i.result->>'requestId' = $2) limit 2`,
    [sessionId, requestId],
  );
  return rows.length === 1 ? rows[0] : undefined;
}

// Live bindings are derived inside the fenced transaction, never from model arguments.
async function bindAttempt(client, binding) {
  if (binding?.requestId !== undefined) {
    binding.signal?.throwIfAborted();
    binding = typeof binding.requestId === 'string' && binding.requestId
      ? await findPromptBinding(client, binding.sessionId, binding.requestId) : undefined;
  }
  const { itemId, executionId, stage, turn } = binding ?? {};
  if (typeof itemId !== 'string' || typeof executionId !== 'string' || typeof stage !== 'string' || !Number.isInteger(turn)) {
    throw new LedgerError(403, 'attempt-binding-unavailable');
  }
  assertUid(itemId);
  if (!/^[0-9a-f-]{36}$/i.test(executionId)) throw new LedgerError(409, 'stale-attempt');
  const row = await lockItemAnyVersion(client, itemId);
  const { rows: [execution] } = await client.query('select id, uid, work_item_id, status, stage, turn from tb_tf_execution where uid = $1 for update', [executionId]);
  if (!execution || String(execution.work_item_id) !== String(row.id)) throw new LedgerError(409, 'stale-attempt', { reason: 'attempt-not-of-item' });
  if (execution.status !== 'running') throw new LedgerError(409, 'stale-attempt', { status: execution.status });
  if (execution.stage !== stage || row.stage !== stage) throw new LedgerError(409, 'stale-stage', { stage: row.stage });
  if (execution.turn !== turn) throw new LedgerError(409, 'stale-turn', { turn: execution.turn });
  const { rows: [flow] } = await client.query('select * from tb_tf_flow where work_item_id = $1 for update', [row.id]);
  if (!flow) throw new LedgerError(409, 'not-a-flow-item');
  return { row, execution, flow };
}

async function insertReport(client, ctx, kind, payload) {
  const uid = randomUUID();
  await client.query(
    'insert into tb_tf_report (uid, work_item_id, execution_id, spec_version, stage, turn, kind, payload) values ($1, $2, $3, $4, $5, $6, $7, $8)',
    [uid, ctx.row.id, ctx.execution.id, ctx.flow.spec_version, ctx.execution.stage, ctx.execution.turn, kind, JSON.stringify(payload)],
  );
  return uid;
}

function text(value, field, max = 20000) {
  if (typeof value !== 'string' || value.trim() === '' || value.length > max) throw new LedgerError(400, 'tool-args-invalid', { field });
  return value.trim();
}

export async function reportTool(pool, binding, args = {}) {
  return transaction(pool, async (client) => {
    const ctx = await bindAttempt(client, binding);
    if (args.kind === 'spec') {
      if (STAGES[ctx.execution.stage].produces !== 'spec') throw new LedgerError(409, 'spec-not-expected-in-stage', { stage: ctx.execution.stage });
      const { version } = await insertSpecTx(client, ctx.row, ctx.flow, args.spec, { author: 'model', executionId: ctx.execution.id });
      const reportId = await insertReport(client, ctx, 'spec', { specVersion: version });
      return { reportId, specVersion: version };
    }
    if (args.kind === 'progress') {
      const reportId = await insertReport(client, ctx, 'progress', { text: text(args.text, 'text') });
      await insertEvent(client, ctx.row.id, 'progress.reported', ctx.row.version, { reportId, executionId: ctx.execution.uid });
      return { reportId };
    }
    if (args.kind === 'result') {
      const result = {
        outputSpec: args.outputSpec ?? { id: 'task-flow/default', version: 1 },
        oneLiner: text(args.oneLiner, 'oneLiner', 500),
        ...(args.overview === undefined ? {} : { overview: text(args.overview, 'overview') }),
        ...(args.data === undefined ? {} : { data: args.data }),
      };
      if (typeof result.outputSpec?.id !== 'string' || !['string', 'number'].includes(typeof result.outputSpec.version)) throw new LedgerError(400, 'tool-args-invalid', { field: 'outputSpec' });
      const reportId = await insertReport(client, ctx, 'result', result);
      await insertEvent(client, ctx.row.id, 'result.reported', ctx.row.version, { reportId, executionId: ctx.execution.uid });
      return { reportId };
    }
    if (args.kind === 'triage') {
      if (STAGES[ctx.execution.stage].produces !== 'triage') throw new LedgerError(409, 'triage-not-expected-in-stage', { stage: ctx.execution.stage });
      if (!FLOW_TYPES.includes(args.suggestedType)) throw new LedgerError(400, 'tool-args-invalid', { field: 'suggestedType', allowed: FLOW_TYPES });
      const payload = {
        oneLiner: text(args.oneLiner, 'oneLiner', 500),
        overview: text(args.overview, 'overview'),
        suggestedType: args.suggestedType,
        ...(args.reason === undefined ? {} : { reason: text(args.reason, 'reason', 2000) }),
      };
      const reportId = await insertReport(client, ctx, 'triage', payload);
      await insertEvent(client, ctx.row.id, 'triage.drafted', ctx.row.version, { reportId, executionId: ctx.execution.uid });
      return { reportId, note: '本回合结束后在「待我处理」请本人确认类型' };
    }
    throw new LedgerError(400, 'tool-args-invalid', { field: 'kind' });
  });
}

export async function askTool(pool, binding, args = {}) {
  return transaction(pool, async (client) => {
    const ctx = await bindAttempt(client, binding);
    const kind = args.kind ?? 'question';
    if (!['question', 'decision'].includes(kind)) throw new LedgerError(400, 'tool-args-invalid', { field: 'kind' });
    const question = text(args.question, 'question', 4000);
    let options = [];
    if (kind === 'decision') {
      if (!Array.isArray(args.options) || args.options.length < 2 || args.options.length > 10) throw new LedgerError(400, 'tool-args-invalid', { field: 'options' });
      options = args.options.map((option, index) => ({ id: typeof option.id === 'string' && option.id ? option.id : String(index + 1), label: text(option.label, 'options.label', 500), ...(option.basis ? { basis: text(option.basis, 'options.basis', 2000) } : {}) }));
      if (new Set(options.map((o) => o.id)).size !== options.length) throw new LedgerError(400, 'tool-args-invalid', { field: 'options.id' });
    }
    const created = await createInteractionTx(client, ctx.row, { kind, question, options, resumeStage: ctx.execution.stage, executionId: ctx.execution.id, specVersion: ctx.flow.spec_version || null });
    return { interactionId: created.uid, note: '本回合结束后卡片转为待补充，人工作答后在新尝试中继续' };
  });
}

export async function requestDeliveryTool(pool, binding, args = {}, now = new Date()) {
  return transaction(pool, async (client) => {
    const ctx = await bindAttempt(client, binding);
    if (!DELIVERY_ACTIONS.includes(args.action)) throw new LedgerError(400, 'tool-args-invalid', { field: 'action' });
    if (typeof args.target !== 'string' || !TARGET.test(args.target)) throw new LedgerError(400, 'tool-args-invalid', { field: 'target' });
    if (args.sha !== undefined && (typeof args.sha !== 'string' || !SHA.test(args.sha))) throw new LedgerError(400, 'tool-args-invalid', { field: 'sha' });
    const { rows: [typeRow] } = await client.query('select config from tb_tf_type_policy where policy_type = $1', [ctx.flow.policy_type]);
    const mode = effectivePolicy(ctx.flow.policy_type, typeRow?.config ?? {}, ctx.flow.policy).actions[args.action];
    if (mode === 'off') throw new LedgerError(409, 'action-disabled', { action: args.action });
    if (mode === 'auto') {
      await insertEvent(client, ctx.row.id, 'delivery.auto', ctx.row.version, { action: args.action, target: args.target, executionId: ctx.execution.uid });
      return { mode, authorized: true };
    }
    const specVersion = ctx.flow.spec_version || null;
    const existing = (await openInteractions(client, ctx.row.id)).find((i) => i.kind === 'approval' && i.action === args.action && i.target === args.target);
    if (existing && existing.spec_version === specVersion && existing.sha === (args.sha ?? null)) return { mode, interactionId: existing.uid, existing: true };
    if (existing) {
      await client.query("update tb_tf_interaction set status = 'superseded', updated_at = now() where id = $1", [existing.id]);
      await insertEvent(client, ctx.row.id, 'interaction.superseded', ctx.row.version, { interactionId: existing.uid, reason: 'request-changed' });
    }
    const created = await createApprovalTx(client, ctx.row, ctx.flow, {
      action: args.action, target: args.target, specVersion, sha: args.sha ?? null, resumeStage: ctx.execution.stage, executionId: ctx.execution.id, replaces: existing,
    }, now);
    return { mode, interactionId: created.uid, expiresAt: created.expires_at.toISOString() };
  });
}

// 宿主注册工具描述，并为处理器提供受信任的会话绑定。
export function createModelTools() {
  return [
    {
      name: 'task_flow_report',
      description: '上报当前阶段产出：spec（规格与拆解，仅分析/根因阶段）、progress（进度）、result（结构化结果）、triage（分诊：oneLiner 一句话问题、overview 完整问题、suggestedType 建议类型、reason 依据，仅分诊阶段）。',
      inputSchema: { type: 'object', additionalProperties: false, required: ['kind'], properties: { kind: { enum: ['spec', 'progress', 'result', 'triage'] }, spec: { type: 'object' }, text: { type: 'string' }, oneLiner: { type: 'string' }, overview: { type: 'string' }, data: {}, outputSpec: { type: 'object' }, suggestedType: { enum: ['bug', 'requirement', 'troubleshoot', 'general'] }, reason: { type: 'string' } } },
      handler: reportTool,
    },
    {
      name: 'task_flow_ask',
      description: '缺少事实时向本人提问（question），或在带依据的选项中请本人选择（decision）。',
      inputSchema: { type: 'object', additionalProperties: false, required: ['question'], properties: { kind: { enum: ['question', 'decision'] }, question: { type: 'string' }, options: { type: 'array', items: { type: 'object', required: ['label'], properties: { id: { type: 'string' }, label: { type: 'string' }, basis: { type: 'string' } } } } } },
      handler: askTool,
    },
    {
      name: 'task_flow_request_delivery',
      description: '为交付动作申请授权；按策略返回自动放行、已提交审批或已关闭。',
      inputSchema: { type: 'object', additionalProperties: false, required: ['action', 'target'], properties: { action: { enum: DELIVERY_ACTIONS }, target: { type: 'string' }, sha: { type: 'string' } } },
      handler: requestDeliveryTool,
    },
  ];
}

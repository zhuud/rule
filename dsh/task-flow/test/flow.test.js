import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { createRoutes } from '../src/api/routes.js';
import { registerModelTools } from '../src/api/model-tools.js';
import { connectionConfig, createPool } from '../src/core/db.js';
import { authorizeAction, parkForInputTx } from '../src/core/flow.js';
import { transaction } from '../src/core/ledger.js';
import { migrate } from '../src/core/migrate.js';
import { assertWorkItem } from '../src/core/schema.js';
import { askTool, reportTool, requestDeliveryTool } from '../src/core/tools.js';
import { Dispatcher } from '../src/executor/runner.js';
import { matchRoute } from './router.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
const HOUR = 3600 * 1000;
let admin;
let pool;
let server;
let base;
let clock = new Date();
let fake;
let dispatcher;

class FakeExecutor {
  constructor() { this.script = []; this.prompts = []; this.sessions = 0; }
  async ensureWorkspace() { return 'ws-1'; }
  async create() { this.sessions += 1; return 'session-' + this.sessions; }
  async setPermission() {}
  async selectModel() {}
  async prompt(sessionId, text, _images, requestId) {
    this.prompts.push(text);
    await this.onPrompt?.(sessionId, requestId);
    return requestId;
  }
  async cancel() {}
  async watchTurn(sessionId) {
    const step = this.script.shift();
    if (step) await step(await bindingFor(sessionId));
    return { status: 'completed', tokens: 5 };
  }
}

async function bindingFor(sessionId) {
  const { rows: [row] } = await pool.query(
    "select e.uid, e.turn, e.stage, w.uid as item_uid from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id where e.session_id = $1 and e.status = 'running'",
    [sessionId],
  );
  return { itemId: row.item_uid, executionId: row.uid, stage: row.stage, turn: row.turn };
}

async function settle() {
  await dispatcher.tick();
  await Promise.all([...dispatcher.active.values()].map((run) => run.done));
}

async function call(path, { body, headers = {} } = {}) {
  const res = await fetch(base + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'content-type': 'application/json', ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: res.status, body: await res.json() };
}

const key = () => 'k-' + randomUUID();
const detail = async (id) => (await call('/items/' + id)).body;
const action = (body, headers) => call('/action', { body, headers });
const flowCard = (type, title, { meta = {}, policy } = {}) => ({
  action: 'create',
  item: { title, description: '手工需求', prompt: '给订单列表加导出', source: { kind: 'manual' }, meta },
  flow: { type, ...(policy ? { policy } : {}) },
  plain: { workspacePath: '/tmp/tf-ws' },
});
const spec = (oneLiner) => ({ oneLiner, overview: '导出 CSV', breakdown: [{ id: 'b1', content: '后端接口', repo: 'order-api', acceptance: '返回 CSV' }, { id: 'b2', content: '前端按钮', dependsOn: ['b1'] }] });
const events = async (id) => (await detail(id)).history.events.map((e) => e.kind);
const inboxFor = async (id) => (await call('/inbox')).body.open.filter((entry) => entry.item.id === id);

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query('create database ' + tempDb);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
  fake = new FakeExecutor();
  dispatcher = new Dispatcher({ pool, executor: fake, now: () => clock, log: { warn() {} } });
  const routes = createRoutes({ pool, ready: Promise.resolve(), health: async () => ({ ok: true }), dispatcher: { tick: async () => {}, cancel: (id) => dispatcher.cancel(id) }, executor: fake, now: () => clock });
  server = createServer((req, res) => {
    const route = matchRoute(routes, new URL(req.url, 'http://local').pathname);
    if (!route) { res.writeHead(404).end(); return; }
    route.handler(req, res);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = 'http://127.0.0.1:' + server.address().port + '/api/task-flow/v1';
});

after(async () => {
  await dispatcher?.stop();
  if (server) await new Promise((resolve) => server.close(resolve));
  await pool?.end();
  if (admin) {
    await admin.query('drop database if exists ' + tempDb + ' with (force)');
    await admin.end();
  }
});

test('type policies expose default steps and start/approval defaults', { skip }, async () => {
  const { body } = await call('/config');
  const types = body.flow.types;
  assert.deepEqual(types.requirement.steps, ['discover', 'prepare', 'analyze', 'implement', 'verify', 'deliver', 'result']);
  assert.equal(types.requirement.start, 'scheduled');
  assert.equal(types.requirement.planApproval, true);
  assert.equal(types.bug.start, 'immediate');
  assert.equal(types.bug.planApproval, false);
  assert.deepEqual(types.troubleshoot.steps, ['investigate', 'report']);
  assert.deepEqual(types.general.steps, ['analyze', 'implement', 'result']);
  assert.equal(types.requirement.actions.localCommit, 'auto');
  assert.equal(types.requirement.actions.push, 'off', 'push stays closed until execution isolation holds (§4.5)');
  assert.equal(body.flow.capabilities.push, false);
});

test('manual requirement: missing context → answer → plan rejected → new spec version approved', { skip }, async () => {
  clock = new Date();
  const created = await action(flowCard('requirement', '订单导出'));
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  assert.equal(created.body.item.type, 'requirement');
  assert.equal(created.body.item.runState, 'draft', 'requirement without plannedStartAt waits for a manual start');
  assert.equal(created.body.item.stage, 'discover');

  const started = await action({ action: 'run', itemId: id, expectedVersion: created.body.item.version }, { 'idempotency-key': key() });
  assert.equal(started.status, 202, JSON.stringify(started.body));
  let d = await detail(id);
  assert.equal(d.item.stage, 'analyze');
  assert.equal(d.item.runState, 'queued');
  assert.ok((await events(id)).includes('stage.skipped'));

  fake.script.push(async (binding) => {
    const asked = await askTool(pool, binding, { question: '导出范围包含已取消订单吗？' });
    assert.ok(asked.interactionId);
  });
  await settle();
  d = await detail(id);
  assert.equal(d.item.runState, 'needs_input');
  const [question] = await inboxFor(id);
  assert.equal(question.kind, 'question');
  assert.equal(question.resumeStage, 'analyze');

  const answered = await action({ action: 'decide', interactionId: question.id, expectedVersion: question.item.version, text: '不包含已取消订单' });
  assert.equal(answered.status, 200, JSON.stringify(answered.body));
  assert.equal(answered.body.item.runState, 'queued');
  assert.ok(answered.body.executionId, 'resume intent is created with the decision');
  const { rows: [resumed] } = await pool.query("select e.trigger_kind, i.payload from tb_tf_execution e join tb_tf_intent i on i.execution_id = e.id and i.kind = 'session.send' where e.uid = $1", [answered.body.executionId]);
  assert.equal(resumed.trigger_kind, 'resume');
  assert.match(resumed.payload.text, /不包含已取消订单/);
  const { rows: tx } = await pool.query("select ev.kind, ev.created_at from tb_tf_event ev join tb_tf_work_item w on w.id = ev.work_item_id where w.uid = $1 and ev.kind in ('interaction.decided', 'run.requested') order by ev.id desc limit 2", [id]);
  assert.deepEqual(tx.map((r) => r.kind).sort(), ['interaction.decided', 'run.requested']);
  assert.equal(tx[0].created_at.getTime(), tx[1].created_at.getTime(), 'decision, resume intent and audit event share one transaction');

  const again = await action({ action: 'decide', interactionId: question.id, expectedVersion: answered.body.item.version, text: '改主意' });
  assert.equal(again.status, 409);
  assert.equal(again.body.error, 'interaction-closed', 'only the first valid decision counts');

  fake.script.push(async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: spec('导出 v1') }); });
  await settle();
  d = await detail(id);
  assert.equal(d.item.runState, 'awaiting_approval');
  const [plan1] = await inboxFor(id);
  assert.equal(plan1.action, 'plan');
  assert.equal(plan1.specVersion, 1);
  assert.ok(Date.parse(plan1.expiresAt) - Date.now() > 23 * HOUR, 'default expiry is 24h');

  const rejected = await action({ action: 'decide', interactionId: plan1.id, expectedVersion: plan1.item.version, decision: 'reject', comment: '需要支持按日期筛选' });
  assert.equal(rejected.status, 200, JSON.stringify(rejected.body));
  assert.equal(rejected.body.item.stage, 'analyze');
  assert.equal(rejected.body.item.runState, 'queued');
  assert.match(fake.prompts.at(-1) ?? '', /./);

  let staleBinding;
  fake.script.push(async (binding) => {
    staleBinding = binding;
    await assert.rejects(reportTool(pool, { ...binding, turn: binding.turn + 1 }, { kind: 'progress', text: 'x' }), { code: 'stale-turn' });
    await assert.rejects(reportTool(pool, { ...binding, stage: 'implement' }, { kind: 'progress', text: 'x' }), { code: 'stale-stage' });
    await assert.rejects(reportTool(pool, { ...binding, executionId: undefined }, { kind: 'progress', text: 'x' }), { code: 'attempt-binding-unavailable' });
    await reportTool(pool, binding, { kind: 'spec', spec: spec('导出 v2：含日期筛选') });
  });
  await settle();
  assert.match(fake.prompts.at(-1), /需要支持按日期筛选/, 'the rejection comment reaches the re-analysis prompt');
  await assert.rejects(reportTool(pool, staleBinding, { kind: 'progress', text: '旧尝试的迟到上报' }), { code: 'stale-attempt' });

  const [plan2] = await inboxFor(id);
  assert.equal(plan2.specVersion, 2);
  const approved = await action({ action: 'decide', interactionId: plan2.id, expectedVersion: plan2.item.version, decision: 'approve' });
  assert.equal(approved.status, 200, JSON.stringify(approved.body));
  assert.equal(approved.body.item.stage, 'implement');
  assert.equal(approved.body.item.runState, 'queued');

  d = await detail(id);
  assert.deepEqual(d.flow.specs.map((s) => [s.version, s.status]), [[2, 'approved'], [1, 'rejected']]);
  assert.equal(d.flow.specs[1].reviewComment, '需要支持按日期筛选');
  assert.deepEqual(d.flow.specs[0].breakdown.map((b) => b.id), ['b1', 'b2']);
  assert.equal(d.flow.approvedSpecVersion, 2);
  assert.equal(d.item.spec.version, 2);
  assertWorkItem(d.item);

  fake.script.push(async (binding) => {
    await reportTool(pool, binding, { kind: 'progress', text: '接口完成' });
    assert.deepEqual(await requestDeliveryTool(pool, binding, { action: 'localCommit', target: 'order-api' }), { mode: 'auto', authorized: true });
    await assert.rejects(requestDeliveryTool(pool, binding, { action: 'push', target: 'order-api' }), { code: 'action-disabled' });
  });
  await settle();
  d = await detail(id);
  assert.equal(d.item.stage, 'verify');
  assert.equal(d.item.runState, 'draft', 'verification waits for the host stage runner (T07)');
  assert.equal(d.flow.hostStage, 'verify');
});

test('approval expiry: an expired request is invalidated and regenerated, then approvable', { skip }, async () => {
  clock = new Date();
  const created = await action(flowCard('bug', '导出报错', { policy: { planApproval: true } }));
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  assert.equal(created.body.item.stage, 'diagnose', 'bug starts immediately');
  fake.script.push(async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: { oneLiner: '空指针，补判空' } }); });
  await settle();
  const [first] = await inboxFor(id);
  clock = new Date(Date.now() + 25 * HOUR);
  const late = await action({ action: 'decide', interactionId: first.id, expectedVersion: first.item.version, decision: 'approve' });
  assert.equal(late.status, 409);
  assert.equal(late.body.error, 'interaction-expired');
  assert.ok(late.body.replacementId);
  const [second] = await inboxFor(id);
  assert.equal(second.id, late.body.replacementId);
  assert.ok(Date.parse(second.expiresAt) > clock.getTime() + 23 * HOUR);
  const d = await detail(id);
  assert.equal(d.flow.interactions.find((i) => i.id === first.id).status, 'expired');

  clock = new Date(Date.now() + 50 * HOUR);
  const swept = (await call('/inbox')).body;
  const third = swept.open.find((entry) => entry.item.id === id);
  assert.notEqual(third.id, second.id, 'reading the inbox sweeps expired requests');
  assert.ok(swept.history.some((entry) => entry.id === second.id && entry.status === 'expired'));
  const ok = await action({ action: 'decide', interactionId: third.id, expectedVersion: third.item.version, decision: 'approve' });
  assert.equal(ok.status, 200, JSON.stringify(ok.body));
  assert.equal(ok.body.item.stage, 'fix');
  await pool.query("update tb_tf_execution set status = 'cancelled' where status = 'pending'");
});

test('spec edit invalidates the pending approval and regenerates it for the new version', { skip }, async () => {
  clock = new Date();
  const created = await action(flowCard('general', '整理接口文档', { meta: { plannedStartAt: new Date(Date.now() - 60000).toISOString() } }));
  const id = created.body.item.id;
  assert.equal(created.body.item.runState, 'queued', 'a past plannedStartAt starts at once');
  fake.script.push(async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: { oneLiner: '文档 v1' } }); });
  await settle();
  const [plan1] = await inboxFor(id);
  const edited = await action({ action: 'editSpec', itemId: id, expectedVersion: plan1.item.version, spec: { oneLiner: '文档 v2（本人修订）' } });
  assert.equal(edited.status, 200, JSON.stringify(edited.body));
  assert.equal(edited.body.specVersion, 2);
  const [plan2] = await inboxFor(id);
  assert.equal(plan2.specVersion, 2);
  const stale = await action({ action: 'decide', interactionId: plan1.id, expectedVersion: plan2.item.version, decision: 'approve' });
  assert.equal(stale.body.error, 'interaction-closed');
  const d = await detail(id);
  assert.equal(d.flow.interactions.find((i) => i.id === plan1.id).status, 'superseded');
});

test('config revocation blocks the next action and revokes pending approvals', { skip }, async () => {
  clock = new Date();
  const policy = await action({ action: 'policy', type: 'general', patch: { actions: { localCommit: 'approval' } } });
  assert.equal(policy.status, 200, JSON.stringify(policy.body));
  assert.equal(policy.body.policy.actions.localCommit, 'approval');
  const past = { meta: { plannedStartAt: new Date(Date.now() - 60000).toISOString() }, policy: { planApproval: false } };
  const a = (await action(flowCard('general', '提交 A', past))).body.item.id;
  const b = (await action(flowCard('general', '提交 B', past))).body.item.id;
  fake.script.push(async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: { oneLiner: 'A' } }); });
  fake.script.push(async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: { oneLiner: 'B' } }); });
  await settle();
  const sha = 'sha256:' + 'a'.repeat(64);
  const deliveryStep = async (binding) => {
    const requested = await requestDeliveryTool(pool, binding, { action: 'localCommit', target: 'docs-repo', sha });
    assert.equal(requested.mode, 'approval');
  };
  fake.script.push(deliveryStep, deliveryStep);
  await settle();
  const [approvalA] = await inboxFor(a);
  assert.equal(approvalA.action, 'localCommit');
  const decided = await action({ action: 'decide', interactionId: approvalA.id, expectedVersion: approvalA.item.version, decision: 'approve' });
  assert.equal(decided.status, 200, JSON.stringify(decided.body));
  assert.deepEqual((await authorizeAction(pool, { itemId: a, action: 'localCommit', target: 'docs-repo', sha }, clock)).authorized, true);
  assert.equal((await authorizeAction(pool, { itemId: a, action: 'localCommit', target: 'other-repo' }, clock)).reason, 'approval-required');

  const revoked = await action({ action: 'policy', type: 'general', patch: { actions: { localCommit: 'off' } } });
  assert.equal(revoked.body.policy.revoked.length, 1, 'B\'s pending approval is revoked');
  const db = await detail(b);
  assert.equal(db.item.runState, 'blocked');
  assert.equal(db.flow.blockReason, 'authorization-revoked');

  const denied = await authorizeAction(pool, { itemId: a, action: 'localCommit', target: 'docs-repo', sha }, clock);
  assert.deepEqual(denied, { authorized: false, reason: 'authorization-revoked' });
  const da = await detail(a);
  assert.equal(da.item.runState, 'blocked');
  assert.ok(da.history.events.some((e) => e.kind === 'authorization.denied'));
  await pool.query("update tb_tf_execution set status = 'cancelled' where status in ('pending', 'running')");
});

test('troubleshoot ends with the reported diagnosis as the structured result', { skip }, async () => {
  clock = new Date();
  const id = (await action(flowCard('troubleshoot', '慢查询排查'))).body.item.id;
  fake.script.push(async (binding) => {
    await assert.rejects(reportTool(pool, binding, { kind: 'spec', spec: { oneLiner: 'x' } }), { code: 'spec-not-expected-in-stage' });
    await reportTool(pool, binding, { kind: 'result', oneLiner: '缺索引', overview: '现象/证据/根因/建议' });
  });
  await settle();
  const d = await detail(id);
  assert.equal(d.item.runState, 'done');
  assert.equal(d.item.result.oneLiner, '缺索引');
  assertWorkItem(d.item);
});

test('parkForInputTx parks a flow item with a question that resumes the given stage', { skip }, async () => {
  clock = new Date();
  const created = (await action({ ...flowCard('requirement', '缺编号需求'), plain: {} })).body.item;
  const run = await action({ action: 'run', itemId: created.id, expectedVersion: created.version }, { 'idempotency-key': key() });
  assert.equal(run.body.blocked, 'workspace-required');
  const parked = await transaction(pool, (client) => parkForInputTx(client, created.id, { reason: 'task-number-missing', detail: { field: 'meta.taskNumber' }, resumeStage: 'prepare', event: 'workspace.needs_input' }));
  assert.equal(parked.parked, true);
  const d = await detail(created.id);
  assert.equal(d.item.runState, 'needs_input');
  assert.equal(d.item.version, parked.version);
  assert.equal(d.flow.interactions[0].resumeStage, 'prepare');
  assert.ok(d.history.events.some((e) => e.kind === 'workspace.needs_input'));
  const again = await transaction(pool, (client) => parkForInputTx(client, created.id, { reason: 'still-missing' }));
  assert.equal(again.parked, true, 'needs_input may be parked again');
  await pool.query("update tb_tf_work_item set run_state = 'running' where uid = $1", [created.id]);
  const refused = await transaction(pool, (client) => parkForInputTx(client, created.id, { reason: 'x' }));
  assert.equal(refused.parked, false);
});

test('registered model tools bind to the active host and exact DSH prompt before acknowledgement', { skip }, async () => {
  const definitions = new Map();
  const controller = new AbortController();
  let active = true;
  const stop = registerModelTools({ register(tool, options) {
    definitions.set(tool.name, { ...tool, ...options });
    return () => definitions.delete(tool.name);
  } }, () => active ? { pool, signal: controller.signal } : undefined);
  const tool = definitions.get('task_flow_report');
  const ask = definitions.get('task_flow_ask');
  const data = { kind: 'progress', text: 'bound tool accepted' };
  const question = '请补充需要人工确认的基线。';
  let exec;
  let agent;
  const created = await action(flowCard('requirement', 'Live tool bridge'));
  const { id, version } = created.body.item;
  const prompt = async (sessionId, requestId) => {
    assert.match(requestId, /^task-flow-[a-f0-9-]{36}$/);
    const childId = '00000000-0000-4000-8000-000000000001';
    const events = [
      { type: 'turn/start', data: { turn: 1 } },
      { type: 'user/message', data: { source: { kind: 'user', rpcId: requestId } } },
      { type: 'user/message', data: { source: { kind: 'ptc-mode' } } },
      { type: 'subagent/catalog', data: { childId } },
      { type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
      { type: 'turn/start', data: { turn: 2 } },
      { type: 'user/message', data: { source: { kind: 'subagent-settled', senderSessionId: childId } } },
      { type: 'user/message', data: { source: { kind: 'liangshen-working-context' } } },
      { type: 'assistant/message', data: { turn: 2, message: { content: [{ type: 'tool-call', id: 'model-call' }] } } },
    ];
    agent = { session: { id: sessionId, seq: events.length, snapshotEvents: () => events } };
    exec = { agent, rootCallId: 'model-call', callId: 'program-subcall', signal: controller.signal };
    assert.equal(await tool.when({ agent, signal: controller.signal }), true);
    active = false;
    try {
      assert.equal(await tool.when({ agent }), false);
      assert.throws(() => tool.execute(data, exec), { code: 'host-inactive' });
    } finally { active = true; }
    assert.throws(() => tool.execute(data, { ...exec, rootCallId: 'prior-turn' }), { code: 'attempt-binding-unavailable' });
    const withEvents = (events) => ({ ...agent, session: { ...agent.session, snapshotEvents: () => events } });
    const previous = withEvents(events.map((event, index) => index === 1 ? { ...event, data: { source: { kind: 'user', rpcId: 'other-request' } } } : event));
    const unrelated = withEvents(events.map((event, index) => index === 6 ? { ...event, data: { source: { kind: 'subagent-settled', senderSessionId: 'unknown-child' } } } : event));
    assert.throws(() => tool.execute(data, { ...exec, agent: unrelated }), { code: 'attempt-binding-unavailable' });
    assert.throws(() => tool.execute(data, { ...exec, agent: withEvents(events.slice(5)) }), { code: 'attempt-binding-unavailable' });
    await assert.rejects(tool.execute(data, { ...exec, agent: previous }), { code: 'attempt-binding-unavailable' });
    const wrong = { session: { ...agent.session, id: 'other-session' } };
    assert.equal(await tool.when({ agent: wrong }), false);
    await assert.rejects(tool.execute(data, { ...exec, agent: wrong }), { code: 'attempt-binding-unavailable' });
    assert.match((await tool.execute(data, exec)).reportId, /^[a-f0-9-]{36}$/);
    assert.match((await ask.execute({ kind: 'question', question }, exec)).interactionId, /^[a-f0-9-]{36}$/);
  };
  let outcome;
  fake.onPrompt = (...args) => (outcome = prompt(...args));
  try {
    const run = await action({ action: 'run', itemId: id, expectedVersion: version }, { 'idempotency-key': key() });
    assert.equal(run.status, 202, JSON.stringify(run.body));
    await settle();
    assert.ok(outcome, 'dispatcher submitted a prompt');
    await outcome;
    const outcomeDetail = await detail(id);
    assert.deepEqual(outcomeDetail.flow.reports.map((r) => r.payload.text), [data.text]);
    assert.equal(outcomeDetail.item.runState, 'needs_input');
    assert.equal(outcomeDetail.flow.interactions.find((entry) => entry.status === 'open')?.question, question);
    assert.equal(await tool.when({ agent }), false, 'settled attempts are not discoverable');
    await assert.rejects(tool.execute(data, exec), { code: 'attempt-binding-unavailable' });
  } finally {
    delete fake.onPrompt;
    stop();
  }
  assert.equal(definitions.size, 0);
});


test('an existing card can be turned into a flow task before it has a session', { skip }, async () => {
  clock = new Date();
  const created = await action({ action: 'create', item: { type: 'task', title: '飞书需求', description: '', source: { kind: 'lark', mode: 'adapter', externalId: 'L-9', rawType: 'task', syncedAt: clock.toISOString() }, meta: {} } });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  const configured = await action({ action: 'editPlain', itemId: id, expectedVersion: created.body.item.version, plain: { workspacePath: '/tmp/tf-ws' } });
  assert.equal(configured.status, 200, JSON.stringify(configured.body));
  const converted = await action({ action: 'configureFlow', itemId: id, expectedVersion: configured.body.item.version, flow: { type: 'requirement' } });
  assert.equal(converted.status, 200, JSON.stringify(converted.body));
  assert.deepEqual([converted.body.item.type, converted.body.item.stage, converted.body.item.runState, converted.body.executionId], ['requirement', 'discover', 'draft', null]);
  assert.ok((await events(id)).includes('flow.configured'));

  const again = await action({ action: 'configureFlow', itemId: id, expectedVersion: converted.body.item.version, flow: { type: 'bug' } });
  assert.deepEqual([again.status, again.body.error], [409, 'flow-exists']);

  const started = await action({ action: 'run', itemId: id, expectedVersion: converted.body.item.version }, { 'idempotency-key': key() });
  assert.equal(started.status, 202, JSON.stringify(started.body));
  const d = await detail(id);
  assert.deepEqual([d.item.stage, d.item.runState], ['analyze', 'queued']);
});

test('flow conversion is refused once a card has a session; immediate types start on conversion', { skip }, async () => {
  clock = new Date();
  const plain = await action({ action: 'create', item: { type: 'task', title: '普通卡', description: '', prompt: '跑一下', source: { kind: 'manual' }, meta: {} }, plain: { workspacePath: '/tmp/tf-ws' } });
  assert.equal(plain.status, 201, JSON.stringify(plain.body));
  const id = plain.body.item.id;
  const run = await action({ action: 'run', itemId: id, expectedVersion: 1 }, { 'idempotency-key': key() });
  assert.equal(run.status, 202, JSON.stringify(run.body));
  await settle();
  const view = await detail(id);
  assert.equal(view.history.executions[0].status, 'succeeded');
  const refused = await action({ action: 'configureFlow', itemId: id, expectedVersion: view.item.version, flow: { type: 'requirement' } });
  assert.deepEqual([refused.status, refused.body.error], [409, 'flow-conversion-not-allowed']);

  const fresh = await action({ action: 'create', item: { type: 'task', title: '缺陷卡', description: '', source: { kind: 'manual' }, meta: {} } });
  const workspace = await action({ action: 'editPlain', itemId: fresh.body.item.id, expectedVersion: fresh.body.item.version, plain: { workspacePath: '/tmp/tf-ws' } });
  const bug = await action({ action: 'configureFlow', itemId: fresh.body.item.id, expectedVersion: workspace.body.item.version, flow: { type: 'bug' } });
  assert.equal(bug.status, 200, JSON.stringify(bug.body));
  assert.equal(bug.body.item.stage, 'diagnose');
  assert.ok(bug.body.executionId);
});

import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { createRoutes } from '../src/api/routes.js';
import { nextCron } from '../src/core/cron.js';
import { connectionConfig, createPool } from '../src/core/db.js';
import { migrate } from '../src/core/migrate.js';
import { DshSessionExecutor } from '../src/executor/dsh-session.js';
import { matchRoute } from './router.js';
import { Dispatcher } from '../src/executor/runner.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
let admin;
let pool;
let server;
let base;
let clock = new Date('2026-12-07T01:00:00Z');
let fake;
let dispatcher;

class FakeExecutor {
  constructor() { this.calls = []; this.script = []; this.sessions = 0; }
  log(...call) { this.calls.push(call); }
  async ensureWorkspace(path) { this.log('workspace', path); return 'ws-1'; }
  async create({ agentPreset }) { this.sessions += 1; const id = 'session-' + this.sessions; this.log('create', id, agentPreset ?? null); return id; }
  async setPermission(sessionId, preset) { this.log('permission', sessionId, preset); }
  async selectModel(sessionId, model, effort) { this.log('model', sessionId, model, effort ?? null); }
  async prompt(sessionId, text, extra) { this.log('prompt', sessionId, text, extra.length); return 'req'; }
  async cancel(sessionId) { this.log('cancel', sessionId); }
  async watchTurn(sessionId, options) {
    const step = this.script.shift() ?? { status: 'completed', tokens: 10 };
    if (step.wait) return step.wait(sessionId, options);
    return step;
  }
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

const card = (plain, title = '整理周报') => ({ action: 'create', item: { title, prompt: '汇总本周任务', type: 'task', description: '', source: { kind: 'manual' }, meta: {} }, plain: { workspacePath: '/tmp/tf-ws', ...plain } });
const key = () => 'k-' + randomUUID();
const detail = async (id) => (await call('/items/' + id)).body;
const settings = (patch) => call('/action', { body: { action: 'settings', patch } });

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query(`create database ${tempDb}`);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
  fake = new FakeExecutor();
  dispatcher = new Dispatcher({ pool, executor: fake, now: () => clock, log: { warn() {} } });
  const routes = createRoutes({ pool, ready: Promise.resolve(), health: async () => ({ ok: true }), dispatcher: { tick: async () => {}, cancel: (id) => dispatcher.cancel(id) }, executor: fake, now: () => clock });
  server = createServer((req, res) => {
    const path = new URL(req.url, 'http://local').pathname;
    const route = matchRoute(routes, path);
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
    await admin.query(`drop database if exists ${tempDb} with (force)`);
    await admin.end();
  }
});

test('cron next occurrence honours the time zone and DST gaps', () => {
  assert.equal(nextCron('0 9 * * 1-5', 'Asia/Shanghai', Date.parse('2026-03-08T09:30:00Z')).toISOString(), '2026-03-09T01:00:00.000Z');
  assert.equal(nextCron('30 2 * * *', 'America/New_York', Date.parse('2026-03-07T12:00:00Z')).toISOString(), '2026-03-09T06:30:00.000Z');
});

test('a once card runs exactly once at its scheduled time, then history and session are readable', { skip }, async () => {
  clock = new Date('2026-12-07T01:00:00Z');
  const runAt = '2026-12-07T01:05:00Z';
  const created = await call('/action', { body: card({ agentPreset: 'general', model: 'gpt/gpt-6', reasoningEffort: 'high', schedule: { kind: 'once', runAt, timezone: 'Asia/Shanghai' } }) });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  assert.equal(created.body.plain.schedule.nextRunAt, '2026-12-07T01:05:00.000Z');

  await settle();
  assert.equal((await detail(id)).history.executions.length, 0);

  clock = new Date('2026-12-07T01:05:10Z');
  fake.calls = [];
  await settle();
  await settle();
  const view = await detail(id);
  assert.equal(view.history.executions.length, 1);
  const [run] = view.history.executions;
  assert.deepEqual([run.status, run.trigger, run.dueAt, run.sessionId, run.tokens], ['succeeded', 'schedule', '2026-12-07T01:05:00.000Z', 'session-1', 10]);
  assert.equal(view.item.runState, 'done');
  assert.equal(view.plain.schedule.nextRunAt, null);
  assert.equal(view.plain.sessionId, 'session-1');
  assert.deepEqual(fake.calls.map((c) => c[0]), ['workspace', 'create', 'model', 'prompt']);
  assert.deepEqual(fake.calls[1], ['create', 'session-1', 'general']);
  assert.deepEqual(fake.calls[2], ['model', 'session-1', 'gpt/gpt-6', 'high']);
  assert.deepEqual(view.item.executions[0].intents.map((i) => [i.kind, i.status]), [['run', 'confirmed'], ['session.create', 'confirmed'], ['session.send', 'confirmed']]);

  fake.calls = [];
  const cont = await call('/action', { body: { action: 'continue', itemId: id, expectedVersion: view.item.version, prompt: '再补一段总结' }, headers: { 'idempotency-key': key() } });
  assert.equal(cont.status, 202, JSON.stringify(cont.body));
  await settle();
  assert.deepEqual(fake.calls.map((c) => c[0]), ['prompt']);
  assert.deepEqual(fake.calls[0].slice(0, 3), ['prompt', 'session-1', '再补一段总结']);
  const after2 = await detail(id);
  assert.deepEqual(after2.history.executions.map((e) => [e.trigger, e.status, e.sessionId]), [['continue', 'succeeded', 'session-1'], ['schedule', 'succeeded', 'session-1']]);
});

test('cron fires on time, skips missed occurrences, and stops at maxRuns', { skip }, async () => {
  clock = new Date('2026-12-07T01:00:00Z');
  const created = await call('/action', { body: card({ reuseSession: false, schedule: { kind: 'cron', cron: '*/10 * * * *', timezone: 'Asia/Shanghai', maxRuns: 2 } }, 'cron 卡') });
  const id = created.body.item.id;
  assert.equal(created.body.plain.schedule.nextRunAt, '2026-12-07T01:10:00.000Z');
  clock = new Date('2026-12-07T01:10:05Z');
  await settle();
  let view = await detail(id);
  assert.equal(view.history.executions.length, 1);
  assert.equal(view.plain.schedule.nextRunAt, '2026-12-07T01:20:00.000Z');
  assert.equal(view.item.runState, 'draft');

  clock = new Date('2026-12-07T03:47:00Z');
  await settle();
  view = await detail(id);
  assert.equal(view.history.executions.length, 1, 'missed occurrences do not run');
  assert.equal(view.plain.schedule.nextRunAt, '2026-12-07T03:50:00.000Z');
  assert.ok(view.history.events.some((e) => e.kind === 'schedule.skipped' && e.payload.reason === 'missed'));

  clock = new Date('2026-12-07T03:50:01Z');
  await settle();
  view = await detail(id);
  assert.deepEqual(view.history.executions.map((e) => e.sessionId), ['session-' + fake.sessions, 'session-' + (fake.sessions - 1)]);
  assert.equal(view.plain.schedule.nextRunAt, null);
  assert.equal(view.plain.schedule.firedCount, 2);
  assert.equal(view.item.runState, 'done');
});

test('daily token budget stops scheduled and manual runs', { skip }, async () => {
  clock = new Date('2026-12-08T01:00:00Z');
  await settings({ dailyTokenBudget: 100 });
  const created = await call('/action', { body: card({ schedule: { kind: 'cron', cron: '*/5 * * * *', timezone: 'Asia/Shanghai' } }, '预算卡') });
  const id = created.body.item.id;
  fake.script.push({ status: 'completed', tokens: 150 });
  clock = new Date('2026-12-08T01:05:00Z');
  await settle();
  const config = await call('/config');
  assert.equal(config.body.usage.used, 150);

  clock = new Date('2026-12-08T01:10:00Z');
  await settle();
  let view = await detail(id);
  assert.equal(view.history.executions.length, 1);
  assert.ok(view.history.events.some((e) => e.kind === 'schedule.skipped' && e.payload.reason === 'daily-token-budget'));
  assert.equal(view.plain.schedule.nextRunAt, '2026-12-08T01:15:00.000Z');

  const run = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: view.item.version }, headers: { 'idempotency-key': key() } });
  assert.equal(run.status, 202);
  await settle();
  view = await detail(id);
  assert.deepEqual([view.history.executions[0].status, view.history.executions[0].report.reason, view.item.runState], ['cancelled', 'daily-token-budget', 'blocked']);

  clock = new Date('2026-12-08T16:05:00Z');
  await settle();
  view = await detail(id);
  assert.equal(view.history.executions.length, 2, 'the cron occurrences missed overnight are skipped');
  const nextDay = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: view.item.version }, headers: { 'idempotency-key': key() } });
  assert.equal(nextDay.status, 202);
  await settle();
  view = await detail(id);
  assert.equal(view.history.executions[0].status, 'succeeded', 'budget resets at local midnight');
  await settings({ dailyTokenBudget: 0 });
  await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { schedule: { kind: 'manual' } } } });
});

test('permission above the baseline needs the owner confirmation', { skip }, async () => {
  clock = new Date('2026-12-09T01:00:00Z');
  const created = await call('/action', { body: card({ permission: 'danger-full-access', schedule: { kind: 'once', runAt: '2026-12-09T01:01:00Z' } }, '高权限卡') });
  const id = created.body.item.id;
  assert.equal(created.body.plain.permissionConfirmed, null);
  const refused = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: 1 }, headers: { 'idempotency-key': key() } });
  assert.equal(refused.status, 409);
  assert.deepEqual([refused.body.error, refused.body.permission, refused.body.baseline], ['permission-confirmation-required', 'danger-full-access', 'workspace-write']);

  clock = new Date('2026-12-09T01:01:30Z');
  await settle();
  let view = await detail(id);
  assert.equal(view.item.runState, 'blocked');
  assert.equal(view.history.executions.length, 0);
  assert.ok(view.history.events.some((e) => e.payload.reason === 'permission-confirmation-required'));

  const confirmed = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { confirmPermission: true } } });
  assert.equal(confirmed.status, 200);
  assert.equal(confirmed.body.plain.permissionConfirmed, 'danger-full-access');
  assert.equal(confirmed.body.item.runState, 'draft');
  fake.calls = [];
  const ok = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: confirmed.body.item.version }, headers: { 'idempotency-key': key() } });
  assert.equal(ok.status, 202);
  await settle();
  assert.ok(fake.calls.some((c) => c[0] === 'permission' && c[2] === 'danger-full-access'));

  view = await detail(id);
  const lowered = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { permission: 'read-only' } } });
  assert.equal(lowered.body.plain.permissionConfirmed, null);
  const raised = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: lowered.body.item.version, plain: { permission: 'danger-full-access' } } });
  assert.equal(raised.body.plain.permissionConfirmed, null, 'changing permission drops an earlier confirmation');
});

test('approval wait keeps the card running; turn timeout and user cancel cancel the session', { skip }, async () => {
  clock = new Date('2026-12-10T01:00:00Z');
  const created = await call('/action', { body: card({ reuseSession: false, turnTimeoutSec: 30 }, '审批卡') });
  const id = created.body.item.id;
  let release;
  const observed = new Promise((resolve) => { release = resolve; });
  fake.script.push({ wait: async (sessionId, { onWaiting }) => {
    await onWaiting('approval', { id: 'ap-1', toolName: 'bash' });
    await observed;
    await onWaiting(null);
    return { status: 'completed', tokens: 5 };
  } });
  await call('/action', { body: { action: 'run', itemId: id, expectedVersion: 1 }, headers: { 'idempotency-key': key() } });
  await dispatcher.tick();
  await new Promise((resolve) => setTimeout(resolve, 100));
  let view = await detail(id);
  assert.equal(view.item.runState, 'running');
  assert.equal(view.history.executions[0].waiting, 'approval');
  release();
  await settle();
  view = await detail(id);
  assert.deepEqual([view.item.runState, view.history.executions[0].waiting], ['done', null]);

  fake.script.push({ status: 'timeout', tokens: 0 });
  await call('/action', { body: { action: 'run', itemId: id, expectedVersion: view.item.version }, headers: { 'idempotency-key': key() } });
  await settle();
  view = await detail(id);
  assert.deepEqual([view.history.executions[0].status, view.history.executions[0].report.reason, view.history.executions[0].report.timeoutMs, view.item.runState], ['failed', 'turn-timeout', 30000, 'failed']);

  fake.script.push({ wait: (sessionId, { signal }) => new Promise((resolve) => signal.addEventListener('abort', () => resolve({ status: 'cancelled' }), { once: true })) });
  await call('/action', { body: { action: 'run', itemId: id, expectedVersion: view.item.version }, headers: { 'idempotency-key': key() } });
  await dispatcher.tick();
  await new Promise((resolve) => setTimeout(resolve, 50));
  view = await detail(id);
  assert.equal(view.item.runState, 'running');
  const cancel = await call('/action', { body: { action: 'cancel', itemId: id, expectedVersion: view.item.version } });
  assert.equal(cancel.status, 200, JSON.stringify(cancel.body));
  await settle();
  view = await detail(id);
  assert.deepEqual([view.history.executions[0].status, view.history.executions[0].report.reason, view.item.runState], ['cancelled', 'cancelled-by-user', 'cancelled']);
});

test('two concurrent run actions with one Idempotency-Key create exactly one intent', { skip }, async () => {
  const created = await call('/action', { body: card({}, '并发卡') });
  const id = created.body.item.id;
  const shared = key();
  const request = () => call('/action', { body: { action: 'run', itemId: id, expectedVersion: 1 }, headers: { 'idempotency-key': shared } });
  const results = await Promise.all([request(), request(), request()]);
  assert.deepEqual(results.map((r) => r.status).sort(), [200, 200, 202]);
  assert.equal(new Set(results.map((r) => r.body.intentId)).size, 1);
  const { rows } = await pool.query("select count(*)::int as n from tb_tf_intent where idempotency_key = $1", [shared]);
  assert.equal(rows[0].n, 1);
  const { rows: executions } = await pool.query('select count(*)::int as n from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id where w.uid = $1', [id]);
  assert.equal(executions[0].n, 1);
  await settle();
});

test('a restarted host re-attaches to a running session instead of re-prompting', { skip }, async () => {
  const created = await call('/action', { body: card({ reuseSession: false }, '重启卡') });
  const id = created.body.item.id;
  let started;
  const running = new Promise((resolve) => { started = resolve; });
  fake.script.push({ wait: (sessionId, { signal }) => { started(); return new Promise((resolve) => signal.addEventListener('abort', () => resolve({ status: 'cancelled' }), { once: true })); } });
  await call('/action', { body: { action: 'run', itemId: id, expectedVersion: 1 }, headers: { 'idempotency-key': key() } });
  await dispatcher.tick();
  await running;
  await dispatcher.stop();
  assert.equal((await detail(id)).item.runState, 'running');

  fake.calls = [];
  fake.script.push({ status: 'completed', tokens: 1 });
  dispatcher = new Dispatcher({ pool, executor: fake, now: () => clock, log: { warn() {} } });
  await dispatcher.recover();
  await Promise.all([...dispatcher.active.values()].map((run) => run.done));
  const view = await detail(id);
  assert.deepEqual(fake.calls, [], 'no new session or prompt after restart');
  assert.deepEqual([view.item.runState, view.history.executions[0].status], ['done', 'succeeded']);
});

test('items/:id is reachable under the DSH webServer prefix rule (prefix + "/")', () => {
  const routes = createRoutes({ pool: undefined, health: async () => ({}) });
  const route = matchRoute(routes, '/api/task-flow/v1/items/' + randomUUID());
  assert.equal(route?.kind, 'prefix');
  assert.equal(matchRoute(routes, '/api/task-flow/v1/items/' + randomUUID() + '/intents'), route);
  assert.equal(matchRoute(routes, '/api/task-flow/v1/items')?.kind, 'exact');
});

test('config reports attachment unavailability with a reason', { skip }, async () => {
  const config = await call('/config');
  assert.equal(config.body.capabilities.attachments.available, false);
  assert.match(config.body.capabilities.attachments.reason, /附件/);
  const upload = await fetch(base + '/attachments?name=a.txt', { method: 'POST', body: 'x' });
  assert.equal(upload.status, 503);
});

test('session adapter observes and cancels only the turn bound to its request', async () => {
  const start = (turn, rpcId) => [
    { type: 'turn/start', data: { turn } },
    { type: 'user/message', data: { source: { kind: 'user', rpcId } } },
  ];
  const finish = (turn, reason = 'completed') => ({ type: 'turn/end', data: { turn, reason: { kind: reason } } });
  const assistant = (text, tokens) => ({ type: 'assistant/message', data: { usage: { inputTokens: tokens }, message: { content: [{ type: 'text', text }] } } });
  const contexts = ['runtime-context', 'skill-catalog', 'time-context'].map((kind) => ({ type: 'user/message', data: { source: { kind } } }));
  const state = { events: [...start(1, 'task-prompt'), ...contexts, { type: 'approval/asked', data: { id: 'a1', toolName: 'bash' } }], cancelled: [] };
  const agents = { get(sessionId) {
    return {
      session: { seq: state.events.length, snapshotEvents: () => state.events },
      cancel(reason, options) {
        assert.deepEqual([reason, options], [{ kind: 'user' }, { keepInbox: true }]);
        state.cancelled.push(sessionId);
        state.events.push(finish(state.events.findLast((e) => e.type === 'turn/start').data.turn, 'aborted'));
      },
    };
  } };
  const gateway = {
    async invoke({ namespace, method }) {
      if (method === 'list') return { items: [{ sessionId: 's1', running: true }] };
      throw new Error('unexpected ' + namespace + '/' + method);
    },
    async stream() { return (async function* () { yield { records: state.events.map((event) => ({ event })) }; })(); },
  };
  const executor = new DshSessionExecutor({ gateway, peer: {}, agents });
  const opts = { requestId: 'task-prompt', timeoutMs: 80, pollMs: 5 };
  const waits = [];
  const timedOut = await executor.watchTurn('s1', { ...opts, onWaiting: (w) => waits.push(w) });
  assert.equal(timedOut.status, 'timeout');
  assert.deepEqual(waits, ['approval']);
  assert.deepEqual(state.cancelled, ['s1']);

  const [turnStart, prompt] = start(1, 'task-prompt');
  state.events = [
    turnStart,
    { type: 'user/message', data: { source: { kind: 'user-approval' } } },
    prompt,
    ...contexts,
    { type: 'user/message', data: { source: { kind: 'liangshen-tool-catalog' } } },
    assistant('任务完成', 10), finish(1),
    ...start(2, 'other-prompt'), assistant('无关指令', 100),
  ];
  const done = await executor.watchTurn('s1', opts);
  assert.deepEqual([done.status, done.tokens, done.text, done.turnEnd.data.turn], ['completed', 10, '任务完成', 1]);

  const childId = '00000000-0000-4000-8000-000000000001';
  state.events = [turnStart, prompt,
    ...['ptc-mode', 'liangshen-working-context'].map((kind) => ({ type: 'user/message', data: { source: { kind } } })),
    { type: 'subagent/catalog', data: { childId } }, assistant('等待子任务', 11), finish(1),
  ];
  assert.equal((await executor.watchTurn('s1', { ...opts, observeOnly: true })).status, 'running');
  state.events.push({ type: 'turn/start', data: { turn: 2 } },
    { type: 'user/message', data: { source: { kind: 'subagent-settled', senderSessionId: childId } } },
    assistant('子任务结果已汇总', 7), finish(2));
  const continued = await executor.watchTurn('s1', opts);
  assert.deepEqual([continued.status, continued.tokens, continued.text, continued.turnEnd.data.turn], ['completed', 18, '子任务结果已汇总', 2]);

  state.events = [...start(1, 'task-prompt'), ...start(2, 'other-prompt'), assistant('无关指令', 100), finish(2)];
  const controller = new AbortController();
  controller.abort();
  assert.equal((await executor.watchTurn('s1', { ...opts, signal: controller.signal })).status, 'unknown');
  state.events = [...start(1, 'task-prompt'), { type: 'user/message', data: { source: { kind: 'user', rpcId: 'steered-prompt' } } }, finish(1)];
  assert.equal((await executor.watchTurn('s1', { ...opts, observeOnly: true })).status, 'unknown');
  assert.deepEqual(state.cancelled, ['s1'], 'do not cancel a different or ambiguous turn');

  state.events = start(1, 'task-prompt');
  assert.equal((await executor.watchTurn('s1', { ...opts, signal: controller.signal, checkpoint() {
    state.events.push(finish(1), ...start(2, 'other-prompt'));
  } })).status, 'unknown');
  assert.deepEqual(state.cancelled, ['s1'], 'do not cancel a newer turn after the fence checkpoint');

  state.events = start(1, 'task-prompt');
  assert.equal((await executor.watchTurn('s1', { ...opts, signal: controller.signal })).status, 'cancelled');
  assert.deepEqual(state.cancelled, ['s1', 's1']);
});

test('a card without execution settings can be configured and then runs', { skip }, async () => {
  clock = new Date('2026-12-10T01:00:00Z');
  const created = await call('/action', { body: { action: 'create', item: { type: 'task', title: '飞书来的任务', description: '', source: { kind: 'lark', mode: 'adapter', externalId: 'L-1', rawType: 'task', syncedAt: '2026-12-10T01:00:00Z' }, meta: { links: [] } } } });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  assert.equal((await detail(id)).plain, null);

  const first = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: 1 }, headers: { 'idempotency-key': key() } });
  assert.equal(first.status, 202);
  await settle();
  let view = await detail(id);
  assert.deepEqual([view.history.executions[0].status, view.history.executions[0].report.reason], ['failed', 'workspace-required']);

  const configured = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { workspacePath: '/tmp/tf-ws', reuseSession: false } } });
  assert.equal(configured.status, 200, JSON.stringify(configured.body));
  assert.equal(configured.body.plain.workspacePath, '/tmp/tf-ws');

  const sessions = fake.sessions;
  const second = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: configured.body.item.version }, headers: { 'idempotency-key': key() } });
  assert.equal(second.status, 202);
  await settle();
  view = await detail(id);
  assert.deepEqual(view.history.executions.map((e) => [e.status, e.sessionId]), [['succeeded', 'session-' + (sessions + 1)], ['failed', null]], 'history is newest first');
});

test('manual runs follow the session setting and a new workspace drops the old session', { skip }, async () => {
  clock = new Date('2026-12-11T01:00:00Z');
  const created = await call('/action', { body: card({}, '续跑卡') });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  const runNow = async (version) => {
    const res = await call('/action', { body: { action: 'run', itemId: id, expectedVersion: version }, headers: { 'idempotency-key': key() } });
    assert.equal(res.status, 202, JSON.stringify(res.body));
    await settle();
    return detail(id);
  };
  const first = fake.sessions;
  let view = await runNow(created.body.item.version);
  assert.equal(view.history.executions[0].sessionId, 'session-' + (first + 1));

  view = await runNow(view.item.version);
  assert.deepEqual(view.history.executions.map((e) => e.sessionId), ['session-' + (first + 1), 'session-' + (first + 1)], 'a finished card re-runs in the same conversation');
  assert.equal(fake.sessions, first + 1);

  const off = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { reuseSession: false } } });
  assert.equal(off.status, 200, JSON.stringify(off.body));
  view = await runNow(off.body.item.version);
  assert.equal(view.history.executions[0].sessionId, 'session-' + (first + 2), 'history is newest first');

  const moved = await call('/action', { body: { action: 'editPlain', itemId: id, expectedVersion: view.item.version, plain: { workspacePath: '/tmp/tf-other' } } });
  assert.equal(moved.status, 200, JSON.stringify(moved.body));
  assert.equal(moved.body.plain.sessionId, null);
  const cont = await call('/action', { body: { action: 'continue', itemId: id, expectedVersion: moved.body.item.version, prompt: '再来' }, headers: { 'idempotency-key': key() } });
  assert.deepEqual([cont.status, cont.body.error], [409, 'no-session-to-continue']);
});

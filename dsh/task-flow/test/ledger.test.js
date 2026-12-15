import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { createRoutes } from '../src/api/routes.js';
import { connectionConfig, createPool } from '../src/core/db.js';
import { migrate } from '../src/core/migrate.js';
import { ajv, assertNormalizedItem, assertWorkItem } from '../src/core/schema.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
let admin;
let api;

const pmItem = (meta = {}) => ({
  type: 'requirement',
  title: '订单页增加导出',
  description: '运营需要导出近 30 天订单',
  source: {
    kind: 'pm',
    mode: 'script',
    externalId: 'PM-10086',
    url: 'https://pm.example.com/issue/10086',
    rawType: 'issue',
    syncedAt: '2026-12-05T08:00:00Z',
    contentHash: 'sha256:' + 'a'.repeat(64),
  },
  meta: {
    assignee: 'zhuud', reporter: 'pm-li', priority: 'P1', plannedStartAt: '2026-12-06', dueAt: '2026-12-10',
    estimate: '2d', apps: ['order-web'], requirementRef: '', links: ['https://pm.example.com/issue/10086'], ...meta,
  },
});

const manual = { type: 'task', title: '整理周报', description: '', prompt: '汇总本周任务', source: { kind: 'manual' }, meta: {} };

async function startApi(pool) {
  const routes = createRoutes({ pool, ready: migrate(pool), health: async () => ({ ok: true }) });
  const server = createServer((req, res) => {
    const path = new URL(req.url, 'http://local').pathname;
    const route = routes.find((r) => (r.kind === 'exact' ? path === r.path : path.startsWith(r.path)));
    if (!route) { res.writeHead(404).end(); return; }
    route.handler(req, res);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + server.address().port + '/api/task-flow/v1';
  const call = async (path, { body, headers = {} } = {}) => {
    const res = await fetch(base + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'content-type': 'application/json', ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: res.status, body: await res.json() };
  };
  return { pool, server, call, close: async () => { await new Promise((resolve) => server.close(resolve)); await pool.end(); } };
}

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query(`create database ${tempDb}`);
  api = await startApi(createPool({ ...connectionConfig(), database: tempDb }));
});

after(async () => {
  await api?.close();
  if (admin) {
    await admin.query(`drop database if exists ${tempDb} with (force)`);
    await admin.end();
  }
});

test('sy-pm pull item maps to NormalizedItem, with and without taskNumber', async () => {
  const pull = JSON.parse(await readFile(new URL('../../../skills/sy-pm/schema/pull.schema.json', import.meta.url), 'utf8'));
  const validatePull = ajv.compile({ ...pull, $id: 'urn:test:sy-pm-pull' });
  for (const item of [pmItem(), pmItem({ taskNumber: 'REQ-2026.12_01' })]) {
    assert.equal(validatePull({ items: [item], nextCursor: '2026-12-05T08:00:00Z' }), true, ajv.errorsText(validatePull.errors));
    assert.deepEqual(assertNormalizedItem(structuredClone(item)), item);
  }
  assert.throws(() => assertNormalizedItem(pmItem({ taskNumber: '../etc' })), /taskNumber|pattern/);
  assert.throws(() => assertNormalizedItem({ ...pmItem(), source: { kind: 'pm' } }), /mode|externalId/);
  assertWorkItem({ schema: 'task-flow/work-item@1', id: randomUUID(), version: 1, runState: 'draft', stage: 'intake', ...pmItem(), createdAt: new Date().toISOString(), updatedAt: new Date().toISOString() });
});

test('create, read, list with bounded cursor pagination', { skip }, async () => {
  const created = await api.call('/action', { body: { action: 'create', item: pmItem({ taskNumber: 'REQ-1' }) } });
  assert.equal(created.status, 201);
  assert.equal(created.body.item.version, 1);
  assert.equal(created.body.item.schema, 'task-flow/work-item@1');
  assert.equal(created.body.item.meta.taskNumber, 'REQ-1');
  for (let i = 0; i < 2; i += 1) assert.equal((await api.call('/action', { body: { action: 'create', item: { ...manual, title: 'm' + i } } })).status, 201);

  const one = await api.call('/items/' + created.body.item.id);
  assert.equal(one.status, 200);
  assert.deepEqual(one.body.item.executions, []);
  assertWorkItem(one.body.item);

  const first = await api.call('/items?limit=2');
  assert.deepEqual(first.body.items.map((item) => item.title), ['m1', 'm0']);
  assert.ok(first.body.nextCursor);
  const second = await api.call('/items?limit=2&cursor=' + first.body.nextCursor);
  assert.deepEqual(second.body.items.map((item) => item.id), [created.body.item.id]);
  assert.equal(second.body.nextCursor, null);
  assert.equal((await api.call('/items?limit=101')).status, 400);
  assert.equal((await api.call('/items?cursor=bad!')).status, 400);
  assert.equal((await api.call('/items/' + randomUUID())).status, 404);
  assert.equal((await api.call('/action', { body: { action: 'create', item: { ...manual, title: '' } } })).status, 400);
});

test('edit bumps version and a stale expectedVersion returns 409', { skip }, async () => {
  const { body: { item } } = await api.call('/action', { body: { action: 'create', item: manual } });
  const edited = await api.call('/action', { body: { action: 'edit', itemId: item.id, expectedVersion: 1, patch: { title: '整理月报', meta: { priority: 'P2' } } } });
  assert.equal(edited.status, 200);
  assert.equal(edited.body.item.version, 2);
  assert.equal(edited.body.item.title, '整理月报');
  assert.equal(edited.body.item.prompt, '汇总本周任务');

  const stale = await api.call('/action', { body: { action: 'edit', itemId: item.id, expectedVersion: 1, patch: { title: 'x' } } });
  assert.equal(stale.status, 409);
  assert.deepEqual([stale.body.error, stale.body.currentVersion], ['version-conflict', 2]);
  assert.equal((await api.call('/action', { body: { action: 'edit', itemId: item.id, patch: { title: 'x' } } })).status, 400);
  assert.equal((await api.call('/action', { body: { action: 'edit', itemId: item.id, expectedVersion: 2, patch: { version: 9 } } })).status, 400);
  assert.equal((await api.call('/items/' + item.id)).body.item.title, '整理月报');
});

test('run is idempotent per key, rejects key reuse with other params, and intents survive a pool restart', { skip }, async () => {
  const { body: { item } } = await api.call('/action', { body: { action: 'create', item: manual } });
  const key = 'run-' + randomUUID();
  const request = { action: 'run', itemId: item.id, expectedVersion: 1 };

  assert.equal((await api.call('/action', { body: request })).status, 400);
  const first = await api.call('/action', { body: request, headers: { 'idempotency-key': key } });
  assert.equal(first.status, 202);
  assert.equal(first.body.replayed, false);
  const replay = await api.call('/action', { body: request, headers: { 'idempotency-key': key } });
  assert.equal(replay.status, 200);
  assert.equal(replay.body.intentId, first.body.intentId);
  assert.equal(replay.body.executionId, first.body.executionId);
  assert.equal(replay.body.replayed, true);

  const reused = await api.call('/action', { body: { ...request, prompt: 'different' }, headers: { 'idempotency-key': key } });
  assert.equal(reused.status, 409);
  assert.equal(reused.body.error, 'idempotency-key-reused');
  const busy = await api.call('/action', { body: { ...request, expectedVersion: 2 }, headers: { 'idempotency-key': 'run-' + randomUUID() } });
  assert.equal(busy.status, 409);
  assert.equal(busy.body.error, 'execution-active');
  const staleRun = await api.call('/action', { body: request, headers: { 'idempotency-key': 'run-' + randomUUID() } });
  assert.equal(staleRun.status, 409);
  assert.equal(staleRun.body.error, 'version-conflict');

  await api.close();
  api = await startApi(createPool({ ...connectionConfig(), database: tempDb }));

  const detail = await api.call('/items/' + item.id);
  assert.equal(detail.body.item.runState, 'queued');
  assert.equal(detail.body.item.version, 2);
  assertWorkItem(detail.body.item);
  const [execution] = detail.body.item.executions;
  assert.equal(execution.id, first.body.executionId);
  assert.equal(execution.attemptNo, 1);
  assert.deepEqual(execution.intents.map((intent) => [intent.kind, intent.status]), [['run', 'pending'], ['session.create', 'pending'], ['session.send', 'pending']]);

  const { body: { intents } } = await api.call('/items/' + item.id + '/intents');
  assert.equal(intents[0].id, first.body.intentId);
  assert.ok(intents.slice(1).every((intent) => intent.parentId === first.body.intentId && intent.executionId === first.body.executionId));
  assert.equal(intents.find((intent) => intent.kind === 'session.send').payload.text, '汇总本周任务');

  const again = await api.call('/action', { body: request, headers: { 'idempotency-key': key } });
  assert.equal(again.body.intentId, first.body.intentId);

  const { rows } = await api.pool.query("select kind, item_version from tb_tf_event e join tb_tf_work_item w on w.id = e.work_item_id where w.uid = $1 order by e.id", [item.id]);
  assert.deepEqual(rows.map((row) => [row.kind, row.item_version]), [['item.created', 1], ['run.requested', 2]]);
});

import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { connectionConfig, createPool } from '../src/core/db.js';
import { editItem, getItem, transaction } from '../src/core/ledger.js';
import { decideInteraction, listInbox, settleFlowTx } from '../src/core/flow.js';
import { migrate } from '../src/core/migrate.js';
import { AUTH_REQUIRED_LABEL, cleanTitle, createLarkAdapter, createPmAdapter, createSource, registerSources, resumeSource, runSourceBatch } from '../src/sources/index.js';
import { matchRoute } from './router.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const fixtures = fileURLToPath(new URL('./fixtures/sources/', import.meta.url));
const PULL_SCHEMA = fileURLToPath(new URL('../../../skills/sy-pm/schema/pull.schema.json', import.meta.url));
const LARK = JSON.parse(readFileSync(join(fixtures, 'lark-tasks.json'), 'utf8'));
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
const work = mkdtempSync(join(tmpdir(), 'tf-sources-'));
let admin;
let pool;

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query(`create database ${tempDb}`);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
});

after(async () => {
  await pool?.end();
  if (admin) {
    await admin.query(`drop database if exists ${tempDb} with (force)`);
    await admin.end();
  }
});

const hash = (n) => 'sha256:' + n.toString(16).padStart(64, '0');
const pmItem = (n, { title = '需求 ' + n, contentHash = hash(n) } = {}) => ({
  type: 'requirement', title, description: '',
  source: { kind: 'pm', mode: 'script', externalId: 'PM-' + n, url: 'https://pm.example.com/issue/' + n, rawType: 'issue', syncedAt: '2026-01-05T08:00:00Z', contentHash },
  meta: { assignee: 'me', reporter: 'pm-li', priority: 'P1', plannedStartAt: '', dueAt: '', estimate: '', apps: [], requirementRef: '', links: [] },
});
const pull = (items, nextCursor = '2026-01-05T08:00:00Z') => ({ stdout: { items, nextCursor } });

function fake(name) {
  const dir = mkdtempSync(join(work, name + '-'));
  const scenario = join(dir, 'scenario.json');
  const log = join(dir, 'calls.log');
  writeFileSync(log, '');
  const env = { PATH: process.env.PATH, HOME: process.env.HOME, FAKE_SCENARIO: scenario, FAKE_LOG: log };
  return {
    env,
    set: (value) => writeFileSync(scenario, JSON.stringify(value)),
    calls: () => readFileSync(log, 'utf8').split('\n').filter(Boolean).map((line) => JSON.parse(line)),
  };
}

function pmSetup(config = { start: '2026-01-01', end: '2026-01-04' }, options = {}) {
  const f = fake('pm');
  const adapters = { pm: createPmAdapter({ script: join(fixtures, 'fake-pm'), schemaPath: PULL_SCHEMA, env: f.env, timeoutMs: 5000, ...options }) };
  return { f, adapters, source: () => createSource(pool, { kind: 'pm', name: 'pm-' + randomUUID().slice(0, 8), config }) };
}

const sourceRow = async (uid) => (await pool.query('select * from tb_tf_source where uid = $1', [uid])).rows[0];
const itemsOf = async (uid) => (await pool.query(
  'select w.uid, w.title, r.external_id from tb_tf_source_receipt r join tb_tf_source s on s.id = r.source_id left join tb_tf_work_item w on w.id = r.work_item_id where s.uid = $1 order by r.external_id',
  [uid],
)).rows;
const RANGE = '2026-01-01..2026-01-04';

test('PM replay creates each item once and switches to incremental --since', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ [RANGE]: pull([pmItem(101), pmItem(102)]) });
  const first = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(first.status, 'ok');
  assert.equal(first.created.length, 2);
  f.set({ [RANGE]: pull([pmItem(101), pmItem(102)], '2026-01-05T09:00:00Z') });
  const second = await runSourceBatch(pool, src.id, { adapters, now: new Date('2026-01-05T10:00:00Z') });
  assert.equal(second.status, 'ok');
  assert.deepEqual(second.created, []);
  assert.equal((await itemsOf(src.id)).length, 2);
  const calls = f.calls();
  assert.ok(!calls[0].includes('--since'));
  assert.deepEqual(calls[1].slice(0, 5), ['pull', '--assignee', 'me', '--since', '2026-01-05T08:00:00Z']);
  assert.deepEqual((await sourceRow(src.id)).cursor, { since: '2026-01-05T09:00:00Z', lastFullAt: '2026-01-05T08:00:00Z' });
});

test('edit then repull keeps the local edit and creates nothing', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ [RANGE]: pull([pmItem(201)]) });
  const [uid] = (await runSourceBatch(pool, src.id, { adapters })).created;
  await editItem(pool, uid, 1, { title: '本地改过的标题' });
  f.set({ [RANGE]: pull([pmItem(201, { title: 'PM 侧新标题', contentHash: hash(999) })], '2026-01-05T10:00:00Z') });
  const again = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(again.status, 'ok');
  assert.deepEqual(again.created, []);
  assert.equal((await getItem(pool, uid)).title, '本地改过的标题');
});

test('delete then repull does not re-create the card', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ [RANGE]: pull([pmItem(301)]) });
  const [uid] = (await runSourceBatch(pool, src.id, { adapters })).created;
  await pool.query('delete from tb_tf_event where work_item_id = (select id from tb_tf_work_item where uid = $1)', [uid]);
  await pool.query('delete from tb_tf_work_item where uid = $1', [uid]);
  const again = await runSourceBatch(pool, src.id, { adapters, full: true });
  assert.equal(again.status, 'ok');
  assert.deepEqual(again.created, []);
  assert.deepEqual(await itemsOf(src.id), [{ uid: null, title: null, external_id: 'PM-301' }]);
});

test('LIMIT_EXCEEDED splits the window and advances only after the whole range', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  const limit = { exit: 1, stderr: { ok: false, code: 'LIMIT_EXCEEDED', message: '超过单次 PM 扫描上限；未推进游标' } };
  f.set({
    [RANGE]: limit,
    '2026-01-01..2026-01-02': pull([pmItem(401), pmItem(402)], '2026-01-05T08:00:03Z'),
    '2026-01-03..2026-01-04': limit,
    '2026-01-03..2026-01-03': pull([pmItem(402)], '2026-01-05T08:00:01Z'),
    '2026-01-04..2026-01-04': pull([pmItem(403)], '2026-01-05T08:00:02Z'),
  });
  const result = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(result.status, 'ok');
  assert.equal(result.created.length, 3);
  assert.deepEqual(f.calls().map((args) => args.at(-3) + '..' + args.at(-1)), [RANGE, '2026-01-01..2026-01-02', '2026-01-03..2026-01-04', '2026-01-03..2026-01-03', '2026-01-04..2026-01-04']);
  assert.equal((await sourceRow(src.id)).cursor.since, '2026-01-05T08:00:01Z');
});

test('partial failure after a split leaves cursor and ledger unchanged', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ [RANGE]: pull([pmItem(501)]) });
  await runSourceBatch(pool, src.id, { adapters });
  const before = (await sourceRow(src.id)).cursor;
  f.set({
    [RANGE]: { exit: 1, stderr: { code: 'LIMIT_EXCEEDED', message: 'x' } },
    '2026-01-01..2026-01-02': pull([pmItem(502)], '2026-01-06T00:00:00Z'),
    '2026-01-03..2026-01-04': { exit: 1, stderr: { ok: false, code: 'INVALID_RESPONSE', message: 'PM 返回的分页不一致' } },
  });
  const result = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(result.status, 'failed');
  assert.equal(result.error.code, 'INVALID_RESPONSE');
  const row = await sourceRow(src.id);
  assert.deepEqual(row.cursor, before);
  assert.equal(row.lease_token, null);
  assert.deepEqual((await itemsOf(src.id)).map((r) => r.external_id), ['PM-501']);
});

test('a single-day window that still exceeds the limit fails the batch', { skip }, async () => {
  const { f, adapters, source } = pmSetup({ start: '2026-01-01', end: '2026-01-01' });
  const src = await source();
  f.set({ '*': { exit: 1, stderr: { code: 'LIMIT_EXCEEDED', message: 'x' } } });
  const result = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(result.status, 'failed');
  assert.equal(result.error.code, 'LIMIT_EXCEEDED');
  assert.equal((await sourceRow(src.id)).cursor, null);
});

test('broken or schema-invalid output discards the whole batch', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  for (const reply of [{ raw: '{"items":[' }, pull([pmItem(601), { ...pmItem(602), source: { kind: 'pm' } }])]) {
    f.set({ [RANGE]: reply });
    const result = await runSourceBatch(pool, src.id, { adapters });
    assert.equal(result.status, 'failed');
    assert.equal(result.error.code, 'INVALID_RESPONSE');
  }
  assert.deepEqual(await itemsOf(src.id), []);
  assert.equal((await sourceRow(src.id)).cursor, null);
});

test('AUTH_REQUIRED parks the source as 等待本人登录 without retrying', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ '*': { exit: 4, stderr: { ok: false, code: 'AUTH_REQUIRED', message: 'PM 需要本人登录' } } });
  const result = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(result.status, 'auth_required');
  assert.equal(result.stateLabel, AUTH_REQUIRED_LABEL);
  assert.deepEqual(await runSourceBatch(pool, src.id, { adapters }), { status: 'auth_required', stateLabel: AUTH_REQUIRED_LABEL });
  assert.equal(f.calls().length, 1);
  assert.equal((await resumeSource(pool, src.id)).state, 'idle');
  f.set({ [RANGE]: pull([pmItem(701)]) });
  assert.equal((await runSourceBatch(pool, src.id, { adapters })).status, 'ok');
});

test('timeout and output cap fail the batch', { skip }, async () => {
  const slow = pmSetup(undefined, { timeoutMs: 300 });
  const a = await slow.source();
  slow.f.set({ '*': { sleepMs: 3000, ...pull([pmItem(801)]) } });
  assert.equal((await runSourceBatch(pool, a.id, { adapters: slow.adapters })).error.code, 'TIMEOUT');
  const big = pmSetup({ start: '2026-01-01', end: '2026-01-01' }, { maxOutputBytes: 200 });
  const b = await big.source();
  big.f.set({ '*': pull([pmItem(802), pmItem(803)]) });
  assert.equal((await runSourceBatch(pool, b.id, { adapters: big.adapters })).error.code, 'OUTPUT_LIMIT');
});

test('only one batch runs at a time per source instance', { skip }, async () => {
  const { f, adapters, source } = pmSetup();
  const src = await source();
  f.set({ '*': { sleepMs: 400, ...pull([pmItem(901)]) } });
  const results = await Promise.all([runSourceBatch(pool, src.id, { adapters }), runSourceBatch(pool, src.id, { adapters })]);
  assert.deepEqual(results.map((r) => r.status).sort(), ['busy', 'ok']);
  assert.equal(f.calls().length, 1);
});

function larkSetup() {
  const f = fake('lark');
  const adapters = { lark: createLarkAdapter({ cli: join(fixtures, 'fake-lark'), env: f.env, timeoutMs: 5000 }) };
  return { f, adapters, source: () => createSource(pool, { kind: 'lark', name: 'lark-' + randomUUID().slice(0, 8) }) };
}

test('Feishu: paged pull dedupes by GUID, skips completed, replay creates nothing', { skip }, async () => {
  const { f, adapters, source } = larkSetup();
  const src = await source();
  f.set({ '': { stdout: LARK.page1 }, pt_2: { stdout: LARK.page2 } });
  const first = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(first.status, 'ok');
  assert.equal(first.seen, 3);
  const items = await itemsOf(src.id);
  assert.deepEqual(items.map((r) => r.external_id.slice(-1)), ['1', '2', '4']);
  assert.equal(items[2].title, '(无标题)');
  const one = await getItem(pool, items[0].uid);
  assert.equal(one.source.kind, 'lark');
  assert.equal(one.meta.dueAt, '2026-01-01T00:00:00.000Z');
  const calls = f.calls();
  assert.deepEqual(calls[0].slice(0, 6), ['api', 'GET', '/open-apis/task/v2/tasks', '--as', 'user', '--format']);
  assert.equal(JSON.parse(calls[1].at(-1)).page_token, 'pt_2');
  const again = await runSourceBatch(pool, src.id, { adapters });
  assert.deepEqual(again.created, []);
  const lists = f.calls().filter((c) => c[2] === '/open-apis/task/v2/tasks');
  assert.equal(lists.length, 4);
  assert.equal(JSON.parse(lists[2].at(-1)).page_token, undefined);
});

test('Feishu: broken page discards the batch; auth error parks the source', { skip }, async () => {
  const { f, adapters, source } = larkSetup();
  const src = await source();
  for (const page2 of [{ stdout: { code: 0, data: { has_more: true, items: [] } } }, { raw: '{"code":0,"data":' }, { stdout: { code: 1470400, msg: 'internal error' } }]) {
    f.set({ '': { stdout: LARK.page1 }, pt_2: page2 });
    const result = await runSourceBatch(pool, src.id, { adapters });
    assert.equal(result.status, 'failed');
  }
  assert.deepEqual(await itemsOf(src.id), []);
  assert.equal((await sourceRow(src.id)).cursor, null);
  f.set({ '': { exit: 1, stdout: { code: 99991677, msg: 'user access token expired' } } });
  const auth = await runSourceBatch(pool, src.id, { adapters });
  assert.equal(auth.status, 'auth_required');
  assert.equal((await sourceRow(src.id)).state, 'auth_required');
});

const GUID = '22222222-aaaa-4bbb-8ccc-000000000001';
const CREATED_MS = Date.parse('2026-01-05T10:00:00+08:00');
const local = (ms) => { const d = new Date(ms); const p = (n) => String(n).padStart(2, '0'); return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()); };
const contextScenario = () => ({
  '': { stdout: { code: 0, data: { has_more: false, items: [{ guid: GUID, summary: '@张三（工程） 帮忙看看订单页-支付按钮点击无响应的原因\n[图片]', completed_at: '0', url: 'https://applink.feishu.cn/client/todo/detail?guid=' + GUID }] } } },
  ['/open-apis/task/v2/tasks/' + GUID]: { stdout: { ok: true, data: { task: { guid: GUID, created_at: String(CREATED_MS), origin: { refer_resources: [{ type: 'message', source_message: { message_id: '1', content: '<p><at user_id="1">@张三（工程）</at> 帮忙看看订单页-支付按钮点击无响应的原因</p><figure><img src="x"/></figure>' } }] } } } } },
  '+messages-search': { stdout: { ok: true, data: { messages: [{ message_id: 'om_1', chat_id: 'oc_1', chat_name: '运维群', create_time: local(CREATED_MS - 60000), content: '@张三（工程） 帮忙看看订单页-支付按钮点击无响应的原因 ![Image](img_1)' }] } } },
  '+chat-messages-list': { stdout: { ok: true, data: { messages: [{ create_time: local(CREATED_MS), sender: { name: '李四' }, content: '是昨天上线导致的吗' }] } } },
  '/open-apis/task/v2/comments': { stdout: { ok: true, data: { items: [] } } },
});
const flowOf = async (uid) => (await pool.query('select f.policy_type, p.workspace_path, p.permission from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id left join tb_tf_plain_config p on p.work_item_id = w.id where w.uid = $1', [uid])).rows[0];

test('Feishu title drops leading mentions and image placeholders', () => {
  assert.equal(cleanTitle('@果冻（高祥栋）  果冻，辛苦看看原因\n[图片]'), '果冻，辛苦看看原因');
  assert.equal(cleanTitle('整理周报'), '整理周报');
});

test('Feishu: a new task carries its chat context and enters triage; confirming the type starts that flow', { skip }, async () => {
  const { f, adapters, source } = larkSetup();
  const src = await source();
  f.set(contextScenario());
  const result = await runSourceBatch(pool, src.id, { adapters, intakeDir: '/tmp', now: new Date(CREATED_MS + 60000) });
  assert.equal(result.status, 'ok');
  assert.equal(result.triaged.length, 1);
  const [card] = await itemsOf(src.id);
  const item = await getItem(pool, card.uid);
  assert.equal(item.title, '帮忙看看订单页-支付按钮点击无响应的原因');
  assert.match(item.description, /## 来源上下文/);
  assert.match(item.description, /群聊 「运维群」/);
  assert.match(item.description, /李四：是昨天上线导致的吗/);
  assert.doesNotMatch(item.description, /上下文获取不完整/);
  assert.equal(item.stage, 'triage');
  assert.equal(item.runState, 'queued');
  assert.deepEqual(await flowOf(card.uid), { policy_type: 'intake', workspace_path: '/tmp', permission: 'read-only' });

  const { rows: [exec] } = await pool.query('select e.id, e.uid, e.work_item_id from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id where w.uid = $1', [card.uid]);
  await pool.query("update tb_tf_execution set status = 'succeeded', ended_at = now() where id = $1", [exec.id]);
  await pool.query("insert into tb_tf_report (uid, work_item_id, execution_id, spec_version, stage, turn, kind, payload) values ($1, $2, $3, 0, 'triage', 1, 'triage', $4)",
    [randomUUID(), exec.work_item_id, exec.id, JSON.stringify({ oneLiner: '订单页支付按钮无响应', overview: '提出人：运维群。现象：点击支付无响应。待我决定：是否按缺陷处理。', suggestedType: 'bug', reason: '线上功能异常' })]);
  await transaction(pool, (client) => settleFlowTx(client, { executionId: exec.id, executionUid: exec.uid, workItemId: exec.work_item_id, status: 'succeeded' }));
  const parked = await getItem(pool, card.uid);
  assert.equal(parked.title, '订单页支付按钮无响应');
  assert.equal(parked.runState, 'needs_input');
  assert.match(parked.description, /^提出人：运维群[\s\S]*---\n## 来源上下文/);
  const entry = (await listInbox(pool)).open.find((i) => i.item.id === card.uid);
  assert.equal(entry.kind, 'decision');
  assert.match(entry.question, /^确认分诊：订单页支付按钮无响应/);
  assert.deepEqual(entry.options.map((o) => o.id), ['bug', 'requirement', 'troubleshoot', 'general', 'archive']);
  assert.equal(entry.options[0].basis, '线上功能异常');

  const decided = await decideInteraction(pool, { interactionId: entry.id, expectedVersion: parked.version, optionId: 'troubleshoot' });
  assert.equal(decided.status, 'answered');
  assert.ok(decided.executionId);
  const started = await getItem(pool, card.uid);
  assert.equal(started.stage, 'investigate');
  assert.equal(started.runState, 'queued');
  assert.deepEqual(await flowOf(card.uid), { policy_type: 'troubleshoot', workspace_path: '/tmp', permission: null });
  assert.equal((await listInbox(pool)).open.filter((i) => i.item.id === card.uid).length, 0);
});

test('Feishu: a card pulled before triage existed is enriched and triaged on the next pull, once', { skip }, async () => {
  const { f, adapters, source } = larkSetup();
  const src = await source();
  f.set(contextScenario());
  const bare = { lark: (args) => adapters.lark(args) };
  const first = await runSourceBatch(pool, src.id, { adapters: bare, intakeDir: '/tmp' });
  assert.equal(first.created.length, 1);
  assert.deepEqual(first.triaged, []);
  const [card] = await itemsOf(src.id);
  assert.equal((await getItem(pool, card.uid)).description, '');
  const second = await runSourceBatch(pool, src.id, { adapters, intakeDir: '/tmp' });
  assert.deepEqual(second.created, []);
  assert.deepEqual(second.triaged, [card.uid]);
  assert.match((await getItem(pool, card.uid)).description, /## 来源上下文/);
  const third = await runSourceBatch(pool, src.id, { adapters, intakeDir: '/tmp' });
  assert.deepEqual(third.triaged, []);
});

test('Feishu: context lookup failures are recorded without failing the batch', { skip }, async () => {
  const { f, adapters, source } = larkSetup();
  const src = await source();
  const scenario = contextScenario();
  delete scenario['+messages-search'];
  f.set(scenario);
  const result = await runSourceBatch(pool, src.id, { adapters, intakeDir: '/tmp' });
  assert.equal(result.status, 'ok');
  const [card] = await itemsOf(src.id);
  assert.match((await getItem(pool, card.uid)).description, /上下文获取不完整：定位原消息/);
});

test('registerSources exposes create, run, list and resume', { skip }, async () => {
  const { f, adapters } = pmSetup();
  const routes = registerSources([], { pool, adapters });
  const server = createServer((req, res) => {
    const path = new URL(req.url, 'http://local').pathname;
    const route = matchRoute(routes, path);
    if (!route) return res.writeHead(404).end();
    route.handler(req, res);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + server.address().port + '/api/task-flow/v1/sources';
  const call = async (path, body) => {
    const res = await fetch(base + path, { method: body === undefined ? 'GET' : 'POST', headers: { 'content-type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: res.status, body: await res.json() };
  };
  try {
    const created = await call('', { kind: 'pm', name: 'http-pm', config: { start: '2026-01-01', end: '2026-01-04' } });
    assert.equal(created.status, 201);
    assert.equal((await call('', { kind: 'pm', name: 'http-pm' })).status, 409);
    assert.equal((await call('', { kind: 'pm', name: 'bad', config: { script: '/bin/sh' } })).status, 400);
    f.set({ [RANGE]: pull([pmItem(1001)]) });
    const run = await call('/' + created.body.source.id + '/run', {});
    assert.equal(run.status, 200);
    assert.equal(run.body.created.length, 1);
    const list = await call('');
    assert.equal(list.body.sources.find((s) => s.name === 'http-pm').state, 'idle');
    assert.equal((await call('/' + created.body.source.id + '/resume', {})).status, 409);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

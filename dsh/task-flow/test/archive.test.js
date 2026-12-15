import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, realpathSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { createRoutes } from '../src/api/routes.js';
import { connectionConfig, createPool } from '../src/core/db.js';
import { fireDueFlows, parkForInputTx } from '../src/core/flow.js';
import { transaction } from '../src/core/ledger.js';
import { migrate } from '../src/core/migrate.js';
import { getWorkspace } from '../src/workspace/index.js';
import { matchRoute } from './router.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
const root = realpathSync(mkdtempSync(join(tmpdir(), 'tf-archive-')));
const gitEnv = { ...process.env, GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com', GIT_CONFIG_NOSYSTEM: '1' };
let admin;
let pool;
let server;
let base;
let fake;

class FakeExecutor {
  constructor() { this.archived = []; this.fail = false; }
  async archiveSession(sessionId) {
    if (this.fail) throw new Error('session is active');
    this.archived.push(sessionId);
  }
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
const action = (body, headers) => call('/action', { body, headers });
const detail = async (id) => (await call('/items/' + id)).body;
const inboxFor = async (id) => (await call('/inbox')).body.open.filter((entry) => entry.item.id === id);
const flowCard = (title) => ({
  action: 'create',
  item: { title, description: '手工需求', prompt: '给订单列表加导出', source: { kind: 'manual' }, meta: {} },
  flow: { type: 'requirement' },
  plain: { workspacePath: '/tmp/tf-ws' },
});
const itemRow = (id) => pool.query('select id, version from tb_tf_work_item where uid = $1', [id]);

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query('create database ' + tempDb);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
  fake = new FakeExecutor();
  const routes = createRoutes({
    pool, ready: Promise.resolve(), health: async () => ({ ok: true }),
    dispatcher: { tick: async () => {}, cancel: () => {} }, executor: fake,
    workspaceConfig: { root, analysisDirs: [], gitlabScript: '', repoMap: {}, defaultBaseline: 'master' },
  });
  server = createServer((req, res) => {
    const route = matchRoute(routes, new URL(req.url, 'http://local').pathname);
    if (!route) { res.writeHead(404).end(); return; }
    route.handler(req, res).catch((error) => { console.error(error); res.writeHead(500).end(); });
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = 'http://127.0.0.1:' + server.address().port + '/api/task-flow/v1';
});

after(async () => {
  if (server) await new Promise((resolve) => server.close(resolve));
  await pool?.end();
  if (admin) {
    await admin.query('drop database if exists ' + tempDb + ' with (force)');
    await admin.end();
  }
});

test('archive hides the task from board and inbox, blocks mutations, and restore brings it back', { skip }, async () => {
  const created = await action(flowCard('归档测试'));
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  await transaction(pool, (client) => parkForInputTx(client, id, { reason: 'need-fact', resumeStage: 'analyze', question: '请补充基线' }));
  const parked = await detail(id);
  assert.equal(parked.item.runState, 'needs_input');
  assert.equal((await inboxFor(id)).length, 1);
  const interactionId = parked.flow.interactions.find((entry) => entry.status === 'open').id;

  const stale = await action({ action: 'archive', itemId: id, expectedVersion: parked.item.version - 1 });
  assert.equal(stale.status, 409);
  assert.equal(stale.body.error, 'version-conflict');

  const archived = await action({ action: 'archive', itemId: id, expectedVersion: parked.item.version });
  assert.equal(archived.status, 200, JSON.stringify(archived.body));
  assert.equal(archived.body.alreadyArchived, false);
  assert.ok(archived.body.item.archivedAt);
  assert.equal(archived.body.item.version, parked.item.version + 1);

  assert.ok(!(await call('/items')).body.items.some((item) => item.id === id));
  assert.deepEqual((await call('/items?archived=1')).body.items.map((item) => item.id), [id]);
  assert.equal((await inboxFor(id)).length, 0);
  const hidden = await detail(id);
  assert.equal(hidden.item.archivedAt, archived.body.item.archivedAt);
  assert.ok(hidden.history.events.some((event) => event.kind === 'item.archived'));

  for (const body of [
    { action: 'edit', itemId: id, expectedVersion: archived.body.item.version, patch: { title: '改名' } },
    { action: 'run', itemId: id, expectedVersion: archived.body.item.version },
    { action: 'decide', interactionId, expectedVersion: archived.body.item.version, text: '补充' },
  ]) {
    const res = await action(body, body.action === 'run' ? { 'idempotency-key': key() } : {});
    assert.equal(res.status, 409, body.action + ' ' + JSON.stringify(res.body));
    assert.equal(res.body.error, 'item-archived');
  }

  const again = await action({ action: 'archive', itemId: id, expectedVersion: archived.body.item.version });
  assert.equal(again.status, 200);
  assert.equal(again.body.alreadyArchived, true);
  assert.equal(again.body.item.version, archived.body.item.version);

  const restored = await action({ action: 'restore', itemId: id, expectedVersion: archived.body.item.version });
  assert.equal(restored.status, 200, JSON.stringify(restored.body));
  assert.equal(restored.body.restored, true);
  assert.equal(restored.body.item.archivedAt, null);
  assert.ok((await call('/items')).body.items.some((item) => item.id === id));
  assert.equal((await inboxFor(id)).length, 1);
});

test('archive refuses while an execution is active and succeeds after cancel', { skip }, async () => {
  const created = await action(flowCard('运行中删除'));
  const id = created.body.item.id;
  const started = await action({ action: 'run', itemId: id, expectedVersion: created.body.item.version }, { 'idempotency-key': key() });
  assert.equal(started.status, 202, JSON.stringify(started.body));
  const refused = await action({ action: 'archive', itemId: id, expectedVersion: started.body.version });
  assert.equal(refused.status, 409);
  assert.equal(refused.body.error, 'execution-active');
  const cancelled = await action({ action: 'cancel', itemId: id, expectedVersion: started.body.version });
  assert.equal(cancelled.status, 200, JSON.stringify(cancelled.body));
  const archived = await action({ action: 'archive', itemId: id, expectedVersion: cancelled.body.version ?? (await detail(id)).item.version });
  assert.equal(archived.status, 200, JSON.stringify(archived.body));
  assert.ok(archived.body.item.archivedAt);
});

test('an archived flow no longer starts from its schedule', { skip }, async () => {
  const active = await action(flowCard('计划 A'));
  const held = await action(flowCard('计划 B'));
  await pool.query("update tb_tf_flow set start_at = now() - interval '1 hour'");
  const archived = await action({ action: 'archive', itemId: held.body.item.id, expectedVersion: held.body.item.version });
  assert.equal(archived.status, 200);
  const fired = await fireDueFlows(pool, new Date());
  assert.deepEqual(fired.map((entry) => entry.itemId), [active.body.item.id]);
  assert.equal((await detail(held.body.item.id)).item.runState, 'draft');
});

test('cleanup preview reports real changes and removal deletes only the owned workspace', { skip }, async () => {
  const created = await action(flowCard('清理工作区'));
  const id = created.body.item.id;
  const taskDir = join(root, 'T-1');
  const repoDir = join(taskDir, 'alpha');
  mkdirSync(repoDir, { recursive: true });
  execFileSync('git', ['init', '-q', '-b', 'feature-T-1'], { cwd: repoDir, env: gitEnv });
  writeFileSync(join(repoDir, 'README'), 'base\n');
  execFileSync('git', ['add', 'README'], { cwd: repoDir, env: gitEnv });
  execFileSync('git', ['commit', '-q', '-m', 'init'], { cwd: repoDir, env: gitEnv });
  writeFileSync(join(repoDir, 'draft.txt'), '未提交\n');
  const { rows: [item] } = await itemRow(id);
  const { rows: [ws] } = await pool.query(
    "insert into tb_tf_workspace (uid, work_item_id, task_number, branch, real_path, state, dsh_workspace_id) values ($1, $2, 'T-1', 'feature-T-1', $3, 'ready', 'dsh-ws-1') returning id",
    [randomUUID(), item.id, taskDir],
  );
  await pool.query("insert into tb_tf_workspace_repo (workspace_id, repo, project_path, real_path, baseline, branch, state) values ($1, 'alpha', 'grp/alpha', $2, 'master', 'feature-T-1', 'ready')", [ws.id, repoDir]);

  const preview = await call('/items/' + id + '/cleanup');
  assert.equal(preview.status, 200, JSON.stringify(preview.body));
  assert.equal(preview.body.workspace.path, taskDir);
  assert.deepEqual(preview.body.workspace.repos, [{ repo: 'alpha', path: repoDir, dirty: 1, unpushed: 1 }]);
  assert.deepEqual(preview.body.sessions, []);

  const outside = realpathSync(mkdtempSync(join(tmpdir(), 'tf-outside-')));
  const link = join(root, 'link');
  symlinkSync(outside, link);
  let version = item.version;
  for (const [path, expected] of [[outside, 'path-escapes-root'], [link, 'path-escapes-root']]) {
    await pool.query('update tb_tf_workspace set real_path = $1 where id = $2', [path, ws.id]);
    const refused = await action({ action: 'archive', itemId: id, expectedVersion: version, cleanup: { workspace: true } });
    assert.equal(refused.status, 200, JSON.stringify(refused.body));
    assert.equal(refused.body.cleanup.workspace.ok, false);
    assert.equal(refused.body.cleanup.workspace.reason, expected);
    assert.ok(existsSync(outside));
    version = refused.body.item.version;
  }

  await pool.query('update tb_tf_workspace set real_path = $1 where id = $2', [taskDir, ws.id]);
  const removed = await action({ action: 'archive', itemId: id, expectedVersion: version, cleanup: { workspace: true } });
  assert.equal(removed.status, 200, JSON.stringify(removed.body));
  assert.equal(removed.body.cleanup.workspace.ok, true, JSON.stringify(removed.body.cleanup));
  assert.equal(existsSync(taskDir), false);
  assert.equal(existsSync(outside), true);
  assert.equal((await call('/items/' + id + '/cleanup')).body.workspace, null);
  assert.equal((await getWorkspace(pool, id)).state, 'removed');
});

test('session cleanup archives every managed session and reports failures', { skip }, async () => {
  const created = await action(flowCard('清理会话'));
  const id = created.body.item.id;
  const started = await action({ action: 'run', itemId: id, expectedVersion: created.body.item.version }, { 'idempotency-key': key() });
  assert.equal(started.status, 202);
  await pool.query("update tb_tf_execution set status = 'succeeded', session_id = 'session-a', ended_at = now() where work_item_id = (select id from tb_tf_work_item where uid = $1)", [id]);
  await pool.query("update tb_tf_plain_config set session_id = 'session-b' where work_item_id = (select id from tb_tf_work_item where uid = $1)", [id]);
  await pool.query("update tb_tf_work_item set run_state = 'done' where uid = $1", [id]);
  const version = (await detail(id)).item.version;

  fake.fail = true;
  const failed = await action({ action: 'archive', itemId: id, expectedVersion: version, cleanup: { session: true } });
  assert.equal(failed.status, 200, JSON.stringify(failed.body));
  assert.equal(failed.body.cleanup.session.ok, false);
  assert.deepEqual(failed.body.cleanup.session.failed.map((entry) => entry.id), ['session-a', 'session-b']);
  assert.ok(failed.body.item.archivedAt);

  fake.fail = false;
  const retried = await action({ action: 'archive', itemId: id, expectedVersion: failed.body.item.version, cleanup: { session: true } });
  assert.equal(retried.status, 200, JSON.stringify(retried.body));
  assert.equal(retried.body.cleanup.session.ok, true);
  assert.deepEqual(fake.archived, ['session-a', 'session-b']);
});

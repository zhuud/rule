import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { createRoutes } from '../src/api/routes.js';
import { connectionConfig, createPool } from '../src/core/db.js';
import { migrate } from '../src/core/migrate.js';
import { assertWorkItem } from '../src/core/schema.js';
import { reportTool } from '../src/core/tools.js';
import { createDelivery } from '../src/delivery/index.js';
import { Dispatcher } from '../src/executor/runner.js';
import { matchRoute } from './router.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
const work = realpathSync(mkdtempSync(join(tmpdir(), 'tf-delivery-')));
const home = join(work, 'home');
const gitEnv = { GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com', GIT_CONFIG_NOSYSTEM: '1', HOME: home };
const git = (cwd, ...args) => execFileSync('git', args, { cwd, env: { ...process.env, ...gitEnv }, encoding: 'utf8' }).trim();
let admin;
let pool;
let server;
let base;
let fake;
let dispatcher;
let delivery;
const sent = [];
let senderFails = false;

class FakeExecutor {
  constructor() { this.script = []; this.prompts = []; this.sessions = 0; }
  async ensureWorkspace() { return 'ws-1'; }
  async create() { this.sessions += 1; return 'session-' + this.sessions; }
  async setPermission() {}
  async selectModel() {}
  async prompt(sessionId, text) { this.prompts.push(text); return 'req'; }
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
  const res = await fetch(base + path, { method: body === undefined ? 'GET' : 'POST', headers: { 'content-type': 'application/json', ...headers }, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: res.status, body: await res.json() };
}
const action = (body, headers) => call('/action', { body, headers });
const detail = async (id) => (await call('/items/' + id)).body;
const run = async (id) => {
  const d = await detail(id);
  const r = await action({ action: 'run', itemId: id, expectedVersion: d.item.version }, { 'idempotency-key': 'k-' + randomUUID() });
  assert.ok([200, 202].includes(r.status), JSON.stringify(r.body));
  return r.body;
};

async function approveLocalChanges(id) {
  for (const approval of (await detail(id)).flow.interactions.filter((entry) => entry.action === 'localCommit' && entry.status === 'open')) {
    const { item } = await detail(id);
    const result = await action({ action: 'decide', interactionId: approval.id, expectedVersion: item.version, decision: 'approve' });
    assert.equal(result.status, 200, JSON.stringify(result.body));
  }
  await delivery.runItem(id);
}

function makeRepo(task, name) {
  const dir = join(work, task, name);
  mkdirSync(dir, { recursive: true });
  git(dir, 'init', '-q', '-b', 'master');
  writeFileSync(join(dir, 'README'), name + '\n');
  writeFileSync(join(dir, '.gitignore'), '*.ignored\n');
  git(dir, 'add', '.');
  git(dir, 'commit', '-q', '-m', 'init');
  const baseSha = git(dir, 'rev-parse', 'HEAD');
  git(dir, 'checkout', '-q', '-b', 'feature-' + task);
  return { name, dir, baseSha };
}

// 以 T06 的表结构登记一个已就绪的工作区
async function createTask(task, repoNames, actions) {
  const repos = repoNames.map((name) => makeRepo(task, name));
  const created = await action({
    action: 'create',
    item: { title: '订单导出 ' + task, description: '', prompt: '加导出', source: { kind: 'manual' }, meta: { taskNumber: task } },
    flow: { type: 'requirement', policy: { planApproval: false, actions } },
    plain: { workspacePath: join(work, task) },
  });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const id = created.body.item.id;
  const { rows: [ws] } = await pool.query(
    "insert into tb_tf_workspace (uid, work_item_id, task_number, branch, real_path, state) select $1, id, $2, $3, $4, 'ready' from tb_tf_work_item where uid = $5 returning id",
    [randomUUID(), task, 'feature-' + task, join(work, task), id],
  );
  for (const repo of repos) {
    await pool.query("insert into tb_tf_workspace_repo (workspace_id, repo, project_path, real_path, baseline, base_sha, branch, state) values ($1, $2, $3, $4, 'master', $5, $6, 'ready')",
      [ws.id, repo.name, 'grp/' + repo.name, repo.dir, repo.baseSha, 'feature-' + task]);
  }
  return { id, repos: Object.fromEntries(repos.map((r) => [r.name, r])) };
}

const specStep = (oneLiner) => async (binding) => { await reportTool(pool, binding, { kind: 'spec', spec: { oneLiner, overview: '导出 CSV', breakdown: [{ id: 'b1', content: '接口' }] } }); };

before(async () => {
  mkdirSync(home);
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query('create database ' + tempDb);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
  fake = new FakeExecutor();
  dispatcher = new Dispatcher({ pool, executor: fake, log: { warn() {} } });
  delivery = createDelivery({
    pool,
    config: {
      checks: { 'order-api': ['grep -q export api.txt'], 'order-web': ['test -f ok.txt && echo web-ok'], 'pay-api': ['test -f pay.txt'], stuck: ['echo still failing; exit 3'] },
      logDir: join(work, 'logs'), maxVerifyRounds: 2, checkTimeoutMs: 30000,
      feishu: { sender: 'task-flow-bot', receiver: 'ou_owner' }, env: gitEnv,
    },
    sender: { async send(message) { if (senderFails) throw new Error('lark-cli 退出码 1：network'); sent.push(message); } },
  });
  const routes = createRoutes({ pool, ready: Promise.resolve(), health: async () => ({ ok: true }), dispatcher: { tick: async () => {}, cancel() {} }, executor: fake, delivery: { ...delivery, runHostStages: async () => {} } });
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

test('two repos: verify fails then passes after rework, partial commit keeps receipt, retry only the rest, default result and notification', { skip }, async () => {
  const { id, repos } = await createTask('R100', ['order-api', 'order-web']);
  const api = repos['order-api'].dir;
  const web = repos['order-web'].dir;
  writeFileSync(join(api, 'notes.tmp'), '本人的草稿，不属于任务\n');
  await run(id);
  fake.script.push(specStep('订单导出'));
  await settle();
  let d = await detail(id);
  assert.equal(d.item.stage, 'implement');

  fake.script.push(async () => {
    writeFileSync(join(api, 'api.txt'), 'export csv\n');
    writeFileSync(join(web, 'button.txt'), 'export button\n');
  });
  await settle();
  d = await detail(id);
  assert.equal(d.flow.hostStage, 'verify');
  await delivery.runHostStages();
  d = await detail(id);
  assert.equal(d.item.stage, 'implement', 'failed check sends the task back to rework');
  assert.equal(d.item.runState, 'queued');
  const round1 = d.flow.delivery.runs[0];
  assert.equal(round1.status, 'failed');
  const webCheck = round1.checks.find((c) => c.repo === 'order-web');
  assert.equal(webCheck.exitCode, 1);
  assert.match(webCheck.command, /test -f ok.txt/);
  assert.match(webCheck.head, /^[0-9a-f]{40}$/);
  assert.match(webCheck.treeDigest, /^[0-9a-f]{40}$/);
  assert.equal(webCheck.log.bytes, readFileSync(webCheck.log.path).length);
  assert.equal(webCheck.log.sha256, createHash('sha256').update(readFileSync(webCheck.log.path)).digest('hex'));
  const apiChanges = round1.changes.find((c) => c.repo === 'order-api');
  assert.equal(apiChanges.baseSha, repos['order-api'].baseSha);
  assert.deepEqual(apiChanges.files.map((f) => f.path), ['api.txt']);
  assert.deepEqual(apiChanges.excluded, [{ path: 'notes.tmp', reason: 'pre-existing' }]);

  fake.script.push(async (binding) => {
    assert.equal(binding.stage, 'implement');
    writeFileSync(join(web, 'ok.txt'), 'ok\n');
    git(web, 'checkout', '-q', '-b', 'wrong-branch');
  });
  await settle();
  assert.match(fake.prompts.at(-1), /验证失败（第 1\/2 轮）order-web · test -f ok.txt/, 'failure evidence reaches the rework prompt');
  await delivery.runHostStages();
  assert.equal((await detail(id)).item.runState, 'awaiting_approval');
  await approveLocalChanges(id);
  d = await detail(id);
  assert.equal(d.flow.delivery.runs[0].status, 'passed');
  assert.equal(d.flow.delivery.runs[0].round, 2);
  assert.equal(d.item.runState, 'blocked');
  assert.equal(d.flow.blockReason, 'delivery-partial');
  const byTarget = (list) => Object.fromEntries(list.map((x) => [x.target, x]));
  let deliveries = byTarget(d.flow.delivery.deliveries);
  assert.equal(deliveries['order-api'].status, 'succeeded');
  assert.equal(deliveries['order-web'].status, 'failed');
  assert.equal(deliveries['order-web'].error.code, 'branch-mismatch');
  const apiCommit = deliveries['order-api'].receipt.commit;
  assert.equal(git(api, 'rev-parse', 'feature-R100'), apiCommit);
  assert.deepEqual(git(api, 'show', '--name-only', '--format=', apiCommit).split('\n'), ['api.txt'], 'only the attributed file is committed');
  assert.equal(git(api, 'status', '--porcelain'), '?? notes.tmp', 'the unrelated file stays untracked and untouched');
  assert.match(git(api, 'log', '-1', '--format=%B'), new RegExp('Task-Flow-Delivery: ' + deliveries['order-api'].id));
  assert.equal(d.item.result, undefined, 'no result while a selected delivery failed');

  git(web, 'checkout', '-q', 'feature-R100');
  await run(id);
  await delivery.runHostStages();
  d = await detail(id);
  deliveries = byTarget(d.flow.delivery.deliveries);
  assert.equal(d.item.runState, 'done', JSON.stringify(d.flow.blockReason));
  assert.equal(deliveries['order-api'].attempts, 1, 'completed receipt is kept, not retried');
  assert.equal(deliveries['order-api'].receipt.commit, apiCommit);
  assert.equal(deliveries['order-web'].attempts, 2);
  assert.equal(deliveries['order-web'].status, 'succeeded');
  assert.equal(git(api, 'rev-list', '--count', repos['order-api'].baseSha + '..feature-R100'), '1');

  const result = d.item.result;
  assert.equal(result.outputProfile, 'default');
  assert.deepEqual(result.outputSpec, { id: 'task-flow/default', version: 1 });
  assert.equal(result.oneLiner, '订单导出');
  assert.match(result.overview, /验证第 2 轮通过/);
  assert.equal(result.data.deliveries.length, 2);
  assert.equal(result.data.takeover.length, 2);
  const webTakeover = result.data.takeover.find((t) => t.repo === 'order-web');
  assert.equal(webTakeover.pushCommand, "git -C '" + web + "' push origin " + deliveries['order-web'].receipt.commit + ':refs/heads/feature-R100');
  assertWorkItem(d.item);
  assert.equal(d.item.progress.verification.length, 2);
  assert.ok(d.item.progress.changes[0].artifacts[0].digest.startsWith('sha256:'));

  const [message] = sent;
  assert.equal(sent.length, 1);
  assert.equal(message.receiver, 'ou_owner');
  assert.equal(message.sender, 'task-flow-bot');
  assert.match(message.messageId, /^[0-9a-f-]{36}$/);
  assert.match(message.text, /已完成：订单导出 R100/);
  assert.equal(d.flow.delivery.notifications[0].status, 'sent');
});

test('verification attempts are capped: exhausting rounds blocks the task', { skip }, async () => {
  const { id } = await createTask('R200', ['stuck']);
  await run(id);
  fake.script.push(specStep('卡住'));
  await settle();
  fake.script.push(async () => {});
  await settle();
  await delivery.runHostStages();
  fake.script.push(async () => {});
  await settle();
  await delivery.runHostStages();
  const d = await detail(id);
  assert.equal(d.item.runState, 'blocked');
  assert.equal(d.flow.blockReason, 'verify-exhausted');
  assert.deepEqual(d.flow.delivery.runs.map((r) => [r.round, r.status]), [[2, 'failed'], [1, 'failed']]);
  assert.equal(d.flow.delivery.deliveries.length, 0);
});

test('unknown delivery result parks for reconcile without replay; notification failure leaves delivery done; push refused with takeover', { skip }, async () => {
  const { id, repos } = await createTask('R300', ['pay-api']);
  const dir = repos['pay-api'].dir;
  await run(id);
  fake.script.push(specStep('支付导出'));
  await settle();
  fake.script.push(async () => { writeFileSync(join(dir, 'pay.txt'), 'pay\n'); });
  await settle();
  const crashed = randomUUID();
  await pool.query("insert into tb_tf_delivery (uid, work_item_id, action, target, version, status, attempts) select $1, id, 'localCommit', 'pay-api', 1, 'pending', 1 from tb_tf_work_item where uid = $2", [crashed, id]);

  await delivery.runHostStages();
  let d = await detail(id);
  assert.equal(d.item.runState, 'blocked');
  assert.equal(d.flow.blockReason, 'delivery-unknown');
  assert.equal(d.flow.delivery.deliveries[0].status, 'unknown');
  const head = git(dir, 'rev-parse', 'HEAD');
  assert.equal(head, repos['pay-api'].baseSha, 'nothing is replayed');

  await run(id);
  await delivery.runHostStages();
  d = await detail(id);
  assert.equal(d.flow.blockReason, 'delivery-unknown', 'rerunning the stage still refuses to replay an unknown result');
  assert.equal(git(dir, 'rev-parse', 'HEAD'), head);

  const unresolved = await action({ action: 'reconcile', itemId: id });
  assert.deepEqual(unresolved.body.reconciled.map((r) => [r.deliveryId, r.status]), [[crashed, 'unknown']]);
  const reconciled = await action({ action: 'reconcile', itemId: id, evidence: 'Old host stopped; test repository branch still at the baseline' });
  assert.equal(reconciled.status, 200, JSON.stringify(reconciled.body));
  assert.deepEqual(reconciled.body.reconciled.map((r) => [r.deliveryId, r.status]), [[crashed, 'failed']]);

  senderFails = true;
  await run(id);
  await delivery.runHostStages();
  await approveLocalChanges(id);
  await delivery.flushOutbox();
  await delivery.flushOutbox();
  d = await detail(id);
  assert.equal(d.item.runState, 'done', 'notification failure does not roll back delivery');
  assert.equal(d.flow.delivery.deliveries[0].status, 'succeeded');
  assert.equal(d.flow.delivery.deliveries[0].id, crashed, 'the same intent row is reused after reconcile');
  assert.equal(git(dir, 'rev-list', '--count', repos['pay-api'].baseSha + '..HEAD'), '1');
  const [note] = d.flow.delivery.notifications;
  assert.equal(note.status, 'unknown');
  assert.equal(note.attempts, 1);
  assert.match(note.error, /network/);
  const receipt = await action({ action: 'reconcileNotification', messageId: note.id, outcome: 'sent', evidence: 'Found the original message in the test receiver' });
  assert.equal(receipt.status, 200, JSON.stringify(receipt.body));
  assert.equal(receipt.body.notification.status, 'sent');
  assert.deepEqual(await delivery.flushOutbox(), [], 'receipted notification is never resent');

  const push = await action({ action: 'push', itemId: id });
  assert.equal(push.status, 409);
  assert.equal(push.body.error, 'capability-off');
  const [take] = push.body.takeover.repos;
  assert.equal(take.branch, 'feature-R300');
  assert.equal(take.commits.length, 1);
  assert.equal(take.pushCommand, "git -C '" + dir + "' push origin " + git(dir, 'rev-parse', 'HEAD') + ':refs/heads/feature-R300');
  assert.ok((await detail(id)).history.events.some((e) => e.kind === 'delivery.refused'));
  assert.ok(existsSync(join(work, 'logs', id)));
  const { body: cfg } = await call('/config');
  assert.equal(cfg.flow.capabilities.push, false);
});

test('even with auto configured, local delivery needs ownership approval of the verified parent and tree', { skip }, async () => {
  const { id, repos } = await createTask('R400', ['pay-api']);
  const { dir, baseSha } = repos['pay-api'];
  const approvals = async () => (await pool.query(
    "select i.uid, i.status, i.sha from tb_tf_interaction i join tb_tf_work_item w on w.id = i.work_item_id where w.uid = $1 and i.action = 'localCommit' order by i.id",
    [id],
  )).rows;
  const approve = async (interaction) => {
    const { item } = await detail(id);
    const result = await action({ action: 'decide', interactionId: interaction.uid, expectedVersion: item.version, decision: 'approve' });
    assert.equal(result.status, 200, JSON.stringify(result.body));
  };
  await run(id);
  fake.script.push(specStep('审批校验'));
  await settle();
  fake.script.push(async () => { writeFileSync(join(dir, 'pay.txt'), 'approved first tree\n'); });
  await settle();
  await delivery.runItem(id);
  const [legacy] = await approvals();
  assert.equal(git(dir, 'rev-parse', 'HEAD'), baseSha, 'default policy cannot attribute new files without owner evidence');
  assert.match(legacy.sha, /^sha256:[0-9a-f]{64}$/);
  await approve(legacy);
  await pool.query('update tb_tf_interaction set sha = null where uid = $1', [legacy.uid]);

  await delivery.runItem(id);
  assert.equal(git(dir, 'rev-parse', 'HEAD'), baseSha, 'legacy unbound approval did not commit');
  const [, first] = await approvals();
  assert.deepEqual([first.status, first.sha], ['open', legacy.sha]);
  await approve(first);
  writeFileSync(join(dir, 'pay.txt'), 'changed tree\n');
  await delivery.runItem(id);
  assert.equal(git(dir, 'rev-parse', 'HEAD'), baseSha, 'old tree approval did not commit the changed tree');
  const [, , changed] = await approvals();
  assert.equal(changed.status, 'open');
  assert.notEqual(changed.sha, first.sha);
  await approve(changed);
  await delivery.runItem(id);
  assert.equal((await detail(id)).item.runState, 'done');
  assert.equal(git(dir, 'show', 'HEAD:pay.txt'), 'changed tree');
  assert.equal(git(dir, 'rev-parse', 'HEAD^'), baseSha);
});

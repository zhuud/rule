import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createPlainItem, requestPlainRun } from '../src/core/plain.js';
import { enqueueNotificationTx, flushOutbox, reconcileNotification } from '../src/delivery/outbox.js';
import { transaction } from '../src/core/ledger.js';
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { test } from 'node:test';
import { apply } from '../src/api/plugin.js';
import { connectionConfig, createPool } from '../src/core/db.js';

const isolated = process.env.TASK_FLOW_T08_REHEARSAL === '1' && process.env.TASK_FLOW_PG_HOST === '127.0.0.1'
  && process.env.TASK_FLOW_PG_PORT === '55440' && process.env.TASK_FLOW_PG_PASSWORD;

async function until(probe) {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    const result = await probe();
    if (result) return result;
    await delay(20);
  }
  assert.fail('Timed out waiting for active-host state');
}

test('T08 active-host connection loss is handled and a fresh host can acquire the lock', {
  skip: isolated ? false : 'Requires isolated loopback tf-t08 on port 55440 to terminate a database backend safely',
  timeout: 15000,
}, async (t) => {
  const workspacePath = mkdtempSync(join(tmpdir(), 'tf-t08-workspace-'));
  t.after(() => rmSync(workspacePath, { recursive: true, force: true }));
  const pool = createPool();
  const hosts = [];
  const warn = t.mock.method(console, 'warn', () => {});
  const warnings = (text) => warn.mock.calls.some(({ arguments: args }) => String(args[0]).includes(text));
  const receipt = Promise.withResolvers();
  const calls = [];
  function host() {
    const dispose = [];
    hosts.push(dispose);
    apply({
      effect(fn) { dispose.push(fn()); },
      webServer: { register() { return () => {}; } },
      workspaceRegistry: { async create() { return { id: 't08-workspace' }; } },
      typertGateway: {
        async invoke({ method }) {
          calls.push(method);
          if (method === 'create') return { sessionId: 't08-session' };
          if (method === 'rename') return {};
          if (method === 'prompt') return receipt.promise;
          if (method === 'list') return { items: [{ sessionId: 't08-session', running: false }] };
          assert.fail('Unexpected fake gateway method: ' + method);
        },
        async stream() {
          return (async function* () {
            yield { records: [{ event: { type: 'turn/end', time: Date.now(), data: { reason: { kind: 'completed' } } } }] };
          })();
        },
      },
    });
    return dispose;
  }
  const locks = async () => (await pool.query("select pid from pg_locks where database = (select oid from pg_database where datname = current_database()) and locktype = 'advisory' and granted and (classid::bigint << 32 | objid::bigint) = hashtextextended('task-flow:active-host', 0)")).rows;
  const close = async (host) => { for (const dispose of host.splice(0).reverse()) await dispose(); };
  try {
    const original = host();
    const pid = await until(async () => (await locks())[0]?.pid);
    const standby = host();
    await until(() => warnings('another host holds the dispatcher lock'));
    assert.deepEqual(await locks(), [{ pid }]);
    const { item } = await createPlainItem(pool, { title: 'T08 lost receipt', prompt: 'offline recovery' }, { workspacePath });
    await requestPlainRun(pool, { itemId: item.id, expectedVersion: item.version, idempotencyKey: randomUUID() });
    const state = async () => (await pool.query("select e.uid, e.status, e.report, i.status as send, i.result from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id join tb_tf_intent i on i.execution_id = e.id and i.kind = 'session.send' where w.uid = $1", [item.id])).rows;
    await until(async () => {
      const [run] = await state();
      assert.notEqual(run?.status, 'failed', run?.report?.detail ?? run?.report?.reason);
      return calls.includes('prompt');
    });
    const [before] = await state();
    assert.deepEqual([before.status, before.send], ['running', 'sent']);
    assert.equal((await pool.query('select pg_terminate_backend($1, 1000) as terminated', [pid])).rows[0].terminated, true);
    await until(() => warnings('active host lost:'));
    assert.deepEqual(await locks(), []);
    await close(standby);
    host();
    const successor = await until(async () => (await locks())[0]?.pid);
    assert.notEqual(successor, pid);
    assert.deepEqual(await locks(), [{ pid: successor }]);
    const reconciled = await until(async () => {
      const rows = await state();
      return rows[0]?.status === 'failed' && rows;
    });
    assert.equal(reconciled.length, 1);
    assert.equal(reconciled[0].uid, before.uid);
    assert.deepEqual([reconciled[0].send, reconciled[0].report.reason, reconciled[0].result.observedStatus], ['unknown', 'needs-reconcile', 'unknown']);
    assert.match(before.result.requestId, /^task-flow-[a-f0-9-]{36}$/);
    assert.equal(reconciled[0].result.requestId, before.result.requestId);
    receipt.resolve({});
    await close(original);
    assert.deepEqual(await state(), reconciled, 'late prompt receipt cannot overwrite the successor state');
    assert.equal(calls.filter((method) => method === 'prompt').length, 1);
    assert.equal(calls.filter((method) => method === 'create').length, 1);
    assert.ok(calls.includes('list'), 'successor observed the existing session');
    t.diagnostic('One lock and one attempt; successor observed the lost prompt receipt without replay; old callback could not settle it');
  } finally {
    receipt.resolve({});
    for (const instance of hosts.reverse()) await close(instance);
    await pool.end();
  }
});

const skip = isolated ? false : 'Requires isolated loopback tf-t08 on port 55440';

async function note(pool, item, label) {
  return transaction(pool, async (client) => {
    const { rows: [row] } = await client.query('select id from tb_tf_work_item where uid = $1', [item.id]);
    return enqueueNotificationTx(client, row.id, item.version, {
      dedupeKey: randomUUID(), body: label, feishu: { receiver: 'offline-fixture' },
    });
  });
}

test('T08 lost notification receipt parks after one send and can be manually confirmed', { skip }, async () => {
  const pool = createPool();
  try {
    const { item } = await createPlainItem(pool, { title: 'T08 notification', prompt: 'offline' }, {});
    const { uid } = await note(pool, item, 'fake message');
    const delivered = [];
    const sender = { async send({ messageId }) { delivered.push(messageId); throw new Error('receipt lost after acceptance'); } };
    assert.deepEqual(await flushOutbox(pool, sender), [{ messageId: uid, status: 'unknown', error: 'receipt lost after acceptance' }]);
    assert.deepEqual(await flushOutbox(pool, sender), []);
    const result = await reconcileNotification(pool, { messageId: uid, outcome: 'sent', evidence: 'Observed in fake receiver' });
    assert.equal(result.status, 'sent');
    assert.deepEqual(await flushOutbox(pool, sender), []);
    assert.deepEqual(delivered, [uid]);
    assert.equal((await pool.query('select attempts from tb_tf_outbox where uid = $1', [uid])).rows[0].attempts, 1);
  } finally { await pool.end(); }
});

const repo = new URL('../', import.meta.url);
const compose = (args, options) => execFileSync('docker', ['compose', '-p', 'tf-t08', '-f', 'docker/compose.yml', 'exec', '-T', 'postgres', ...args], { cwd: repo, timeout: 15000, ...options });
const sha256 = (value) => createHash('sha256').update(value).digest('hex');
const tables = ['work_item', 'plain_config', 'execution', 'intent', 'delivery', 'outbox', 'event'];
async function snapshot(pool) {
  const values = {};
  for (const table of tables) {
    values[table] = (await pool.query('select row_to_json(r)::text as value from tb_tf_' + table + ' r order by r.id')).rows.map((row) => row.value);
  }
  return values;
}

test('T08 custom dump and manifest restore complete ledger values and unsettled records', { skip, timeout: 25000 }, async (t) => {
  const config = connectionConfig();
  const pool = createPool(config);
  const restoredName = 'tf_t08_restore_' + randomUUID().replaceAll('-', '').slice(0, 12);
  const dir = mkdtempSync(join(tmpdir(), 'tf-t08-'));
  let restored;
  try {
    const { item } = await createPlainItem(pool, { title: 'T08 restore fixture', prompt: 'offline backup' }, {});
    await requestPlainRun(pool, { itemId: item.id, expectedVersion: item.version, idempotencyKey: randomUUID() });
    await note(pool, item, 'pending fixture');
    await pool.query("insert into tb_tf_delivery (uid, work_item_id, action, target, version, status, attempts) select $1, id, 'localCommit', 'offline-a', 1, 'pending', 1 from tb_tf_work_item where uid = $2", [randomUUID(), item.id]);
    await pool.query("insert into tb_tf_delivery (uid, work_item_id, action, target, version, status, attempts, error) select $1, id, 'localCommit', 'offline-b', 1, 'unknown', 1, $3 from tb_tf_work_item where uid = $2", [randomUUID(), item.id, { reason: 'lost-result' }]);
    const before = await snapshot(pool);
    const states = (table) => before[table].map((row) => JSON.parse(row).status ?? JSON.parse(row).run_state);
    assert.ok(states('execution').includes('pending') && states('execution').includes('failed'));
    assert.ok(states('intent').includes('unknown') && states('intent').includes('pending'));
    assert.deepEqual(states('delivery').sort(), ['pending', 'unknown']);
    assert.ok(states('outbox').includes('pending') && states('outbox').includes('sent'));
    const dumpPath = join(dir, 'task-flow.dump');
    const dump = compose(['pg_dump', '-U', config.user, '-Fc', config.database]);
    assert.equal(dump.subarray(0, 5).toString(), 'PGDMP');
    writeFileSync(dumpPath, dump);
    const digest = sha256(JSON.stringify(before));
    const counts = Object.fromEntries(tables.map((table) => [table, before[table].length]));
    const manifest = { artifact: 'task-flow.dump', bytes: dump.length, sha256: sha256(dump), ledgerSha256: digest, counts };
    const manifestPath = join(dir, 'manifest.json');
    writeFileSync(manifestPath, JSON.stringify(manifest));
    const saved = JSON.parse(readFileSync(manifestPath, 'utf8'));
    const artifact = readFileSync(dumpPath);
    assert.equal(artifact.length, saved.bytes);
    assert.equal(sha256(artifact), saved.sha256);
    await pool.query('create database ' + restoredName);
    compose(['pg_restore', '--exit-on-error', '-U', config.user, '-d', restoredName], { input: artifact });
    restored = createPool({ ...config, database: restoredName });
    const after = await snapshot(restored);
    assert.deepEqual(after, before);
    assert.equal(sha256(JSON.stringify(after)), saved.ledgerSha256);
    t.diagnostic('T08 backup manifest: ' + JSON.stringify(saved));
  } finally {
    await restored?.end();
    await pool.query('drop database if exists ' + restoredName + ' with (force)');
    await pool.end();
    rmSync(dir, { recursive: true, force: true });
  }
});

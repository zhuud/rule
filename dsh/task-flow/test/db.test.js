import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { connectionConfig, createPool, probeDatabase } from '../src/core/db.js';
import { listMigrations, migrate } from '../src/core/migrate.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
let admin;
let pool;

before(async () => {
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query(`create database ${tempDb}`);
  pool = createPool({ ...connectionConfig(), database: tempDb });
});

after(async () => {
  await pool?.end();
  if (admin) {
    await admin.query(`drop database if exists ${tempDb} with (force)`);
    await admin.end();
  }
});

test('connects to PostgreSQL 18', { skip }, async () => {
  const health = await probeDatabase(pool);
  assert.equal(health.ok, true);
  assert.match(health.version, /^18\./);
  assert.equal(health.database, tempDb);
});

test('reads back a write in a temporary database', { skip }, async () => {
  await pool.query('create table tb_tf_probe (id bigint generated always as identity primary key, uid uuid not null, note text not null)');
  const uid = randomUUID();
  await pool.query('insert into tb_tf_probe (uid, note) values ($1, $2)', [uid, 'p0']);
  const { rows } = await pool.query('select note from tb_tf_probe where uid = $1', [uid]);
  assert.deepEqual(rows, [{ note: 'p0' }]);
});

test('migration runner is idempotent on the reserved layout', { skip }, async () => {
  const names = await listMigrations();
  assert.ok(names.every((name) => /^\d{4}_/.test(name)));
  await migrate(pool);
  assert.deepEqual(await migrate(pool), []);
});

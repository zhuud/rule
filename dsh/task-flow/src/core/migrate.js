import { readdir, readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const MIGRATIONS = fileURLToPath(new URL('../../migrations/', import.meta.url));
const NAME = /^(\d{4})_[a-z0-9_]+\.sql$/;

export async function listMigrations(dir = MIGRATIONS) {
  return (await readdir(dir)).filter((name) => NAME.test(name)).sort();
}

export async function migrate(pool, dir = MIGRATIONS) {
  await pool.query(`create table if not exists tb_tf_schema_migration (
    id bigint generated always as identity primary key,
    name text not null,
    applied_at timestamptz not null default now(),
    constraint uniq_tf_schema_migration_name unique (name)
  )`);
  const applied = new Set((await pool.query('select name from tb_tf_schema_migration')).rows.map((row) => row.name));
  const done = [];
  for (const name of await listMigrations(dir)) {
    if (applied.has(name)) continue;
    const sql = await readFile(new URL(name, `file://${dir}/`), 'utf8');
    const client = await pool.connect();
    try {
      await client.query('begin');
      await client.query(sql);
      await client.query('insert into tb_tf_schema_migration (name) values ($1)', [name]);
      await client.query('commit');
      done.push(name);
    } catch (error) {
      await client.query('rollback');
      throw error;
    } finally {
      client.release();
    }
  }
  return done;
}

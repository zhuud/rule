import pg from 'pg';

export function connectionConfig(env = process.env) {
  const password = env.TASK_FLOW_PG_PASSWORD;
  if (!password) throw new Error('TASK_FLOW_PG_PASSWORD is not set');
  return {
    host: env.TASK_FLOW_PG_HOST || '127.0.0.1',
    port: Number(env.TASK_FLOW_PG_PORT || 55432),
    user: env.TASK_FLOW_PG_USER || 'taskflow',
    database: env.TASK_FLOW_PG_DATABASE || 'taskflow',
    password,
    connectionTimeoutMillis: 3000,
  };
}

export function createPool(config = connectionConfig()) {
  const pool = new pg.Pool({ max: 4, ...config });
  pool.on('error', (error) => console.warn('[task-flow] idle database connection lost:', error.message));
  return pool;
}

export async function probeDatabase(pool) {
  const started = Date.now();
  try {
    const { rows } = await pool.query("select current_setting('server_version') as version, current_database() as database");
    return { ok: true, version: rows[0].version, database: rows[0].database, latencyMs: Date.now() - started };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

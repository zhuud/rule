// Host-owned SQL uses the advisory lock's connection, so a disconnected generation cannot write through the pool.
export function hostFence(client, signal) {
  let tail = Promise.resolve();
  const query = async (...args) => {
    signal.throwIfAborted();
    return client.query(...args);
  };
  const connect = async () => {
    signal.throwIfAborted();
    const previous = tail;
    let release;
    tail = new Promise((resolve) => { release = resolve; });
    await previous;
    if (signal.aborted) { release(); signal.throwIfAborted(); }
    return { query, release };
  };
  const pool = {
    connect,
    async query(...args) {
      const connection = await connect();
      try { return await connection.query(...args); } finally { connection.release(); }
    },
  };
  return {
    pool,
    signal,
    async checkpoint() {
      await pool.query('select 1');
      signal.throwIfAborted();
    },
  };
}

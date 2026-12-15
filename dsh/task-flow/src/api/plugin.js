import { readFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { connectionConfig, createPool, probeDatabase } from '../core/db.js';
import { migrate } from '../core/migrate.js';
import { hostFence } from '../core/host-fence.js';
import { LedgerError } from '../core/ledger.js';
import { DshSessionExecutor, createOwnerPeer } from '../executor/dsh-session.js';
import { Dispatcher } from '../executor/runner.js';
import { readJson, trusted, writeJson } from './http.js';
import { API_PREFIX, createRoutes } from './routes.js';
import { registerModelTools } from './model-tools.js';
import { registerSources } from '../sources/index.js';
import { loadWorkspaceConfig, registerWorkspace } from '../workspace/index.js';
import { createDelivery } from '../delivery/index.js';

export { API_PREFIX };
export const inject = ['webServer', 'typertGateway', 'workspaceRegistry', 'commands', 'agents'];

function createHostLifecycle({ holder, hostTick }) {
  const controller = new AbortController();
  const active = () => holder.recovered === true && holder.lockClient !== undefined && !controller.signal.aborted;
  let stopPromise;
  let recovering;
  let runningStages;
  let timer;
  const run = () => {
    if (!active()) return Promise.resolve();
    runningStages ??= holder.delivery.runHostStages().finally(() => { runningStages = undefined; });
    return runningStages;
  };
  const stop = (error) => {
    if (stopPromise) return stopPromise;
    controller.abort(new LedgerError(503, 'host-inactive'));
    clearTimeout(timer);
    const client = holder.lockClient;
    holder.lockClient = undefined;
    stopPromise = Promise.allSettled([holder.dispatcher?.stop(), recovering, runningStages]).then(() => client?.release(true));
    if (error) console.warn('[task-flow] active host lost:', error.message);
    return stopPromise;
  };
  const activate = (client, start) => {
    if (controller.signal.aborted) return false;
    holder.fence = hostFence(client, controller.signal);
    start(holder.fence);
    holder.lockClient = client;
    const loop = async () => {
      if (!active()) return;
      try { await run(); } catch (error) { if (active()) console.warn('[task-flow] host stages failed:', error); }
      if (active()) timer = setTimeout(loop, hostTick);
    };
    recovering = holder.delivery.recoverHostStages().then(() => {
      if (controller.signal.aborted) return;
      holder.recovered = true;
      holder.dispatcher.start();
      timer = setTimeout(loop, 0);
    });
    recovering.catch((error) => { if (!controller.signal.aborted) void stop(error); });
    return true;
  };
  return { active, activate, run, stop };
}

const pkg = JSON.parse(await readFile(new URL('../../package.json', import.meta.url), 'utf8'));

function optional(ctx, name) {
  try { return ctx.get(name) ?? undefined; } catch { return undefined; }
}

export function apply(ctx, config = {}) {
  let connection;
  let scopedConnection;
  if (typeof ctx.inject === 'function') {
    // Older hosts authenticate through connection alone, without the separate service.
    ctx.inject(['connection'], (scoped) => {
      scoped.effect(() => { connection = optional(scoped, 'connection'); return () => { connection = undefined; }; }, 'task-flow: connection');
    });
    ctx.inject(['connection', 'connection.authentication'], (scoped) => {
      scoped.effect(() => { scopedConnection = optional(scoped, 'connection'); return () => { scopedConnection = undefined; }; }, 'task-flow: connection with authentication');
    });
  }
  const peer = createOwnerPeer(ctx);
  const executor = new DshSessionExecutor({
    gateway: ctx.typertGateway,
    peer,
    workspaceRegistry: ctx.workspaceRegistry,
    agents: ctx.agents,
    commands: { async execute(sessionId, line, signal) {
      let agent = ctx.agents.get(sessionId);
      if (agent === undefined) {
        const resolved = await optional(ctx, 'sessionController')?.resolveAgent(sessionId);
        agent = resolved?.agent;
      }
      if (agent === undefined) throw new Error('session ' + sessionId + ' is not available');
      return (await ctx.commands.execute(agent, line, [], signal))?.result;
    } },
  });
  let pool;
  let databaseError = 'TASK_FLOW_PG_PASSWORD is not set';
  try {
    if (config.pgPasswordFile !== undefined) {
      databaseError = 'Could not read a non-empty password from pgPasswordFile';
      const password = readFileSync(config.pgPasswordFile, 'utf8').replace(/\r?\n$/, '');
      pool = createPool(connectionConfig({ ...process.env, TASK_FLOW_PG_PASSWORD: password }));
    } else if (process.env.TASK_FLOW_PG_PASSWORD) {
      pool = createPool();
    }
  } catch {
    pool = undefined;
  }
  const ready = pool ? migrate(pool) : Promise.resolve();
  ready.catch(() => {});

  const health = async () => ({
    ok: true,
    host: { plugin: pkg.name, version: pkg.version, pid: process.pid, node: process.version, profile: process.env.DSH_PROFILE ?? null },
    db: pool ? await probeDatabase(pool) : { ok: false, error: databaseError },
    dispatcher: { active: lifecycle.active() },
  });

  const guarded = (handler) => async (req, res) => {
    if (!trusted(req, scopedConnection ?? connection)) return writeJson(res, 403, { ok: false, error: 'forbidden' });
    try { await handler(req, res); } catch (error) {
      writeJson(res, 500, { ok: false, error: error instanceof Error ? error.message : String(error) });
    }
  };

  const attachments = () => optional(ctx, 'attachments');
  const holder = {};
  const hostTick = Number(process.env.TASK_FLOW_TICK_MS) || 15000;
  const lifecycle = createHostLifecycle({ holder, hostTick });
  ctx.inject?.(['tools'], (scoped) => {
    scoped.effect(() => registerModelTools(scoped.tools, () => lifecycle.active() ? holder.fence : undefined), 'task-flow: model tools');
  });
  const dispatcherProxy = {
    available: lifecycle.active,
    tick: () => lifecycle.active() ? holder.dispatcher?.tick() ?? Promise.resolve() : Promise.resolve(),
    cancel: (id) => lifecycle.active() && holder.dispatcher?.cancel(id),
  };
  const delivery = pool ? createDelivery({ pool }) : undefined;
  const worker = () => {
    if (!lifecycle.active()) throw new LedgerError(503, 'host-inactive');
    return holder.delivery;
  };
  const deliveryProxy = delivery && {
    takeover: delivery.takeover,
    requestPush: delivery.requestPush,
    runHostStages: lifecycle.run,
    reconcile: (itemId, evidence) => worker().reconcile(itemId, evidence),
    reconcileNotification: (args) => worker().reconcileNotification(args),
    flushOutbox: () => worker().flushOutbox(),
  };
  const routes = createRoutes({ pool, ready, health, guarded, dispatcher: dispatcherProxy, executor, attachments, delivery: deliveryProxy, workspaceConfig: loadWorkspaceConfig() });
  registerSources(routes, { pool, ready, guarded });
  registerWorkspace(routes, {
    pool, ready, guarded, config: loadWorkspaceConfig(), ensureWorkspace: (path, title) => executor.ensureWorkspace(path, title),
    hostFence: () => { worker(); return holder.fence; },
  });
  if (pool && process.env.TASK_FLOW_DISPATCHER !== '0') {
    ready.then(async () => {
      const client = await pool.connect();
      let activated = false;
      let connectionError;
      client.on('error', (error) => {
        connectionError = error;
        if (activated) void lifecycle.stop(error).catch((cause) => console.warn('[task-flow] shutdown failed:', cause));
      });
      try {
        const { rows: [{ locked }] } = await client.query("select pg_try_advisory_lock(hashtextextended('task-flow:active-host', 0)) as locked");
        if (connectionError) throw connectionError;
        if (!locked) { console.warn('[task-flow] another host holds the dispatcher lock; scheduling disabled here'); return; }
        activated = lifecycle.activate(client, (fence) => {
          holder.dispatcher = new Dispatcher({ pool: fence.pool, checkpoint: fence.checkpoint, executor, attachments, tickMs: hostTick });
          holder.delivery = createDelivery({ pool: fence.pool, fence });
        });
      } finally {
        if (!activated) client.release(true);
      }
    }).catch((error) => console.warn('[task-flow] dispatcher not started', error));
  }
  if (process.env.TASK_FLOW_PROBES === '1') {
    routes.push({
      kind: 'exact',
      path: API_PREFIX + '/probe/session',
      handler: guarded(async (req, res) => {
        if (req.method !== 'POST') return writeJson(res, 405, { ok: false, error: 'method-not-allowed' });
        const body = await readJson(req);
        if (typeof body.workspacePath !== 'string' || typeof body.text !== 'string') return writeJson(res, 400, { ok: false, error: 'workspacePath and text are required' });
        worker();
        const { checkpoint } = holder.fence;
        await checkpoint();
        const workspaceId = await executor.ensureWorkspace(body.workspacePath, 'task-flow probe');
        await checkpoint();
        const sessionId = await executor.create({ workspaceId, title: body.title ?? 'task-flow probe', agentPreset: body.agentPreset, checkpoint });
        if (body.permission) {
          await checkpoint();
          await executor.setPermission(sessionId, body.permission);
        }
        const since = Date.now();
        await checkpoint();
        const requestId = await executor.prompt(sessionId, body.text);
        const end = await executor.waitForTurnEnd(sessionId, { since, timeoutMs: Math.min(Number(body.timeoutMs) || 180000, 600000) });
        writeJson(res, 200, { ok: true, workspaceId, sessionId, requestId, status: end.status, turnEnd: end.turnEnd ?? null, events: (end.events ?? []).filter((event) => (event.time ?? 0) >= since) });
      }),
    });
  }

  ctx.effect(() => {
    const disposers = routes.map((route) => ctx.webServer.register(route));
    let stopped;
    return () => {
      if (stopped) return stopped;
      for (const dispose of disposers) dispose();
      stopped = lifecycle.stop().then(() => pool?.end()).catch((error) => console.warn('[task-flow] shutdown failed', error));
      return stopped;
    };
  }, 'task-flow: routes');
}

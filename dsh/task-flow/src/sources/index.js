import { randomUUID } from 'node:crypto';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { createItemTx, transaction } from '../core/ledger.js';
import { startIntakeTx } from '../core/flow.js';
import { getSettings, normalizePlain } from '../core/plain.js';
import { assertNormalizedItem, SchemaError } from '../core/schema.js';
import { readJson, writeJson } from '../api/http.js';
import { createLarkAdapter } from './lark.js';
import { createPmAdapter } from './pm.js';
import { SourceError } from './runner.js';

export { SourceError } from './runner.js';
export { cleanTitle, createLarkAdapter, normalizeLarkTask } from './lark.js';
export { createPmAdapter, pmWindow } from './pm.js';

export const SOURCE_PREFIX = '/api/task-flow/v1/sources';
export const AUTH_REQUIRED_LABEL = '等待本人登录';
const KINDS = new Set(['pm', 'lark']);
const CONFIG_KEYS = { pm: ['start', 'end', 'reconcileHours'], lark: [] };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const DEFAULT_LEASE_MS = 30 * 60 * 1000;
const ENRICH_MAX = 20;
const CONTEXT_HEADING = '## 来源上下文';

// 分诊会话在分析目录里只读运行：默认与工作区根一致（~/AI/project）
export function intakeWorkspace(env = process.env) {
  const root = env.TASK_FLOW_INTAKE_DIR || env.TASK_FLOW_WORKSPACE_ROOT || '~/AI/project';
  return root.startsWith('~/') ? join(env.HOME || homedir(), root.slice(2)) : root;
}

export const defaultAdapters = () => ({ pm: createPmAdapter(), lark: createLarkAdapter() });

const STATE_LABELS = { idle: '空闲', running: '拉取中', auth_required: AUTH_REQUIRED_LABEL, failed: '失败' };

function toSource(row) {
  return {
    id: row.uid,
    kind: row.kind,
    name: row.name,
    config: row.config,
    cursor: row.cursor,
    state: row.state,
    stateLabel: STATE_LABELS[row.state],
    stateDetail: row.state_detail,
    lastRunAt: row.last_run_at?.toISOString() ?? null,
    lastSuccessAt: row.last_success_at?.toISOString() ?? null,
  };
}

function badRequest(code, detail = {}) {
  return new SourceError(code, code, { status: 400, ...detail });
}

export async function createSource(pool, { kind, name, config = {} }) {
  if (!KINDS.has(kind)) throw badRequest('invalid-source-kind');
  if (typeof name !== 'string' || !/^[\p{L}\p{N}._ -]{1,80}$/u.test(name)) throw badRequest('invalid-source-name');
  if (!config || typeof config !== 'object' || Array.isArray(config)) throw badRequest('invalid-source-config');
  const unknown = Object.keys(config).filter((key) => !CONFIG_KEYS[kind].includes(key));
  if (unknown.length > 0) throw badRequest('invalid-source-config', { fields: unknown });
  const { rows } = await pool.query(
    'insert into tb_tf_source (uid, kind, name, config) values ($1, $2, $3, $4) returning *',
    [randomUUID(), kind, name, config],
  );
  return toSource(rows[0]);
}

export async function listSources(pool) {
  const { rows } = await pool.query('select * from tb_tf_source order by id');
  return rows.map(toSource);
}

export async function resumeSource(pool, uid) {
  if (!UUID.test(uid ?? '')) throw new SourceError('source-not-found', 'source-not-found', { status: 404 });
  const { rows } = await pool.query(
    "update tb_tf_source set state = 'idle', state_detail = null, updated_at = now() where uid = $1 and state in ('auth_required', 'failed') returning *",
    [uid],
  );
  if (rows.length === 0) throw new SourceError('source-not-resumable', 'source-not-resumable', { status: 409 });
  return toSource(rows[0]);
}

async function claim(pool, uid, leaseMs) {
  const token = randomUUID();
  const { rows } = await pool.query(
    `update tb_tf_source set lease_token = $2, lease_until = now() + make_interval(secs => $3), state = 'running', last_run_at = now(), updated_at = now()
     where uid = $1 and state <> 'auth_required' and (lease_until is null or lease_until < now()) returning *`,
    [uid, token, leaseMs / 1000],
  );
  if (rows.length > 0) return { row: rows[0], token };
  const { rows: current } = await pool.query('select state from tb_tf_source where uid = $1', [uid]);
  if (current.length === 0) throw new SourceError('source-not-found', 'source-not-found', { status: 404 });
  return { skipped: current[0].state === 'auth_required' ? 'auth_required' : 'busy' };
}

async function release(pool, sourceId, token, state, detail) {
  await pool.query(
    'update tb_tf_source set state = $3, state_detail = $4, lease_token = null, lease_until = null, updated_at = now() where id = $1 and lease_token = $2',
    [sourceId, token, state, detail],
  );
}

function validateBatch(kind, items) {
  const unique = new Map();
  for (const raw of items) {
    const item = assertNormalizedItem(structuredClone(raw));
    if (item.source.kind !== kind) throw new SourceError('INVALID_RESPONSE', '条目来源类型与实例不符');
    if (!unique.has(item.source.externalId)) unique.set(item.source.externalId, item);
  }
  return [...unique.values()];
}

// 还没分诊过的已拉入卡片：未归档、草稿、无流程、从未执行
const UNTRIAGED = `select r.external_id, w.uid from tb_tf_source_receipt r join tb_tf_work_item w on w.id = r.work_item_id
  where r.source_id = $1 and r.external_id = any($2) and w.archived_at is null and w.run_state = 'draft' and w.stage = 'intake'
    and not exists (select 1 from tb_tf_flow f where f.work_item_id = w.id) and not exists (select 1 from tb_tf_execution e where e.work_item_id = w.id)`;

// 需要补上下文的条目：新条目与尚未分诊的旧卡，每批至多 ENRICH_MAX 条，其余下次拉取时补
async function enrichBatch(pool, row, adapter, items, now) {
  if (typeof adapter.enrich !== 'function') return new Map();
  const ids = items.map((item) => item.source.externalId);
  const { rows: known } = await pool.query('select external_id from tb_tf_source_receipt where source_id = $1 and external_id = any($2)', [row.id, ids]);
  const { rows: untriaged } = await pool.query(UNTRIAGED, [row.id, ids]);
  const skip = new Set(known.map((r) => r.external_id));
  for (const r of untriaged) skip.delete(r.external_id);
  const enriched = new Map();
  for (const item of items.filter((i) => !skip.has(i.source.externalId)).slice(0, ENRICH_MAX)) {
    enriched.set(item.source.externalId, (await adapter.enrich(item, now)).description);
  }
  return enriched;
}

const withContext = (description, context) => {
  const at = (description ?? '').indexOf(CONTEXT_HEADING);
  const own = (at >= 0 ? description.slice(0, at) : description ?? '').trim();
  return own ? own + '\n\n' + context : context;
};

async function commitBatch(pool, row, token, items, cursor, { enriched = new Map(), intakePlain } = {}) {
  return transaction(pool, async (client) => {
    const { rows: held } = await client.query('select id from tb_tf_source where id = $1 and lease_token = $2 for update', [row.id, token]);
    if (held.length === 0) throw new SourceError('LEASE_LOST', '批次领取已失效，整批丢弃');
    const created = [];
    const triaged = [];
    const { rows: untriaged } = enriched.size > 0 ? await client.query(UNTRIAGED, [row.id, [...enriched.keys()]]) : { rows: [] };
    const pending = new Map(untriaged.map((r) => [r.external_id, r.uid]));
    for (const item of items) {
      const context = enriched.get(item.source.externalId);
      const { rows: receipt } = await client.query(
        'insert into tb_tf_source_receipt (source_id, external_id, content_hash) values ($1, $2, $3) on conflict do nothing returning id',
        [row.id, item.source.externalId, item.source.contentHash ?? null],
      );
      if (receipt.length === 0) {
        const uid = pending.get(item.source.externalId);
        if (!uid || context === undefined || !intakePlain) continue;
        await client.query("update tb_tf_work_item set document = jsonb_set(document, '{description}', to_jsonb($2::text)) where uid = $1", [uid, withContext((await client.query("select document->>'description' as d from tb_tf_work_item where uid = $1", [uid])).rows[0].d, context)]);
        await startIntakeTx(client, uid, intakePlain);
        triaged.push(uid);
        continue;
      }
      const work = await createItemTx(client, context === undefined ? item : { ...item, description: withContext(item.description, context) });
      await client.query('update tb_tf_source_receipt set work_item_id = (select id from tb_tf_work_item where uid = $2) where id = $1', [receipt[0].id, work.id]);
      created.push(work.id);
      if (context !== undefined && intakePlain) {
        await startIntakeTx(client, work.id, intakePlain);
        triaged.push(work.id);
      }
    }
    await client.query(
      `update tb_tf_source set cursor = $2, state = 'idle', state_detail = null, lease_token = null, lease_until = null,
       last_success_at = now(), updated_at = now() where id = $1`,
      [row.id, cursor],
    );
    return { created, triaged };
  });
}

export async function runSourceBatch(pool, sourceUid, { adapters = defaultAdapters(), now = new Date(), full = false, leaseMs = DEFAULT_LEASE_MS, intakeDir = intakeWorkspace() } = {}) {
  if (!UUID.test(sourceUid ?? '')) throw new SourceError('source-not-found', 'source-not-found', { status: 404 });
  const claimed = await claim(pool, sourceUid, leaseMs);
  if (claimed.skipped) return { status: claimed.skipped, ...(claimed.skipped === 'auth_required' ? { stateLabel: AUTH_REQUIRED_LABEL } : {}) };
  const { row, token } = claimed;
  try {
    const adapter = adapters[row.kind];
    if (!adapter) throw new SourceError('CONFIG_ERROR', '未注册的来源类型 ' + row.kind);
    const batch = await adapter({ config: row.config, cursor: row.cursor, now, full });
    const items = validateBatch(row.kind, batch.items);
    const enriched = await enrichBatch(pool, row, adapter, items, now);
    const intakePlain = enriched.size > 0 && intakeDir ? normalizePlain({ workspacePath: intakeDir, permission: 'read-only', reuseSession: false }, await getSettings(pool), now) : undefined;
    const { created, triaged } = await commitBatch(pool, row, token, items, batch.cursor, { enriched, intakePlain });
    return { status: 'ok', seen: items.length, created, triaged, cursor: batch.cursor, stats: batch.stats ?? {} };
  } catch (error) {
    const code = error instanceof SourceError ? error.code : error instanceof SchemaError ? 'INVALID_RESPONSE' : 'INTERNAL';
    const detail = { code, message: String(error?.message ?? error).slice(0, 500), at: new Date().toISOString() };
    const state = code === 'AUTH_REQUIRED' ? 'auth_required' : 'failed';
    await release(pool, row.id, token, state, detail);
    return { status: state, ...(state === 'auth_required' ? { stateLabel: AUTH_REQUIRED_LABEL } : {}), error: detail };
  }
}

function fail(res, error) {
  if (error instanceof SourceError && error.detail?.status) return writeJson(res, error.detail.status, { ok: false, error: error.code, ...(error.detail.fields ? { fields: error.detail.fields } : {}) });
  if (error?.code === '23505') return writeJson(res, 409, { ok: false, error: 'source-exists' });
  if (error instanceof SyntaxError || error?.message === 'body-too-large') return writeJson(res, 400, { ok: false, error: 'bad-request' });
  throw error;
}

export function registerSources(routes, { pool, ready = Promise.resolve(), guarded = (handler) => handler, adapters = defaultAdapters() }) {
  const withDb = (handler) => guarded(async (req, res) => {
    if (!pool) return writeJson(res, 503, { ok: false, error: 'database-unavailable' });
    try {
      await ready;
      await handler(req, res);
    } catch (error) {
      fail(res, error);
    }
  });
  routes.push(
    {
      kind: 'exact',
      path: SOURCE_PREFIX,
      handler: withDb(async (req, res) => {
        if (req.method === 'GET') return writeJson(res, 200, { ok: true, sources: await listSources(pool) });
        if (req.method !== 'POST') return writeJson(res, 405, { ok: false, error: 'method-not-allowed' });
        writeJson(res, 201, { ok: true, source: await createSource(pool, await readJson(req)) });
      }),
    },
    {
      kind: 'prefix',
      path: SOURCE_PREFIX,
      handler: withDb(async (req, res) => {
        if (req.method !== 'POST') return writeJson(res, 405, { ok: false, error: 'method-not-allowed' });
        const [id, verb, ...rest] = new URL(req.url, 'http://local').pathname.slice(SOURCE_PREFIX.length + 1).split('/');
        if (rest.length > 0) return writeJson(res, 404, { ok: false, error: 'not-found' });
        if (verb === 'run') {
          const body = await readJson(req).catch(() => ({}));
          const result = await runSourceBatch(pool, decodeURIComponent(id), { adapters, full: body?.full === true });
          return writeJson(res, result.status === 'busy' ? 409 : 200, { ok: result.status === 'ok', ...result });
        }
        if (verb === 'resume') return writeJson(res, 200, { ok: true, source: await resumeSource(pool, decodeURIComponent(id)) });
        writeJson(res, 404, { ok: false, error: 'not-found' });
      }),
    },
  );
  return routes;
}

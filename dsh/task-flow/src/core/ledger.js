import { createHash, randomUUID } from 'node:crypto';
import { assertNormalizedItem, assertWorkItem } from './schema.js';

export const WORK_ITEM_SCHEMA = 'task-flow/work-item@1';
export const PAGE_MAX = 100;
const EDITABLE = ['title', 'description', 'prompt', 'type', 'meta'];
export const ACTIVE_RUN_STATES = new Set(['queued', 'running', 'stopping']);

export class LedgerError extends Error {
  constructor(status, code, detail = {}) {
    super(code);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value && typeof value === 'object') {
    return '{' + Object.keys(value).sort().filter((key) => value[key] !== undefined)
      .map((key) => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
  }
  return JSON.stringify(value);
}

export const requestHash = (value) => 'sha256:' + createHash('sha256').update(canonical(value)).digest('hex');

export async function transaction(pool, work) {
  const client = await pool.connect();
  try {
    await client.query('begin');
    const result = await work(client);
    await client.query('commit');
    return result;
  } catch (error) {
    await client.query('rollback').catch(() => {});
    throw error;
  } finally {
    client.release();
  }
}

export function toWorkItem(row, executions) {
  const doc = {
    schema: WORK_ITEM_SCHEMA,
    id: row.uid,
    version: row.version,
    runState: row.run_state,
    stage: row.stage,
    archivedAt: row.archived_at?.toISOString() ?? null,
    type: row.type,
    title: row.title,
    ...row.document,
    createdAt: row.created_at.toISOString(),
    updatedAt: row.updated_at.toISOString(),
  };
  if (executions) doc.executions = executions;
  return doc;
}

export const ITEM_COLUMNS = 'id, uid, title, type, run_state, stage, document, version, created_at, updated_at, archived_at';

function splitDocument(item) {
  const { type, title, ...rest } = item;
  return { type, title, document: rest };
}

export async function insertEvent(client, workItemId, kind, itemVersion, payload) {
  await client.query(
    'insert into tb_tf_event (uid, work_item_id, kind, item_version, payload) values ($1, $2, $3, $4, $5)',
    [randomUUID(), workItemId, kind, itemVersion, payload],
  );
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function assertUid(uid) {
  if (typeof uid !== 'string' || !UUID.test(uid)) throw new LedgerError(404, 'item-not-found');
}

export async function lockItemAnyVersion(client, uid) {
  assertUid(uid);
  const { rows } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where uid = $1 for update', [uid]);
  if (rows.length === 0) throw new LedgerError(404, 'item-not-found');
  return rows[0];
}

export async function lockItem(client, uid, expectedVersion) {
  assertUid(uid);
  if (!Number.isInteger(expectedVersion)) throw new LedgerError(400, 'expected-version-required');
  const { rows } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where uid = $1 for update', [uid]);
  if (rows.length === 0) throw new LedgerError(404, 'item-not-found');
  if (rows[0].version !== expectedVersion) {
    throw new LedgerError(409, 'version-conflict', { expectedVersion, currentVersion: rows[0].version });
  }
  if (rows[0].archived_at) throw new LedgerError(409, 'item-archived');
  return rows[0];
}

export async function createItemTx(client, input) {
  const normalized = assertNormalizedItem(structuredClone(input));
  const uid = randomUUID();
  const now = new Date();
  assertWorkItem({ schema: WORK_ITEM_SCHEMA, id: uid, version: 1, runState: 'draft', stage: 'intake', ...normalized, createdAt: now.toISOString(), updatedAt: now.toISOString() });
  const { type, title, document } = splitDocument(normalized);
  const { rows } = await client.query(
    `insert into tb_tf_work_item (uid, title, type, source_kind, source_external_id, task_number, document, created_at, updated_at)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $8) returning ${ITEM_COLUMNS}`,
    [uid, title, type, normalized.source.kind, normalized.source.externalId ?? null, normalized.meta.taskNumber ?? null, document, now],
  );
  await insertEvent(client, rows[0].id, 'item.created', 1, { source: normalized.source.kind });
  return toWorkItem(rows[0]);
}

export function createItem(pool, input) {
  return transaction(pool, (client) => createItemTx(client, input));
}

export async function editItem(pool, uid, expectedVersion, patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) throw new LedgerError(400, 'patch-required');
  const unknown = Object.keys(patch).filter((key) => !EDITABLE.includes(key));
  if (unknown.length > 0) throw new LedgerError(400, 'patch-field-not-editable', { fields: unknown });
  return transaction(pool, async (client) => {
    const row = await lockItem(client, uid, expectedVersion);
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'item-locked-by-execution', { runState: row.run_state });
    const current = toWorkItem(row);
    const next = { ...current, ...structuredClone(patch), version: row.version + 1, updatedAt: new Date().toISOString() };
    assertWorkItem(next);
    const { schema, id, version, runState, stage, createdAt, updatedAt, executions, ...item } = next;
    const { type, title, document } = splitDocument(item);
    const { rows } = await client.query(
      `update tb_tf_work_item set title = $2, type = $3, task_number = $4, document = $5, version = version + 1, updated_at = now()
       where id = $1 returning ${ITEM_COLUMNS}`,
      [row.id, title, type, item.meta?.taskNumber ?? null, document],
    );
    await insertEvent(client, row.id, 'item.edited', rows[0].version, { fields: Object.keys(patch) });
    return toWorkItem(rows[0]);
  });
}

async function findIntent(client, key) {
  const { rows } = await client.query(
    `select i.uid, i.request_hash, i.status, e.uid as execution_uid, w.uid as item_uid
     from tb_tf_intent i join tb_tf_work_item w on w.id = i.work_item_id left join tb_tf_execution e on e.id = i.execution_id
     where i.idempotency_key = $1`,
    [key],
  );
  return rows[0];
}

export async function requestRun(pool, { idempotencyKey, itemId, expectedVersion, prompt }) {
  assertIdempotencyKey(idempotencyKey);
  return transaction(pool, (client) => requestRunTx(client, { idempotencyKey, itemId, expectedVersion, prompt }));
}

export function assertIdempotencyKey(idempotencyKey) {
  if (typeof idempotencyKey !== 'string' || !/^[\x21-\x7e]{8,200}$/.test(idempotencyKey)) throw new LedgerError(400, 'idempotency-key-required');
}

export async function requestRunTx(client, { idempotencyKey, itemId, expectedVersion, prompt, trigger = 'manual', dueAt = null, reuseSessionId = null, guard }) {
  const hash = requestHash(trigger === 'manual' ? { action: 'run', itemId, expectedVersion, prompt } : { action: trigger, itemId, expectedVersion, prompt, dueAt });
  await client.query('select pg_advisory_xact_lock(hashtextextended($1, 0))', [idempotencyKey]);
  const existing = await findIntent(client, idempotencyKey);
  if (existing) {
    if (existing.request_hash !== hash) throw new LedgerError(409, 'idempotency-key-reused', { intentId: existing.uid });
    return { intentId: existing.uid, executionId: existing.execution_uid, itemId: existing.item_uid, status: existing.status, replayed: true };
  }
  const row = expectedVersion === undefined && ['schedule', 'stage', 'resume'].includes(trigger) ? await lockItemAnyVersion(client, itemId) : await lockItem(client, itemId, expectedVersion);
  if (row.archived_at) throw new LedgerError(409, 'item-archived');
  if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'execution-active', { runState: row.run_state });
  if (guard) await guard(client, row);
  const { rows: [{ next }] } = await client.query('select coalesce(max(attempt_no), 0) + 1 as next from tb_tf_execution where work_item_id = $1', [row.id]);
  const executionUid = randomUUID();
  const { rows: [execution] } = await client.query(
    'insert into tb_tf_execution (uid, work_item_id, attempt_no, stage, trigger_kind, due_at) values ($1, $2, $3, $4, $5, $6) returning id',
    [executionUid, row.id, next, row.stage, trigger, dueAt],
  );
  const intentUid = randomUUID();
  const { rows: [intent] } = await client.query(
    `insert into tb_tf_intent (uid, work_item_id, execution_id, kind, idempotency_key, request_hash, payload)
     values ($1, $2, $3, 'run', $4, $5, $6) returning id`,
    [intentUid, row.id, execution.id, idempotencyKey, hash, { itemId, expectedVersion: expectedVersion ?? null, prompt: prompt ?? null, trigger }],
  );
  const text = prompt ?? row.document.prompt ?? row.title;
  for (const [kind, payload] of [
    ['session.create', { title: row.title, stage: row.stage, ...(reuseSessionId ? { reuseSessionId } : {}) }],
    ['session.send', { text }],
  ]) {
    await client.query(
      `insert into tb_tf_intent (uid, work_item_id, execution_id, parent_id, kind, request_hash, payload)
       values ($1, $2, $3, $4, $5, $6, $7)`,
      [randomUUID(), row.id, execution.id, intent.id, kind, requestHash({ kind, payload }), payload],
    );
  }
  const { rows: [updated] } = await client.query(
    "update tb_tf_work_item set run_state = 'queued', version = version + 1, updated_at = now() where id = $1 returning version",
    [row.id],
  );
  await insertEvent(client, row.id, 'run.requested', updated.version, { intentId: intentUid, executionId: executionUid, attemptNo: next, trigger });
  return { intentId: intentUid, executionId: executionUid, itemId, status: 'pending', replayed: false, version: updated.version };
}

async function loadExecutions(db, workItemId) {
  const { rows: executions } = await db.query(
    'select id, uid, attempt_no, stage, status, session_id, turn from tb_tf_execution where work_item_id = $1 order by attempt_no',
    [workItemId],
  );
  const { rows: intents } = await db.query(
    'select uid, execution_id, kind, status from tb_tf_intent where work_item_id = $1 and execution_id is not null order by id',
    [workItemId],
  );
  return executions.map((row) => ({
    id: row.uid,
    attemptNo: row.attempt_no,
    stage: row.stage,
    status: row.status,
    sessionId: row.session_id,
    turn: row.turn,
    intents: intents.filter((intent) => intent.execution_id === row.id).map((intent) => ({ id: intent.uid, kind: intent.kind, status: intent.status })),
  }));
}

export async function getItem(pool, uid) {
  assertUid(uid);
  const { rows } = await pool.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where uid = $1', [uid]);
  if (rows.length === 0) throw new LedgerError(404, 'item-not-found');
  return toWorkItem(rows[0], await loadExecutions(pool, rows[0].id));
}

const encodeCursor = (id) => Buffer.from(String(id)).toString('base64url');

function decodeCursor(cursor) {
  if (cursor === undefined || cursor === null || cursor === '') return null;
  const text = Buffer.from(String(cursor), 'base64url').toString('utf8');
  if (!/^[1-9][0-9]{0,18}$/.test(text)) throw new LedgerError(400, 'invalid-cursor');
  return text;
}

export async function listItems(pool, { limit, cursor, archived = false } = {}) {
  const size = limit === undefined || limit === null || limit === '' ? 50 : Number(limit);
  if (!Number.isInteger(size) || size < 1 || size > PAGE_MAX) throw new LedgerError(400, 'invalid-limit', { max: PAGE_MAX });
  const before = decodeCursor(cursor);
  const { rows } = await pool.query(
    'select ' + ITEM_COLUMNS + ' from tb_tf_work_item where (archived_at is not null) = $3 and ($1::bigint is null or id < $1::bigint) order by id desc limit $2',
    [before, size + 1, archived === true],
  );
  const page = rows.slice(0, size);
  return { items: page.map((row) => toWorkItem(row)), nextCursor: rows.length > size ? encodeCursor(page.at(-1).id) : null };
}

async function lockVersioned(client, uid, expectedVersion) {
  assertUid(uid);
  if (!Number.isInteger(expectedVersion)) throw new LedgerError(400, 'expected-version-required');
  const { rows } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where uid = $1 for update', [uid]);
  if (rows.length === 0) throw new LedgerError(404, 'item-not-found');
  if (rows[0].version !== expectedVersion) throw new LedgerError(409, 'version-conflict', { expectedVersion, currentVersion: rows[0].version });
  return rows[0];
}

async function setArchived(client, uid, expectedVersion, archived) {
  const row = await lockVersioned(client, uid, expectedVersion);
  if (Boolean(row.archived_at) === archived) return { row, changed: false };
  if (archived) {
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'execution-active', { runState: row.run_state });
    const { rows: [active] } = await client.query("select uid from tb_tf_execution where work_item_id = $1 and status in ('pending', 'running', 'stopping') limit 1", [row.id]);
    if (active) throw new LedgerError(409, 'execution-active', { executionId: active.uid });
  }
  const { rows: [updated] } = await client.query(
    'update tb_tf_work_item set archived_at = ' + (archived ? 'now()' : 'null') + ', version = version + 1, updated_at = now() where id = $1 returning ' + ITEM_COLUMNS,
    [row.id],
  );
  await insertEvent(client, row.id, archived ? 'item.archived' : 'item.restored', updated.version, {});
  return { row: updated, changed: true };
}

export async function archiveItem(pool, { itemId, expectedVersion }) {
  return transaction(pool, async (client) => {
    const { row, changed } = await setArchived(client, itemId, expectedVersion, true);
    return { item: toWorkItem(row), alreadyArchived: !changed };
  });
}

export async function restoreItem(pool, { itemId, expectedVersion }) {
  return transaction(pool, async (client) => {
    const { row, changed } = await setArchived(client, itemId, expectedVersion, false);
    return { item: toWorkItem(row), restored: changed };
  });
}

export async function listIntents(pool, itemUid) {
  const { rows } = await pool.query(
    `select i.uid, i.kind, i.status, i.payload, p.uid as parent_uid, e.uid as execution_uid
     from tb_tf_intent i join tb_tf_work_item w on w.id = i.work_item_id
     left join tb_tf_intent p on p.id = i.parent_id left join tb_tf_execution e on e.id = i.execution_id
     where w.uid = $1 order by i.id`,
    [itemUid],
  );
  return rows.map((row) => ({ id: row.uid, kind: row.kind, status: row.status, parentId: row.parent_uid, executionId: row.execution_uid, payload: row.payload }));
}

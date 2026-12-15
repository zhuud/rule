import { assertTimeZone, CronError, localDayStart, nextCron, parseCron } from './cron.js';
import {
  ACTIVE_RUN_STATES, assertIdempotencyKey, assertUid, createItemTx, insertEvent, ITEM_COLUMNS, LedgerError,
  lockItem, requestRunTx, toWorkItem, transaction,
} from './ledger.js';
import { expireInteractions, fireDueFlows, isFlowItem, settleFlowTx } from './flow.js';

export const PERMISSIONS = ['read-only', 'workspace-write', 'danger-full-access'];
export const DEFAULT_SETTINGS = {
  timezone: 'Asia/Shanghai',
  dailyTokenBudget: 0,
  concurrency: 2,
  permissionBaseline: 'workspace-write',
  paused: false,
  catchUpHours: 24,
  cronGraceSec: 120,
};
const SETTING_KEYS = Object.keys(DEFAULT_SETTINGS);
const PLAIN_FIELDS = ['workspacePath', 'agentPreset', 'permission', 'model', 'reasoningEffort', 'reuseSession', 'attachments', 'turnTimeoutSec', 'schedule', 'confirmPermission'];

export async function getSettings(db) {
  const { rows } = await db.query('select name, value from tb_tf_setting');
  const settings = { ...DEFAULT_SETTINGS };
  for (const row of rows) if (SETTING_KEYS.includes(row.name)) settings[row.name] = row.value;
  return settings;
}

function validateSettings(patch) {
  const unknown = Object.keys(patch).filter((key) => !SETTING_KEYS.includes(key));
  if (unknown.length > 0) throw new LedgerError(400, 'setting-unknown', { fields: unknown });
  const bad = (field) => { throw new LedgerError(400, 'setting-invalid', { field }); };
  if ('timezone' in patch) { try { assertTimeZone(patch.timezone); } catch { bad('timezone'); } }
  for (const key of ['dailyTokenBudget', 'concurrency', 'catchUpHours', 'cronGraceSec']) {
    if (key in patch && (!Number.isInteger(patch[key]) || patch[key] < 0)) bad(key);
  }
  if ('concurrency' in patch && patch.concurrency < 1) bad('concurrency');
  if ('permissionBaseline' in patch && !PERMISSIONS.includes(patch.permissionBaseline)) bad('permissionBaseline');
  if ('paused' in patch && typeof patch.paused !== 'boolean') bad('paused');
}

export async function updateSettings(pool, patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) throw new LedgerError(400, 'patch-required');
  validateSettings(patch);
  await transaction(pool, async (client) => {
    for (const [name, value] of Object.entries(patch)) {
      await client.query(
        'insert into tb_tf_setting (name, value) values ($1, $2) on conflict (name) do update set value = excluded.value, updated_at = now()',
        [name, JSON.stringify(value)],
      );
    }
  });
  return getSettings(pool);
}

export const permissionAbove = (permission, baseline) => permission != null && PERMISSIONS.indexOf(permission) > PERMISSIONS.indexOf(baseline);

function normalizeSchedule(schedule, settings, now) {
  if (schedule === null || schedule === undefined || schedule.kind === 'manual' || schedule.kind === undefined) return null;
  const timezone = schedule.timezone ?? settings.timezone;
  const fail = (field, message) => { throw new LedgerError(400, 'schedule-invalid', { field, message }); };
  try { assertTimeZone(timezone); } catch { fail('timezone', 'unknown time zone'); }
  const maxRuns = schedule.maxRuns ?? null;
  if (maxRuns !== null && (!Number.isInteger(maxRuns) || maxRuns < 1)) fail('maxRuns', 'must be a positive integer');
  if (schedule.kind === 'once') {
    const runAt = new Date(schedule.runAt);
    if (typeof schedule.runAt !== 'string' || Number.isNaN(runAt.getTime())) fail('runAt', 'an absolute ISO time is required');
    return { kind: 'once', runAt, cron: null, timezone, maxRuns: 1, nextRunAt: runAt };
  }
  if (schedule.kind === 'cron') {
    try { parseCron(schedule.cron); } catch (error) { fail('cron', error instanceof CronError ? error.message : 'invalid'); }
    return { kind: 'cron', runAt: null, cron: schedule.cron.trim(), timezone, maxRuns, nextRunAt: nextCron(schedule.cron, timezone, now) };
  }
  return fail('kind', 'kind must be manual, once or cron');
}

export function normalizePlain(input, settings, now, current) {
  if (input === undefined || input === null) input = {};
  if (typeof input !== 'object' || Array.isArray(input)) throw new LedgerError(400, 'plain-invalid');
  const unknown = Object.keys(input).filter((key) => !PLAIN_FIELDS.includes(key));
  if (unknown.length > 0) throw new LedgerError(400, 'plain-field-unknown', { fields: unknown });
  const merged = { ...current, ...input };
  const text = (value) => (typeof value === 'string' && value.trim() !== '' ? value.trim() : null);
  const plain = {
    workspacePath: text(merged.workspacePath),
    agentPreset: text(merged.agentPreset),
    permission: text(merged.permission),
    model: text(merged.model),
    reasoningEffort: text(merged.reasoningEffort),
    reuseSession: merged.reuseSession !== false,
    attachments: Array.isArray(merged.attachments) ? merged.attachments : [],
    turnTimeoutSec: merged.turnTimeoutSec ?? 1800,
  };
  if (plain.workspacePath !== null && !plain.workspacePath.startsWith('/')) throw new LedgerError(400, 'plain-invalid', { field: 'workspacePath', message: 'absolute path required' });
  if (plain.permission !== null && !PERMISSIONS.includes(plain.permission)) throw new LedgerError(400, 'plain-invalid', { field: 'permission' });
  if (!Number.isInteger(plain.turnTimeoutSec) || plain.turnTimeoutSec < 30 || plain.turnTimeoutSec > 86400) throw new LedgerError(400, 'plain-invalid', { field: 'turnTimeoutSec' });
  if (plain.attachments.length > 8 || plain.attachments.some((a) => !a || typeof a.attachmentId !== 'string' || !['image', 'file'].includes(a.kind))) {
    throw new LedgerError(400, 'plain-invalid', { field: 'attachments' });
  }
  const confirmed = input.confirmPermission === true ? plain.permission : current?.permission === plain.permission ? current?.permissionConfirmed ?? null : null;
  plain.permissionConfirmed = confirmed;
  plain.schedule = 'schedule' in input ? normalizeSchedule(input.schedule, settings, now) : current?.scheduleRow ?? null;
  return plain;
}

export async function writePlain(client, workItemId, plain) {
  await client.query(
    `insert into tb_tf_plain_config (work_item_id, workspace_path, agent_preset, permission, permission_confirmed, model, reasoning_effort, reuse_session, attachments, turn_timeout_sec)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
     on conflict (work_item_id) do update set workspace_path = excluded.workspace_path, agent_preset = excluded.agent_preset,
       permission = excluded.permission, permission_confirmed = excluded.permission_confirmed, model = excluded.model,
       reasoning_effort = excluded.reasoning_effort, reuse_session = excluded.reuse_session, attachments = excluded.attachments,
       turn_timeout_sec = excluded.turn_timeout_sec, updated_at = now()`,
    [workItemId, plain.workspacePath, plain.agentPreset, plain.permission, plain.permissionConfirmed, plain.model, plain.reasoningEffort, plain.reuseSession, JSON.stringify(plain.attachments), plain.turnTimeoutSec],
  );
  const s = plain.schedule;
  if (s === null) {
    await client.query('delete from tb_tf_schedule where work_item_id = $1', [workItemId]);
    return;
  }
  await client.query(
    `insert into tb_tf_schedule (work_item_id, kind, run_at, cron, timezone, max_runs, next_run_at)
     values ($1, $2, $3, $4, $5, $6, $7)
     on conflict (work_item_id) do update set kind = excluded.kind, run_at = excluded.run_at, cron = excluded.cron, timezone = excluded.timezone,
       max_runs = excluded.max_runs, next_run_at = excluded.next_run_at, fired_count = case when tb_tf_schedule.kind = excluded.kind and tb_tf_schedule.cron is not distinct from excluded.cron and tb_tf_schedule.run_at is not distinct from excluded.run_at then tb_tf_schedule.fired_count else 0 end,
       updated_at = now()`,
    [workItemId, s.kind, s.runAt, s.cron, s.timezone, s.maxRuns, s.nextRunAt],
  );
}

function plainView(row) {
  if (!row) return null;
  return {
    workspacePath: row.workspace_path,
    agentPreset: row.agent_preset,
    permission: row.permission,
    permissionConfirmed: row.permission_confirmed,
    model: row.model,
    reasoningEffort: row.reasoning_effort,
    reuseSession: row.reuse_session,
    sessionId: row.session_id,
    attachments: row.attachments,
    turnTimeoutSec: row.turn_timeout_sec,
    waiting: row.waiting ?? null,
    schedule: row.kind ? {
      kind: row.kind,
      runAt: row.run_at?.toISOString() ?? null,
      cron: row.cron,
      timezone: row.timezone,
      maxRuns: row.max_runs,
      firedCount: row.fired_count,
      nextRunAt: row.next_run_at?.toISOString() ?? null,
      lastFiredAt: row.last_fired_at?.toISOString() ?? null,
    } : { kind: 'manual' },
  };
}

const PLAIN_SELECT = `select c.*, (select e.waiting from tb_tf_execution e where e.work_item_id = c.work_item_id and e.status in ('running', 'stopping') limit 1) as waiting, s.kind, s.run_at, s.cron, s.timezone, s.max_runs, s.fired_count, s.next_run_at, s.last_fired_at
  from tb_tf_plain_config c left join tb_tf_schedule s on s.work_item_id = c.work_item_id`;

export async function getPlainByItemIds(db, ids) {
  if (ids.length === 0) return new Map();
  const { rows } = await db.query(PLAIN_SELECT + ' join tb_tf_work_item w on w.id = c.work_item_id where w.uid = any($1::uuid[])', [ids]);
  const { rows: uids } = await db.query('select id, uid from tb_tf_work_item where uid = any($1::uuid[])', [ids]);
  const byId = new Map(uids.map((row) => [String(row.id), row.uid]));
  return new Map(rows.map((row) => [byId.get(String(row.work_item_id)), plainView(row)]));
}

export async function loadPlainRow(client, workItemId) {
  const { rows } = await client.query(PLAIN_SELECT + ' where c.work_item_id = $1', [workItemId]);
  return rows[0];
}

function currentFromRow(row) {
  if (!row) return undefined;
  const view = plainView(row);
  return {
    ...view,
    scheduleRow: row.kind ? { kind: row.kind, runAt: row.run_at, cron: row.cron, timezone: row.timezone, maxRuns: row.max_runs, nextRunAt: row.next_run_at } : null,
  };
}

export async function createPlainItem(pool, item, plainInput, now = new Date()) {
  const settings = await getSettings(pool);
  const plain = normalizePlain(plainInput, settings, now);
  return transaction(pool, async (client) => {
    const created = await createItemTx(client, { ...item, type: item?.type ?? 'task', source: item?.source ?? { kind: 'manual' }, meta: item?.meta ?? {}, description: item?.description ?? '' });
    const { rows: [row] } = await client.query('select id from tb_tf_work_item where uid = $1', [created.id]);
    await writePlain(client, row.id, plain);
    await insertEvent(client, row.id, 'plain.configured', created.version, { schedule: plain.schedule?.kind ?? 'manual', permission: plain.permission });
    return { item: created, plain: plainView(await loadPlainRow(client, row.id)) };
  });
}

export async function editPlainItem(pool, uid, expectedVersion, plainInput, now = new Date()) {
  const settings = await getSettings(pool);
  return transaction(pool, async (client) => {
    const row = await lockItem(client, uid, expectedVersion);
    if (ACTIVE_RUN_STATES.has(row.run_state)) throw new LedgerError(409, 'item-locked-by-execution', { runState: row.run_state });
    const current = currentFromRow(await loadPlainRow(client, row.id));
    const plain = normalizePlain(plainInput, settings, now, current);
    await writePlain(client, row.id, plain);
    if (current && current.workspacePath !== plain.workspacePath) {
      await client.query('update tb_tf_plain_config set session_id = null where work_item_id = $1', [row.id]);
    }
    const unblock = row.run_state === 'blocked' ? ", run_state = 'draft'" : '';
    const { rows: [updated] } = await client.query(`update tb_tf_work_item set version = version + 1, updated_at = now()${unblock} where id = $1 returning ${ITEM_COLUMNS}`, [row.id]);
    await insertEvent(client, row.id, 'plain.configured', updated.version, { fields: Object.keys(plainInput ?? {}) });
    return { item: toWorkItem(updated), plain: plainView(await loadPlainRow(client, row.id)) };
  });
}

function permissionGuard(settings) {
  return async (client, row) => {
    const config = await loadPlainRow(client, row.id);
    if (config && permissionAbove(config.permission, settings.permissionBaseline) && config.permission_confirmed !== config.permission) {
      throw new LedgerError(409, 'permission-confirmation-required', { permission: config.permission, baseline: settings.permissionBaseline });
    }
  };
}

export async function requestPlainRun(pool, { idempotencyKey, itemId, expectedVersion, prompt, continueSession = false }) {
  assertIdempotencyKey(idempotencyKey);
  const settings = await getSettings(pool);
  return transaction(pool, async (client) => {
    assertUid(itemId);
    const { rows } = await client.query('select c.session_id, c.reuse_session from tb_tf_plain_config c join tb_tf_work_item w on w.id = c.work_item_id where w.uid = $1', [itemId]);
    const config = rows[0];
    let reuseSessionId = config?.reuse_session ? config.session_id : null;
    if (continueSession) {
      reuseSessionId = config?.session_id ?? null;
      if (!reuseSessionId) throw new LedgerError(409, 'no-session-to-continue');
      if (typeof prompt !== 'string' || prompt.trim() === '') throw new LedgerError(400, 'prompt-required');
    }
    return requestRunTx(client, {
      idempotencyKey, itemId, expectedVersion, prompt, trigger: continueSession ? 'continue' : 'manual', reuseSessionId, guard: permissionGuard(settings),
    });
  });
}

export async function tokensUsedToday(db, settings, now = new Date()) {
  const since = new Date(localDayStart(now.getTime(), settings.timezone));
  const { rows: [row] } = await db.query('select coalesce(sum(tokens), 0)::bigint as used from tb_tf_execution where started_at >= $1', [since]);
  return { used: Number(row.used), since: since.toISOString() };
}

async function budgetLeft(db, settings, now) {
  if (!settings.dailyTokenBudget) return true;
  const { used } = await tokensUsedToday(db, settings, now);
  return used < settings.dailyTokenBudget;
}

function advance(schedule, due) {
  if (schedule.kind === 'once') return null;
  const fired = schedule.fired_count + 1;
  if (schedule.max_runs !== null && fired >= schedule.max_runs) return null;
  return nextCron(schedule.cron, schedule.timezone, due);
}

async function skip(client, schedule, due, reason, nextRunAt, itemVersion) {
  await client.query('update tb_tf_schedule set next_run_at = $2, updated_at = now() where id = $1', [schedule.id, nextRunAt]);
  await insertEvent(client, schedule.work_item_id, 'schedule.skipped', itemVersion, { dueAt: due.toISOString(), reason });
}

export async function fireDueSchedules(pool, now = new Date()) {
  const settings = await getSettings(pool);
  const results = [];
  await expireInteractions(pool, now);
  if (settings.paused) return results;
  results.push(...await fireDueFlows(pool, now));
  const { rows: due } = await pool.query('select id from tb_tf_schedule where next_run_at <= $1 and exists (select 1 from tb_tf_work_item w where w.id = tb_tf_schedule.work_item_id and w.archived_at is null) order by next_run_at limit 50', [now]);
  for (const { id } of due) {
    const outcome = await transaction(pool, async (client) => {
      const { rows: [schedule] } = await client.query('select * from tb_tf_schedule where id = $1 and next_run_at <= $2 for update skip locked', [id, now]);
      if (!schedule) return null;
      const { rows: [item] } = await client.query('select id, uid, run_state, version from tb_tf_work_item where id = $1 for update', [schedule.work_item_id]);
      const dueAt = schedule.next_run_at;
      const lateMs = now.getTime() - dueAt.getTime();
      if (schedule.kind === 'cron' && lateMs > settings.cronGraceSec * 1000) {
        await skip(client, schedule, dueAt, 'missed', nextCron(schedule.cron, schedule.timezone, now), item.version);
        return { itemId: item.uid, dueAt, skipped: 'missed' };
      }
      if (schedule.kind === 'once' && lateMs > settings.catchUpHours * 3600 * 1000) {
        await client.query('update tb_tf_schedule set next_run_at = null, updated_at = now() where id = $1', [schedule.id]);
        const { rows: [u] } = await client.query("update tb_tf_work_item set run_state = 'blocked', version = version + 1, updated_at = now() where id = $1 returning version", [item.id]);
        await insertEvent(client, item.id, 'schedule.skipped', u.version, { dueAt: dueAt.toISOString(), reason: 'outside-catch-up-window' });
        return { itemId: item.uid, dueAt, skipped: 'outside-catch-up-window' };
      }
      const skipReason = !(await budgetLeft(client, settings, now)) ? 'daily-token-budget' : ACTIVE_RUN_STATES.has(item.run_state) ? 'execution-active' : null;
      if (skipReason) {
        const next = schedule.kind === 'cron' ? nextCron(schedule.cron, schedule.timezone, now) : null;
        let version = item.version;
        if (schedule.kind === 'once' && skipReason !== 'execution-active') {
          ({ rows: [{ version }] } = await client.query("update tb_tf_work_item set run_state = 'blocked', version = version + 1, updated_at = now() where id = $1 returning version", [item.id]));
        }
        await skip(client, schedule, dueAt, skipReason, next, version);
        return { itemId: item.uid, dueAt, skipped: skipReason };
      }
      const config = await loadPlainRow(client, item.id);
      if (permissionAbove(config?.permission, settings.permissionBaseline) && config.permission_confirmed !== config.permission) {
        await client.query('update tb_tf_schedule set next_run_at = $2, updated_at = now() where id = $1', [schedule.id, advance(schedule, dueAt)]);
        const { rows: [u] } = await client.query("update tb_tf_work_item set run_state = 'blocked', version = version + 1, updated_at = now() where id = $1 returning version", [item.id]);
        await insertEvent(client, item.id, 'schedule.skipped', u.version, { dueAt: dueAt.toISOString(), reason: 'permission-confirmation-required', permission: config.permission });
        return { itemId: item.uid, dueAt, skipped: 'permission-confirmation-required' };
      }
      const run = await requestRunTx(client, {
        idempotencyKey: 'schedule:' + item.uid + ':' + dueAt.toISOString(),
        itemId: item.uid,
        trigger: 'schedule',
        dueAt,
        reuseSessionId: config?.reuse_session ? config.session_id : null,
      });
      await client.query(
        'update tb_tf_schedule set fired_count = fired_count + 1, last_fired_at = $2, next_run_at = $3, updated_at = now() where id = $1',
        [schedule.id, dueAt, advance(schedule, dueAt)],
      );
      return { itemId: item.uid, dueAt, executionId: run.executionId };
    });
    if (outcome) results.push(outcome);
  }
  return results;
}

export async function claimPending(pool, now = new Date()) {
  const settings = await getSettings(pool);
  if (settings.paused) return [];
  return transaction(pool, async (client) => {
    await client.query("select pg_advisory_xact_lock(hashtextextended('task-flow:claim', 0))");
    const { rows: [{ running }] } = await client.query("select count(*)::int as running from tb_tf_execution where status in ('running', 'stopping')");
    const slots = settings.concurrency - running;
    if (slots <= 0) return [];
    const { rows } = await client.query(
      `select e.id, e.uid, e.work_item_id, e.trigger_kind, w.uid as item_uid from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id
       where e.status = 'pending' order by e.id limit $1 for update of e skip locked`,
      [slots],
    );
    const claimed = [];
    for (const row of rows) {
      if (row.trigger_kind !== 'schedule' && !(await budgetLeft(client, settings, now))) {
        await settleTx(client, row.id, { status: 'cancelled', report: { reason: 'daily-token-budget' }, itemState: 'blocked' });
        continue;
      }
      await client.query("update tb_tf_execution set status = 'running', started_at = $2, updated_at = now() where id = $1", [row.id, now]);
      const { rows: [u] } = await client.query("update tb_tf_work_item set run_state = 'running', version = version + 1, updated_at = now() where id = $1 returning version", [row.work_item_id]);
      await insertEvent(client, row.work_item_id, 'run.started', u.version, { executionId: row.uid });
      claimed.push({ executionId: row.uid, itemId: row.item_uid });
    }
    return claimed;
  });
}

export async function loadRunContext(db, executionUid) {
  const { rows: [execution] } = await db.query(
    `select e.id, e.uid, e.status, e.session_id, e.started_at, e.trigger_kind, e.work_item_id, w.uid as item_uid, w.title, w.document
     from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id where e.uid = $1`,
    [executionUid],
  );
  if (!execution) return undefined;
  const { rows: intents } = await db.query('select id, uid, kind, status, payload, result from tb_tf_intent where execution_id = $1 order by id', [execution.id]);
  const config = await loadPlainRow(db, execution.work_item_id);
  return { execution, intents: Object.fromEntries(intents.map((intent) => [intent.kind, intent])), plain: config ? plainView(config) : null };
}

export async function markIntent(db, intentId, status, result = null) {
  await db.query('update tb_tf_intent set status = $2, result = coalesce($3, result), updated_at = now() where id = $1', [intentId, status, result === null ? null : JSON.stringify(result)]);
}

export async function bindSession(pool, executionUid, sessionId) {
  await transaction(pool, async (client) => {
    const { rows: [e] } = await client.query('update tb_tf_execution set session_id = $2, turn = coalesce(turn, 0) + 1, updated_at = now() where uid = $1 returning work_item_id', [executionUid, sessionId]);
    await client.query('update tb_tf_plain_config set session_id = $2, updated_at = now() where work_item_id = $1', [e.work_item_id, sessionId]);
  });
}

export async function setWaiting(pool, executionUid, waiting) {
  await transaction(pool, async (client) => {
    const { rows: [e] } = await client.query('update tb_tf_execution set waiting = $2, updated_at = now() where uid = $1 and waiting is distinct from $2 returning work_item_id', [executionUid, waiting]);
    if (!e) return;
    const { rows: [u] } = await client.query('update tb_tf_work_item set version = version + 1, updated_at = now() where id = $1 returning version', [e.work_item_id]);
    await insertEvent(client, e.work_item_id, 'run.waiting', u.version, { executionId: executionUid, waiting });
  });
}

async function settleTx(client, executionId, { status, report, tokens = 0, itemState }) {
  const { rows: [e] } = await client.query(
    `update tb_tf_execution set status = $2, report = $3, tokens = tokens + $4, waiting = null, ended_at = now(), updated_at = now()
     where id = $1 and status in ('pending', 'running', 'stopping') returning uid, work_item_id`,
    [executionId, status, report, tokens],
  );
  if (!e) return false;
  if (!itemState && await isFlowItem(client, e.work_item_id)) {
    await client.query("update tb_tf_intent set status = $2, updated_at = now() where execution_id = $1 and kind = 'run' and status in ('pending', 'sent')", [executionId, status === 'succeeded' ? 'confirmed' : status === 'cancelled' ? 'cancelled' : 'failed']);
    await client.query("update tb_tf_intent set status = 'cancelled', updated_at = now() where execution_id = $1 and status = 'pending'", [executionId]);
    const { rows: [{ version }] } = await client.query('select version from tb_tf_work_item where id = $1', [e.work_item_id]);
    await insertEvent(client, e.work_item_id, 'run.settled', version, { executionId: e.uid, status, reason: report?.reason ?? null, tokens });
    await settleFlowTx(client, { executionId, executionUid: e.uid, workItemId: e.work_item_id, status });
    return true;
  }
  let state = itemState;
  if (!state) {
    const { rows: [s] } = await client.query('select next_run_at from tb_tf_schedule where work_item_id = $1', [e.work_item_id]);
    state = status === 'succeeded' ? (s?.next_run_at ? 'draft' : 'done') : status === 'cancelled' ? 'cancelled' : 'failed';
  }
  const { rows: [u] } = await client.query('update tb_tf_work_item set run_state = $2, version = version + 1, updated_at = now() where id = $1 returning version', [e.work_item_id, state]);
  await client.query("update tb_tf_intent set status = $2, updated_at = now() where execution_id = $1 and kind = 'run' and status in ('pending', 'sent')", [executionId, status === 'succeeded' ? 'confirmed' : status === 'cancelled' ? 'cancelled' : 'failed']);
  await client.query("update tb_tf_intent set status = 'cancelled', updated_at = now() where execution_id = $1 and status = 'pending'", [executionId]);
  await insertEvent(client, e.work_item_id, 'run.settled', u.version, { executionId: e.uid, status, reason: report?.reason ?? null, tokens });
  return true;
}

export async function settleExecution(pool, executionUid, outcome) {
  return transaction(pool, async (client) => {
    const { rows: [e] } = await client.query('select id from tb_tf_execution where uid = $1 for update', [executionUid]);
    return e ? settleTx(client, e.id, outcome) : false;
  });
}

export async function requestCancel(pool, uid, expectedVersion) {
  return transaction(pool, async (client) => {
    const row = await lockItem(client, uid, expectedVersion);
    const { rows: [e] } = await client.query("select id, uid, status from tb_tf_execution where work_item_id = $1 and status in ('pending', 'running', 'stopping') for update", [row.id]);
    if (!e) throw new LedgerError(409, 'no-active-execution');
    if (e.status === 'pending') {
      await settleTx(client, e.id, { status: 'cancelled', report: { reason: 'cancelled-by-user' } });
    } else {
      await client.query("update tb_tf_execution set status = 'stopping', updated_at = now() where id = $1", [e.id]);
      const { rows: [u] } = await client.query("update tb_tf_work_item set run_state = 'stopping', version = version + 1, updated_at = now() where id = $1 returning version", [row.id]);
      await insertEvent(client, row.id, 'run.stopping', u.version, { executionId: e.uid });
    }
    const { rows: [item] } = await client.query('select ' + ITEM_COLUMNS + ' from tb_tf_work_item where id = $1', [row.id]);
    return { executionId: e.uid, item: toWorkItem(item) };
  });
}

export async function executionStatus(db, executionUid) {
  const { rows: [e] } = await db.query('select status from tb_tf_execution where uid = $1', [executionUid]);
  return e?.status;
}

export async function listHistory(db, uid) {
  assertUid(uid);
  const { rows } = await db.query(
    `select e.uid, e.attempt_no, e.stage, e.status, e.trigger_kind, e.due_at, e.session_id, e.tokens, e.waiting, e.report, e.started_at, e.ended_at, e.created_at
     from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id where w.uid = $1 order by e.attempt_no desc`,
    [uid],
  );
  const { rows: events } = await db.query(
    `select ev.kind, ev.payload, ev.item_version, ev.created_at from tb_tf_event ev join tb_tf_work_item w on w.id = ev.work_item_id
     where w.uid = $1 order by ev.id desc limit 100`,
    [uid],
  );
  return {
    executions: rows.map((row) => ({
      id: row.uid, attemptNo: row.attempt_no, stage: row.stage, status: row.status, trigger: row.trigger_kind, dueAt: row.due_at?.toISOString() ?? null,
      sessionId: row.session_id, tokens: Number(row.tokens), waiting: row.waiting, report: row.report,
      startedAt: row.started_at?.toISOString() ?? null, endedAt: row.ended_at?.toISOString() ?? null, createdAt: row.created_at.toISOString(),
    })),
    events: events.map((row) => ({ kind: row.kind, payload: row.payload, itemVersion: row.item_version, at: row.created_at.toISOString() })),
  };
}

export async function activeExecutions(db) {
  const { rows } = await db.query(
    `select e.uid, e.status, e.session_id, (select status from tb_tf_intent i where i.execution_id = e.id and i.kind = 'session.create') as create_status
     from tb_tf_execution e where e.status in ('running', 'stopping') order by e.id`,
  );
  return rows;
}

export async function resetToPending(pool, executionUid) {
  await pool.query("update tb_tf_execution set status = 'pending', started_at = null, updated_at = now() where uid = $1 and status = 'running'", [executionUid]);
}

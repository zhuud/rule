import { LedgerError } from '../core/ledger.js';
import { attemptTurns } from './turns.js';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_MESSAGES = 200;
const MAX_RESULT = 4000;
const UNAVAILABLE = { observable: false, dispatches: [] };
const STOP_STATES = new Map([
  ['completed', 'completed'], ['aborted', 'cancelled'],
  ['error', 'failed'], ['max-tokens', 'failed'], ['refusal', 'failed'],
]);

function isoTime(time) {
  if (!Number.isFinite(time)) return null;
  const date = new Date(time);
  return Number.isFinite(date.getTime()) ? date.toISOString() : null;
}

function plainText(text, limit) {
  if (typeof text !== 'string') return null;
  return text.slice(0, limit).toWellFormed().replace(/[\u0000-\u0008\u000B-\u001F\u007F-\u009F]/g, '').trim() || null;
}

function closingText(content) {
  if (!Array.isArray(content)) return null;
  const [, heading, firstBlock] = content;
  // The host may append structured results and diagnostics after the closing blocks.
  if (heading?.type !== 'text' || heading.text !== 'Its closing message:' || firstBlock?.type !== 'text') return null;
  return plainText(firstBlock.text, MAX_RESULT);
}

async function readDispatches(executor, execution) {
  if (typeof executor?.events !== 'function' || !execution.session_id || !execution.request_id) return UNAVAILABLE;
  let events;
  try {
    events = await executor.events(execution.session_id, MAX_MESSAGES);
  } catch {
    return UNAVAILABLE;
  }
  if (!Array.isArray(events) || events.some((event, i) => {
    const before = events[i - 1]?.seq;
    return typeof event?.type !== 'string'
      || (Number.isInteger(before) && Number.isInteger(event.seq) && event.seq !== before + 1);
  })) return UNAVAILABLE;

  const turns = attemptTurns(events, execution.request_id);
  if (!turns.length) return UNAVAILABLE;
  const last = turns.at(-1);
  const active = (execution.status === 'running' || execution.status === 'stopping')
    && events.findLast((event) => event.type === 'turn/start') === last.events[0]
    && (!last.end || last.end.data.reason?.kind === 'completed');
  const dispatches = new Map();
  for (const turn of turns) {
    for (const event of turn.events) {
      if (event.type === 'subagent/catalog') {
        const { childId, name, childCreatedAt } = event.data ?? {};
        if (typeof childId !== 'string' || !UUID.test(childId) || dispatches.has(childId)) continue;
        dispatches.set(childId, {
          id: childId, name: plainText(name, 128) ?? childId, state: active ? 'running' : 'unknown',
          startedAt: isoTime(childCreatedAt), settledAt: null, result: null,
        });
      } else if (event.type === 'user/message' && event.data?.source?.kind === 'subagent-settled') {
        const { senderSessionId, stopReason } = event.data.source;
        const dispatch = dispatches.get(senderSessionId);
        if (!dispatch) continue;
        dispatch.state = STOP_STATES.get(stopReason) ?? 'unknown';
        dispatch.settledAt = isoTime(event.time);
        dispatch.result = closingText(event.data.content);
      }
    }
  }
  return { observable: true, dispatches: [...dispatches.values()] };
}

export async function executionActivity(pool, executor, itemId, executionId) {
  if (!UUID.test(itemId) || !UUID.test(executionId)) throw new LedgerError(404, 'execution-not-found');
  const { rows: [execution] } = await pool.query(
    `select e.uid, e.session_id, e.status, i.result->>'requestId' as request_id
     from tb_tf_execution e join tb_tf_work_item w on w.id = e.work_item_id
     left join tb_tf_intent i on i.execution_id = e.id and i.work_item_id = w.id and i.kind = 'session.send'
     where w.uid = $1 and e.uid = $2`,
    [itemId, executionId],
  );
  if (!execution) throw new LedgerError(404, 'execution-not-found');
  return { ok: true, executionId: execution.uid, ...await readDispatches(executor, execution) };
}
